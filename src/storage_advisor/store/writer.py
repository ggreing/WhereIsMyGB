"""The single writer thread for scan.db (DESIGN §5.1, ADR-0005). Owner: store agent.

Lifecycle (all methods are called from ONE controlling thread, except the ``put_*``
methods, which any producer thread may call)::

    w = Writer(cache_dir / SCAN_DB_NAME)
    ctx = w.start(preflight, plan)          # thread started, 'running' scan row committed
    stats = scanner.scan(ctx, plan, w, w.cancel_event, progress_cb)
    w.aggregate()                           # optional: aggregates committed, still running
    w.put_findings(records)                 # optional: verdicts of the judge (M2)
    row = w.finish_scan(stats)              # or w.abort("reason") on failure/cancel
    w.close()

Writer also works as a context manager: ``__exit__`` calls ``abort("exception")`` if the
scan is still running, then ``close()``.

Design: one dedicated thread owns the only write connection. Producers hand over lists of
records through a bounded ``queue.Queue``; the thread batches them and commits every
``batch_rows`` rows or ``flush_interval_s`` seconds after the first pending row. Control
operations (start, finish, abort) are sent through the same FIFO queue as commands, so
"drain the queue" is implied by ordering. Within a batch dir rows (sorted by id, so a
parent always precedes its children) are inserted before file rows, in one transaction.
"""

from __future__ import annotations

import logging
import queue
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable
from operator import itemgetter
from pathlib import Path
from types import TracebackType
from typing import Final, Self, cast

from storage_advisor.core.errors import StadvError, WriterError
from storage_advisor.core.models import (
    DirRecord,
    FileRecord,
    FindingRecord,
    Media,
    Preflight,
    ScanContext,
    ScanError,
    ScanPlan,
    ScanRow,
    ScanStats,
    ScanStatus,
)
from storage_advisor.store import queries
from storage_advisor.store.schema import open_scan_db

__all__ = ["IdAllocator", "Writer", "sqlite_writer_error"]

_log = logging.getLogger(__name__)

#: Producers and the controller re-check cancellation/failure at this interval while blocked.
_POLL_S: Final = 0.1
#: Only this many ``put_errors`` entries are logged; the rest are only counted.
_MAX_LOGGED_ERRORS: Final = 100
_SQLITE_FULL: Final = 13

_DIR_INSERT: Final = (
    f"INSERT INTO dir ({', '.join(DirRecord._fields)}) "  # noqa: S608 - fixed column names
    f"VALUES ({', '.join('?' * len(DirRecord._fields))})"
)
_FILE_INSERT: Final = (
    f"INSERT INTO file ({', '.join(FileRecord._fields)}) "  # noqa: S608 - fixed column names
    f"VALUES ({', '.join('?' * len(FileRecord._fields))})"
)
_FINDING_INSERT: Final = (
    f"INSERT INTO finding ({', '.join(FindingRecord._fields)}) "  # noqa: S608 - fixed columns
    f"VALUES ({', '.join('?' * len(FindingRecord._fields))})"
)
_by_id = itemgetter(0)


def sqlite_writer_error(
    exc: BaseException, prefix: str = "writing the scan database failed"
) -> WriterError:
    """Map a database failure to ``WriterError`` (``code="disk_full"`` for SQLITE_FULL,
    else ``"writer_failed"``). A ``WriterError`` is returned unchanged; the cause is kept."""
    if isinstance(exc, WriterError):
        return exc
    code = "writer_failed"
    if getattr(exc, "sqlite_errorcode", None) == _SQLITE_FULL:
        code = "disk_full"
    err = WriterError(f"{prefix}: {exc}", code=code)
    err.__cause__ = exc
    return err


class _Cancelled(Exception):
    """Internal: the scan was cancelled while ``finish_scan`` was queued or running."""


class IdAllocator:
    """Thread-safe allocator of consecutive ``dir.id`` values.

    Start it at ``ScanContext.dir_id_base`` (``MAX(dir.id) + 1`` when the scan began).
    Ids are strictly increasing in allocation order, so a dir allocated after its parent
    always has a larger id (the invariant ``aggregate`` relies on).
    """

    def __init__(self, start: int) -> None:
        self._next = start
        self._lock = threading.Lock()

    def allocate(self) -> int:
        """Return the next id."""
        with self._lock:
            value = self._next
            self._next += 1
            return value

    def allocate_block(self, n: int) -> range:
        """Return ``n`` consecutive ids (``n >= 0``)."""
        if n < 0:
            raise ValueError("n must be >= 0")
        with self._lock:
            start = self._next
            self._next += n
            return range(start, start + n)

    @property
    def next_id(self) -> int:
        """The id the next :meth:`allocate` call returns (informational)."""
        with self._lock:
            return self._next


class _Command:
    """A function executed on the writer thread; the controller waits for ``done``."""

    __slots__ = ("allow_failed", "done", "exc", "flush_first", "fn", "result")

    def __init__(
        self,
        fn: Callable[[sqlite3.Connection | None], object],
        *,
        flush_first: bool = True,
        allow_failed: bool = False,
    ) -> None:
        self.fn = fn
        self.flush_first = flush_first
        self.allow_failed = allow_failed
        self.done = threading.Event()
        self.result: object = None
        self.exc: BaseException | None = None


_STOP: Final = object()
_DIRS: Final = "d"
_FILES: Final = "f"

type _Item = tuple[str, list[DirRecord] | list[FileRecord]] | _Command | object


class Writer:
    """Owns the only write connection to scan.db; implements ``core.models.RecordSink``.

    Batching: commit every ``batch_rows`` rows or ``flush_interval_s`` seconds, whichever
    comes first; within a batch insert dir rows before file rows. Producers block on the
    bounded queue (``queue_max`` items, each item is one list) using ``put(timeout)`` loops
    that re-check ``cancel_event``.

    Failure: on any exception in the writer thread (e.g. SQLITE_FULL) the writer stores it
    in :attr:`error`, sets :attr:`cancel_event`, marks the scan ``aborted`` (best effort),
    and every later ``put_*`` / ``finish_scan`` raises ``core.errors.WriterError``.

    Cancellation: once ``cancel_event`` is set (by anyone), ``put_*`` drop their records
    and return immediately, and ``finish_scan`` treats the scan as cancelled.
    """

    cancel_event: threading.Event

    def __init__(
        self,
        db_path: Path,
        *,
        queue_max: int = 256,
        batch_rows: int = 5000,
        flush_interval_s: float = 0.25,
    ) -> None:
        if queue_max < 1 or batch_rows < 1 or flush_interval_s <= 0:
            raise ValueError("queue_max and batch_rows must be >= 1, flush_interval_s > 0")
        self.db_path = db_path
        self.cancel_event = threading.Event()
        self._queue: queue.Queue[_Item] = queue.Queue(maxsize=queue_max)
        self._batch_rows = batch_rows
        self._flush_interval_s = flush_interval_s
        self._thread: threading.Thread | None = None
        self._error: BaseException | None = None
        self._discard = False
        self._closed = False
        self._ctx: ScanContext | None = None
        self._status: ScanStatus | None = None
        self._scan_id: int | None = None
        self._preflight: Preflight | None = None
        self._strategy = ""
        self._err_lock = threading.Lock()
        self._err_count = 0
        self._aggregated = False
        self.findings_written = 0
        """Finding rows committed by :meth:`put_findings` (informational)."""
        # Writer-thread-only batching state.
        self._pending_dirs: list[list[DirRecord]] = []
        self._pending_files: list[list[FileRecord]] = []
        self._pending_rows = 0
        self._pending_since = 0.0
        self.rows_written = 0
        """Dir + file rows committed so far (informational)."""

    # --- public API ---------------------------------------------------------------------------

    @property
    def error(self) -> BaseException | None:
        """The exception that killed the writer thread, if any."""
        return self._error

    @property
    def context(self) -> ScanContext | None:
        """The running scan's context (after :meth:`start`)."""
        return self._ctx

    @property
    def status(self) -> ScanStatus | None:
        """Status of this writer's scan row as last written (None before :meth:`start`)."""
        return self._status

    @property
    def error_count(self) -> int:
        """Number of :class:`ScanError` entries received through :meth:`put_errors`."""
        with self._err_lock:
            return self._err_count

    def start(self, preflight: Preflight, plan: ScanPlan) -> ScanContext:
        """Open scan.db (``open_scan_db``), start the thread, insert the ``running`` scan row.

        Blocks until the row is committed. Fills ``scan`` from ``preflight`` (root, root_key,
        media, fs_type value, volume_serial, cluster_size) and ``plan.strategy``; generates
        ``scan_uid = uuid4().hex``; ``started_at = int(time.time())``;
        ``dir_id_base = (SELECT COALESCE(MAX(id), 0) FROM dir) + 1``.

        Raises:
            WriterError: if the database cannot be opened or written. Location refusals
                and an undeletable stale database keep their own types
                (``UnsafeLocationError``, ``ScanDbUnavailableError``).
            RuntimeError: if called twice.
        """
        if self._thread is not None or self._closed:
            raise RuntimeError("Writer.start() may only be called once")
        self._thread = threading.Thread(target=self._run, name="stadv-writer", daemon=True)
        self._thread.start()
        try:
            # allow_failed: _begin re-raises an open failure with its own type.
            result = self._call(
                _Command(lambda conn: self._begin(conn, preflight, plan), allow_failed=True)
            )
        except BaseException:
            self.close()
            raise
        ctx = cast(ScanContext, result)
        self._ctx = ctx
        return ctx

    def put_dirs(self, records: list[DirRecord]) -> None:
        """Queue dir rows (ownership of the list passes to the writer)."""
        if records:
            self._put((_DIRS, records))

    def put_files(self, records: list[FileRecord]) -> None:
        """Queue file rows (ownership of the list passes to the writer)."""
        if records:
            self._put((_FILES, records))

    def put_errors(self, errors: list[ScanError]) -> None:
        """Count errors toward ``scan.errors`` and log up to the first 100 at WARNING level
        (logger ``storage_advisor.store.writer``). No rows are stored (schema v1 has no
        error table; DENIED/PARTIAL dir flags carry the "not scanned" areas)."""
        if not errors:
            return
        with self._err_lock:
            first = self._err_count
            self._err_count += len(errors)
        for i, err in enumerate(errors[: max(0, _MAX_LOGGED_ERRORS - first)]):
            _log.warning(
                "scan error #%d (%s) %s: [winerror %s] %s",
                first + i + 1,
                err.op,
                err.path,
                err.winerror,
                err.message,
            )

    def aggregate(self) -> None:
        """Drain the queue and commit ``queries.aggregate`` for the running scan.

        The scan stays ``running`` (readers ignore it), so the judge can read the aggregated
        tree before :meth:`finish_scan`, which then skips its own aggregation. Call it only
        after the scanner has returned (no more rows may follow).

        Raises:
            WriterError: the writer failed or the scan was cancelled (``code="cancelled"``).
            RuntimeError: the scan was not started or is no longer running.
        """
        self._check_running("aggregate")
        self._call(_Command(self._aggregate_now))

    def put_findings(self, records: list[FindingRecord]) -> int:
        """Insert finding rows for the running scan in one transaction; return the count.

        Findings are written once per scan and never updated: the ``finding_immutable``
        trigger rejects any UPDATE of a verdict column, and the CHECK constraints reject
        inconsistent rows (``sqlite3.IntegrityError``, which fails the scan). Every record
        must carry this scan's id.

        Raises:
            WriterError: the writer failed, the scan was cancelled or a row was rejected.
            RuntimeError: the scan was not started or is no longer running.
            ValueError: a record names another scan.
        """
        ctx = self._check_running("put_findings")
        if any(r.scan_id != ctx.scan_id for r in records):
            raise ValueError("every finding must belong to the running scan")
        if not records:
            return 0
        result = self._call(_Command(lambda conn: self._insert_findings(conn, records)))
        return cast(int, result)

    def put_file_ids(self, items: list[tuple[str, int, str]]) -> int:
        """Record ``(target_kind, target_id, file_id)`` identities of cleanup candidates.

        DESIGN §5.3 stores ``file_id`` for cleanup candidates only: the scan service probes
        the selectable ``trash`` findings after judging and the clean executor compares
        them before moving anything (§7.1 step 2). ``target_kind`` is ``"dir"`` or
        ``"file"``; rows of other scans are never touched. Returns the number of rows
        updated.

        Raises:
            WriterError: the writer failed or the scan was cancelled.
            RuntimeError: the scan was not started or is no longer running.
            ValueError: an unknown ``target_kind``.
        """
        self._check_running("put_file_ids")
        if any(kind not in ("dir", "file") for kind, _, _ in items):
            raise ValueError("target_kind must be 'dir' or 'file'")
        if not items:
            return 0
        result = self._call(_Command(lambda conn: self._update_file_ids(conn, items)))
        return cast(int, result)

    def finish_scan(self, stats: ScanStats) -> ScanRow:
        """Drain the queue, then in the writer thread, in order:

        1. ``queries.aggregate(conn, scan_id)`` (skipped after :meth:`aggregate`);
        2. set ``status='completed'``, ``finished_at``, ``entries=stats.entries``,
           ``errors=max(stats.errors, counted put_errors)`` (1 and 2 in one transaction);
        3. ``queries.retention(conn, root_key, scan_id)``;
        4. ``PRAGMA wal_checkpoint(TRUNCATE)``.

        Failures in steps 3 and 4 are logged and do not fail the completed scan (the next
        scan retries them). If ``stats.cancelled`` is true or ``cancel_event`` is set,
        behaves like ``abort("cancelled")`` and raises ``WriterError(code="cancelled")``.
        The same holds when :meth:`abort` runs while this call is waiting for the queue to
        drain: the writer re-checks before and inside the transaction (queued rows may have
        been dropped), rolls back, marks the scan ``aborted`` and skips retention, so an
        incomplete scan never replaces the previous one. The UPDATE must hit exactly the
        running row. Returns the completed row.

        Raises:
            WriterError: if the writer failed at any point (the scan is then ``aborted``).
            RuntimeError: if the scan was not started or is no longer running.
        """
        if self._ctx is None:
            raise RuntimeError("Writer.finish_scan() called before start()")
        if self._error is not None:
            self.abort("writer failed")
            raise self._writer_error()
        if self._status is not ScanStatus.RUNNING:
            raise RuntimeError(f"scan is not running (status {self._status})")
        if stats.cancelled or self.cancel_event.is_set():
            self.abort("cancelled")
            if self._error is not None:
                raise self._writer_error()
            raise WriterError("the scan was cancelled", code="cancelled")
        result = self._call(_Command(lambda conn: self._finish(conn, stats)))
        return cast(ScanRow, result)

    def abort(self, reason: str) -> None:
        """Set ``cancel_event``, discard queued rows, mark the scan ``aborted``. Idempotent;
        never raises (logs instead). Rows already written stay until ``purge_stale``."""
        try:
            self.cancel_event.set()
            self._discard = True
            if self._status is not ScanStatus.RUNNING:
                return
            thread = self._thread
            if thread is None or not thread.is_alive():
                _log.warning("cannot mark scan aborted (%s): writer thread is not running", reason)
                self._status = ScanStatus.ABORTED
                return
            self._call(
                _Command(
                    lambda conn: self._mark_aborted(conn, reason),
                    flush_first=False,
                    allow_failed=True,
                )
            )
        except Exception:
            _log.exception("abort(%s) failed", reason)

    def close(self) -> None:
        """Stop and join the thread and close the connection. Idempotent.

        A scan that is still ``running`` is aborted first.
        """
        if self._closed:
            return
        if self._status is ScanStatus.RUNNING:
            self.abort("closed")
        self._closed = True
        thread = self._thread
        if thread is not None and thread.is_alive():
            self._discard = True
            self._enqueue_control(_STOP)
            thread.join()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._status is ScanStatus.RUNNING:
            self.abort("exception" if exc_type is not None else "closed")
        self.close()

    def _check_running(self, what: str) -> ScanContext:
        if self._ctx is None:
            raise RuntimeError(f"Writer.{what}() called before start()")
        if self._error is not None:
            raise self._writer_error()
        if self._status is not ScanStatus.RUNNING:
            raise RuntimeError(f"scan is not running (status {self._status})")
        if self._cancel_requested():
            raise WriterError("the scan was cancelled", code="cancelled")
        return self._ctx

    # --- producer side ------------------------------------------------------------------------

    def _put(self, item: _Item) -> None:
        while True:
            if self._error is not None:
                raise self._writer_error()
            if self.cancel_event.is_set() or self._discard:
                return  # cancelled: records are dropped, the scanner stops on its own
            if self._closed or self._thread is None:
                raise WriterError("the scan database writer is not running", code="closed")
            try:
                self._queue.put(item, timeout=_POLL_S)
                return
            except queue.Full:
                continue

    def _writer_error(self) -> WriterError:
        exc = self._error
        if exc is None:
            return WriterError("the scan database writer failed", code="writer_failed")
        return sqlite_writer_error(exc)

    # --- controller side ----------------------------------------------------------------------

    def _enqueue_control(self, item: _Item) -> None:
        """Queue a command/stop marker regardless of cancellation; fail if the thread died."""
        thread = self._thread
        while True:
            if thread is None or not thread.is_alive():
                raise WriterError("the scan database writer thread is not running", code="dead")
            try:
                self._queue.put(item, timeout=_POLL_S)
                return
            except queue.Full:
                continue

    def _call(self, cmd: _Command) -> object:
        self._enqueue_control(cmd)
        thread = self._thread
        while not cmd.done.wait(_POLL_S):
            if thread is None or not thread.is_alive():
                if cmd.done.is_set():
                    break
                raise WriterError("the scan database writer thread died", code="dead")
        if cmd.exc is not None:
            raise cmd.exc
        return cmd.result

    # --- writer thread ------------------------------------------------------------------------

    def _run(self) -> None:
        conn: sqlite3.Connection | None = None
        try:
            try:
                conn = open_scan_db(self.db_path)
            except BaseException as exc:
                self._fail(exc, None)
            while True:
                timeout: float | None = None
                if self._pending_rows:
                    timeout = max(
                        0.0, self._pending_since + self._flush_interval_s - time.monotonic()
                    )
                try:
                    item = self._queue.get(timeout=timeout)
                except queue.Empty:
                    self._safe_flush(conn)
                    continue
                if item is _STOP:
                    if self._error is None and not self._discard:
                        self._safe_flush(conn)
                    break
                if isinstance(item, _Command):
                    self._run_command(conn, item)
                    continue
                if not isinstance(item, tuple):
                    raise TypeError(f"unexpected queue item {item!r}")
                if self._error is not None or self._discard:
                    continue  # drain and drop: producers must never stay blocked
                kind, records = item
                if not self._pending_rows:
                    self._pending_since = time.monotonic()
                if kind == _DIRS:
                    self._pending_dirs.append(records)
                else:
                    self._pending_files.append(records)
                self._pending_rows += len(records)
                if self._pending_rows >= self._batch_rows:
                    self._safe_flush(conn)
        except BaseException as exc:  # a bug in the loop itself: never leave producers hanging
            self._fail(exc, conn)
        finally:
            self._clear_pending()
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    _log.exception("closing scan.db failed")

    def _run_command(self, conn: sqlite3.Connection | None, cmd: _Command) -> None:
        try:
            if self._discard or not cmd.flush_first:
                self._clear_pending()
            else:
                self._safe_flush(conn)
            if self._error is not None and not cmd.allow_failed:
                raise self._writer_error()
            cmd.result = cmd.fn(conn)
        except BaseException as exc:
            cmd.exc = exc
        finally:
            cmd.done.set()

    def _clear_pending(self) -> None:
        self._pending_dirs = []
        self._pending_files = []
        self._pending_rows = 0

    def _safe_flush(self, conn: sqlite3.Connection | None) -> None:
        if not self._pending_rows:
            return
        if self._error is not None or self._discard or conn is None:
            self._clear_pending()
            return
        try:
            self._flush(conn)
        except BaseException as exc:
            self._fail(exc, conn)

    def _flush(self, conn: sqlite3.Connection) -> None:
        dirs = [r for chunk in self._pending_dirs for r in chunk]
        files = [r for chunk in self._pending_files for r in chunk]
        self._clear_pending()
        conn.execute("BEGIN")
        try:
            if dirs:
                dirs.sort(key=_by_id)  # parents (smaller ids) before children
                conn.executemany(_DIR_INSERT, dirs)
            if files:
                conn.executemany(_FILE_INSERT, files)
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        self.rows_written += len(dirs) + len(files)

    def _fail(self, exc: BaseException, conn: sqlite3.Connection | None) -> None:
        """Record the first failure, cancel producers and mark the scan aborted."""
        first = self._error is None
        if first:
            self._error = exc
        self.cancel_event.set()
        self._clear_pending()
        if first:
            _log.error("scan.db writer failed: %r", exc)
        if conn is not None and self._scan_id is not None:
            try:
                self._mark_aborted(conn, f"writer failed: {exc!r}")
            except Exception:
                _log.exception("could not mark the scan aborted (purge_stale removes it later)")
        if self._status is ScanStatus.RUNNING:
            self._status = ScanStatus.ABORTED

    def _begin(
        self, conn: sqlite3.Connection | None, preflight: Preflight, plan: ScanPlan
    ) -> object:
        if conn is None or self._error is not None:
            exc = self._error
            if isinstance(exc, StadvError) and not isinstance(exc, WriterError):
                raise exc  # UnsafeLocationError / ScanDbUnavailableError keep their meaning
            raise self._writer_error()
        scan_uid = uuid.uuid4().hex
        started_at = int(time.time())
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                base = int(conn.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM dir").fetchone()[0])
                cur = conn.execute(
                    "INSERT INTO scan (scan_uid, root, root_key, started_at, status, strategy, "
                    "media, fs_type, volume_serial, cluster_size) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        scan_uid,
                        preflight.root,
                        preflight.root_key,
                        started_at,
                        ScanStatus.RUNNING.value,
                        plan.strategy.value,
                        preflight.media.value,
                        preflight.fs_type.value,
                        preflight.volume_serial,
                        preflight.cluster_size,
                    ),
                )
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        except BaseException as exc:
            self._fail(exc, conn)
            raise self._writer_error() from exc
        scan_id = cur.lastrowid
        if scan_id is None:
            raise WriterError("inserting the scan row returned no id", code="writer_failed")
        self._scan_id = scan_id
        self._preflight = preflight
        self._strategy = plan.strategy.value
        self._status = ScanStatus.RUNNING
        return ScanContext(
            scan_id=scan_id,
            scan_uid=scan_uid,
            root=preflight.root,
            root_key=preflight.root_key,
            dir_id_base=base,
            started_at=started_at,
        )

    def _finish(self, conn: sqlite3.Connection | None, stats: ScanStats) -> object:
        ctx = self._ctx
        if conn is None or ctx is None:
            raise WriterError("the scan database is not open", code="writer_failed")
        errors = max(stats.errors, self.error_count)
        finished_at = int(time.time())
        try:
            # abort() may have run after finish_scan() queued this command: queued rows were
            # then dropped, so the scan is incomplete and must never become 'completed'.
            if self._cancel_requested():
                raise _Cancelled
            conn.execute("BEGIN")
            try:
                if not self._aggregated:
                    queries.aggregate(conn, ctx.scan_id)
                if self._cancel_requested():
                    raise _Cancelled
                cur = conn.execute(
                    "UPDATE scan SET status = ?, finished_at = ?, entries = ?, errors = ? "
                    "WHERE id = ? AND status = ?",
                    (
                        ScanStatus.COMPLETED.value,
                        finished_at,
                        stats.entries,
                        errors,
                        ctx.scan_id,
                        ScanStatus.RUNNING.value,
                    ),
                )
                if cur.rowcount != 1:
                    raise WriterError(
                        "the scan row is no longer running; not marking it completed",
                        code="writer_failed",
                    )
                if self._cancel_requested():
                    raise _Cancelled
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        except _Cancelled:
            try:
                self._mark_aborted(conn, "cancelled while finishing")
            except Exception:
                _log.exception("could not mark the scan aborted (purge_stale removes it later)")
            raise WriterError("the scan was cancelled", code="cancelled") from None
        except BaseException as exc:
            self._fail(exc, conn)
            raise self._writer_error() from exc
        self._status = ScanStatus.COMPLETED
        try:
            removed = queries.retention(conn, ctx.root_key, ctx.scan_id)
            if removed:
                _log.info("retention removed %d older overlapping scan(s)", removed)
        except Exception:
            _log.exception("retention failed; older scans are kept until the next scan")
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        except sqlite3.Error:
            _log.exception("wal_checkpoint(TRUNCATE) failed")
        try:
            row = queries.get_scan(conn, ctx.scan_id)
        except sqlite3.Error:
            _log.exception("re-reading the completed scan row failed")
            row = None
        if row is None:
            # The scan is committed; report it from the values just written.
            pre = self._preflight
            return ScanRow(
                id=ctx.scan_id,
                scan_uid=ctx.scan_uid,
                root=ctx.root,
                root_key=ctx.root_key,
                started_at=ctx.started_at,
                finished_at=finished_at,
                status=ScanStatus.COMPLETED,
                strategy=self._strategy,
                media=pre.media if pre is not None else Media.UNKNOWN,
                fs_type=pre.fs_type.value if pre is not None else None,
                volume_serial=pre.volume_serial if pre is not None else None,
                cluster_size=pre.cluster_size if pre is not None else None,
                entries=stats.entries,
                errors=errors,
            )
        return row

    def _aggregate_now(self, conn: sqlite3.Connection | None) -> object:
        ctx = self._ctx
        if conn is None or ctx is None:
            raise WriterError("the scan database is not open", code="writer_failed")
        if self._cancel_requested():
            raise WriterError("the scan was cancelled", code="cancelled")
        try:
            queries.aggregate(conn, ctx.scan_id)
        except BaseException as exc:
            self._fail(exc, conn)
            raise self._writer_error() from exc
        self._aggregated = True
        return None

    def _insert_findings(
        self, conn: sqlite3.Connection | None, records: list[FindingRecord]
    ) -> object:
        ctx = self._ctx
        if conn is None or ctx is None:
            raise WriterError("the scan database is not open", code="writer_failed")
        if self._cancel_requested():
            raise WriterError("the scan was cancelled", code="cancelled")
        try:
            conn.execute("BEGIN")
            try:
                row = conn.execute(
                    "SELECT status FROM scan WHERE id = ?", (ctx.scan_id,)
                ).fetchone()
                if row is None or row[0] != ScanStatus.RUNNING.value:
                    raise WriterError(
                        "the scan row is no longer running; findings not written",
                        code="writer_failed",
                    )
                conn.executemany(_FINDING_INSERT, records)
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        except BaseException as exc:
            self._fail(exc, conn)
            raise sqlite_writer_error(exc, "writing findings failed") from exc
        self.findings_written += len(records)
        return len(records)

    def _update_file_ids(
        self, conn: sqlite3.Connection | None, items: list[tuple[str, int, str]]
    ) -> object:
        ctx = self._ctx
        if conn is None or ctx is None:
            raise WriterError("the scan database is not open", code="writer_failed")
        if self._cancel_requested():
            raise WriterError("the scan was cancelled", code="cancelled")
        dirs = [(fid, tid, ctx.scan_id) for kind, tid, fid in items if kind == "dir"]
        files = [(fid, tid, ctx.scan_id) for kind, tid, fid in items if kind == "file"]
        try:
            conn.execute("BEGIN")
            try:
                n = 0
                if dirs:
                    n += conn.executemany(
                        "UPDATE dir SET file_id = ? WHERE id = ? AND scan_id = ?", dirs
                    ).rowcount
                if files:
                    n += conn.executemany(
                        "UPDATE file SET file_id = ? WHERE id = ? AND dir_id IN "
                        "(SELECT id FROM dir WHERE scan_id = ?)",
                        files,
                    ).rowcount
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        except BaseException as exc:
            self._fail(exc, conn)
            raise sqlite_writer_error(exc, "writing file ids failed") from exc
        return n

    def _cancel_requested(self) -> bool:
        return self._discard or self.cancel_event.is_set()

    def _mark_aborted(self, conn: sqlite3.Connection | None, reason: str) -> None:
        scan_id = self._scan_id
        if conn is None or scan_id is None:
            return
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        conn.execute(
            "UPDATE scan SET status = ?, finished_at = ? WHERE id = ? AND status = ?",
            (ScanStatus.ABORTED.value, int(time.time()), scan_id, ScanStatus.RUNNING.value),
        )
        if self._status is ScanStatus.RUNNING:
            _log.warning("scan %d aborted: %s", scan_id, reason)
            self._status = ScanStatus.ABORTED
