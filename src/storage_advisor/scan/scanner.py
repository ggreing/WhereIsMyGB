r"""Scanner protocol and the scandir-based walker (DESIGN §4.2). Owner: scanner agent.

Hard rules for every Scanner implementation:

* Metadata only: ``os.scandir`` + ``DirEntry.stat(follow_symlinks=False)``. Never open file
  contents, never call ``DirEntry.is_dir()``/``is_file()`` with the default
  ``follow_symlinks=True``, never ``os.walk``.
* Classify every entry with ``core.attrs.classify_entry(attrs, tag, is_directory(attrs))``
  (POSIX: ``core.attrs.posix_attrs(st_mode, name)``) and obey the kind:
  descend only NORMAL_DIR (and SYNC_DIR when ``ScanPlan.descend_sync_dirs`` opts in,
  ADR-0009); never follow reparse points; never open or call ``platform.fileid`` on
  CLOUD_* or SYNC_* entries. The root's own metadata comes from
  ``platform.fileid.entry_stat`` (parent listing), never from opening it.
* Walk with ``paths.to_extended(root)``; record ``paths.from_extended`` display paths built
  with ``paths.join``; keys with ``paths.key_from_canonical``.
* Sizes: CLOUD_FILE -> ``alloc_est=0``; LINK_FILE -> ``size=0, alloc_est=0``;
  WOF/Dedup NON_LINK_REPARSE_FILE or COMPRESSED/SPARSE -> ``platform.fileid.compressed_size``
  (flag ALLOC_EXACT; fall back to ``core.sizes.estimate_alloc``); any other reparse tag and
  everything else -> ``core.sizes.estimate_alloc(size, preflight cluster_size, fs_type)``.
* Names that are not valid Unicode (lone surrogates) are stored under
  ``paths.display_name`` with ``NAME_LOSSY``; such directories are never descended.
* Sibling directories whose keys collide (per-directory case-sensitive folders) are not
  stored twice: the second one is skipped with an error and the parent gets ``PARTIAL``.
* M1 records ``file_id=None`` everywhere and does not measure nlink.
* Errors are counted per directory/entry and the walk continues (DENIED / PARTIAL flags).
* Stop promptly when ``cancel`` is set or a ``put_*`` raises ``WriterError``; return stats
  with ``cancelled=True`` in that case.

Windows facts (measured 2026-11-01, Python 3.13, non-admin): ``DirEntry.stat()`` from
scandir gives ``st_file_attributes``, ``st_reparse_tag`` and ``st_birthtime_ns`` without
opening the file, but ``st_nlink == 0`` and ``st_ino == 0``. The OneDrive root
(``%USERPROFILE%\OneDrive``) reports attrs ``0x431`` and tag ``0x9000701A`` (Cloud Files
family, no recall bits) -> SYNC_DIR; its subfolders report no reparse bit.

Design of :class:`ScandirScanner`:

* The *coordinator* is the thread that called :meth:`ScandirScanner.scan`. It owns the dir
  id allocator (``store.writer.IdAllocator`` started at ``ctx.dir_id_base``), all buffers,
  all ``sink`` calls and ``progress_cb``. Workers (a ``ThreadPoolExecutor`` for
  ``SCANDIR_PARALLEL``, or the coordinator itself for ``SCANDIR_SEQUENTIAL``) only list
  one directory each and return a ``_DirResult``.
* A directory's id is allocated when its parent's listing is processed (so child id >
  parent id). Its own ``DirRecord`` is queued (appended to the coordinator's dir buffer)
  when its *own* listing has been processed, which lets the record carry ``DENIED`` /
  ``PARTIAL``; that is still before any task for its children exists. The buffer reaches
  the sink in batches, always ahead of every record that references it. Leaf directories
  (links, cloud placeholders, excludes) are queued immediately at discovery, right after
  their parent's record.
* Buffers are flushed dirs-first, so every file row and child dir row reaches the sink
  after the dir row it references.
* Paths: entry names come from directory enumeration, so every descendant inherits the
  on-disk casing of the canonical root and of each name. Display paths are therefore
  built with the pure ``paths.join`` and keys with the pure ``paths.key_from_canonical``;
  no per-entry system call is made to canonicalize anything.
"""

from __future__ import annotations

import os
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from typing import Any, Protocol

from storage_advisor.core import paths
from storage_advisor.core.attrs import (
    CLOUD_PLACEHOLDER_MASK,
    EXACT_ALLOC_REPARSE_TAGS,
    FILE_ATTRIBUTE_COMPRESSED,
    FILE_ATTRIBUTE_DIRECTORY,
    FILE_ATTRIBUTE_HIDDEN,
    FILE_ATTRIBUTE_REPARSE_POINT,
    FILE_ATTRIBUTE_SPARSE_FILE,
    FILE_ATTRIBUTE_SYSTEM,
    EntryKind,
    classify_entry,
    dir_flags_for,
    file_flags_for,
    is_directory,
    posix_attrs,
)
from storage_advisor.core.errors import WriterError
from storage_advisor.core.models import (
    DirFlags,
    DirRecord,
    FileFlags,
    FileRecord,
    FsType,
    ProgressCallback,
    RecordSink,
    ScanContext,
    ScanError,
    ScanPlan,
    ScanProgress,
    ScanStats,
    ScanStrategy,
    ext_of,
)
from storage_advisor.core.sizes import estimate_alloc
from storage_advisor.platform import fileid
from storage_advisor.store.writer import IdAllocator

__all__ = ["ScandirScanner", "Scanner"]

_IS_WINDOWS = sys.platform == "win32"

#: Minimum seconds between two progress callbacks (at most ~10 per second).
PROGRESS_INTERVAL_S = 0.1
#: Flush the coordinator buffers once this many records are pending.
FLUSH_RECORDS = 1000
#: Upper bound of one ``put_files`` / ``put_dirs`` list.
MAX_BATCH = 2000
#: Workers re-check the cancel tokens every this many directory entries.
CANCEL_CHECK_EVERY = 256
#: In-flight directory listings per worker thread (bounds memory of finished results).
INFLIGHT_PER_WORKER = 4

# Entries without any of these attribute bits take the fast path (NORMAL_FILE, flags 0).
_SLOW_FILE_MASK = (
    FILE_ATTRIBUTE_DIRECTORY
    | FILE_ATTRIBUTE_REPARSE_POINT
    | CLOUD_PLACEHOLDER_MASK
    | FILE_ATTRIBUTE_HIDDEN
    | FILE_ATTRIBUTE_SYSTEM
    | FILE_ATTRIBUTE_COMPRESSED
    | FILE_ATTRIBUTE_SPARSE_FILE
)
_NEEDS_EXACT_ALLOC = FILE_ATTRIBUTE_COMPRESSED | FILE_ATTRIBUTE_SPARSE_FILE
_LEAF_DIR_KINDS = frozenset({EntryKind.LINK_DIR, EntryKind.CLOUD_DIR})
_NOT_LISTED = int(DirFlags.PARTIAL | DirFlags.NAME_LOSSY)


def _windows_attrs(st: Any, name: str) -> tuple[int, int]:
    """``(attrs, reparse_tag)`` straight from the Windows find data (no system call)."""
    return int(st.st_file_attributes), int(st.st_reparse_tag)


def _posix_attrs(st: Any, name: str) -> tuple[int, int]:
    """``(attrs, reparse_tag)`` synthesized from an ``lstat`` mode."""
    return posix_attrs(int(st.st_mode), name)


#: Attribute extractor for the running platform (tests may swap it for fake stat results).
#: ``st`` is an ``os.stat_result`` from ``DirEntry.stat`` or a ``platform.fileid.EntryStat``.
entry_attrs: Callable[[Any, str], tuple[int, int]] = _windows_attrs if _IS_WINDOWS else _posix_attrs


def _name_error(path: str) -> ScanError:
    return ScanError(
        path=path,
        winerror=None,
        message="the name is not valid Unicode; recorded under a display name, never acted on",
        op="name",
    )


def _os_error(path: str, exc: OSError, op: str) -> ScanError:
    """Convert an OSError into a ScanError (``winerror`` on Windows, ``errno`` elsewhere)."""
    code = getattr(exc, "winerror", None)
    if code is None:
        code = exc.errno
    return ScanError(path=path, winerror=code, message=exc.strerror or str(exc), op=op)


def _exact_alloc(ext_path: str) -> int | None:
    """``GetCompressedFileSizeW`` via ``platform.fileid``; None if unavailable."""
    try:
        return fileid.compressed_size(ext_path)
    except (OSError, ValueError):
        return None


class Scanner(Protocol):
    """A walker that streams DirRecord/FileRecord batches into a RecordSink."""

    def scan(
        self,
        ctx: ScanContext,
        plan: ScanPlan,
        sink: RecordSink,
        cancel: threading.Event,
        progress_cb: ProgressCallback | None = None,
    ) -> ScanStats:
        """Walk ``ctx.root`` and return totals.

        * The root dir record gets ``id=ctx.dir_id_base``, ``parent_id=None``, flag
          ``DirFlags.SCAN_ROOT``; every other dir id is allocated by the coordinator when
          the dir is discovered (strictly increasing, child > parent), and the dir record
          is sent to ``sink.put_dirs`` BEFORE any task for its children is submitted.
        * Batches: send lists of roughly 500-2000 records.
        * ``progress_cb`` is called from the thread that called ``scan`` (never from
          workers), at most ~10 times per second, plus once at the end.
        """
        ...


@dataclass(slots=True)
class _DirTask:
    """A directory whose id is allocated and whose listing is still to be done."""

    id: int
    parent_id: int | None
    ext_path: str
    """Path handed to ``os.scandir`` (``\\\\?\\`` form on Windows)."""
    path: str
    """Canonical display path."""
    key: str
    attrs: int
    mtime_ns: int | None
    flags: int


@dataclass(slots=True)
class _SubDir:
    """A directory entry found while listing a parent."""

    name: str
    ext_path: str
    attrs: int
    mtime_ns: int | None
    kind: EntryKind
    lossy: bool = False
    """``name`` is a display form (the on-disk name is not valid Unicode)."""


@dataclass(slots=True)
class _DirResult:
    """Everything one worker learned from listing one directory."""

    task: _DirTask
    flags: int
    files: list[FileRecord] = field(default_factory=list)
    subdirs: list[_SubDir] = field(default_factory=list)
    errors: list[ScanError] = field(default_factory=list)
    logical: int = 0
    alloc: int = 0
    cloud: int = 0
    reparse_skipped: int = 0
    cancelled: bool = False


class _StopScan(Exception):
    """Internal: the sink failed (WriterError); unwind the walk."""


class ScandirScanner:
    """Iterative ``os.scandir`` walker with an optional thread pool (``plan.workers``).

    ``cluster_size`` and ``fs_type`` come from the Preflight and drive
    ``core.sizes.estimate_alloc``.
    """

    def __init__(self, *, cluster_size: int, fs_type: FsType) -> None:
        self.cluster_size = cluster_size
        self.fs_type = fs_type

    # --- worker side ---------------------------------------------------------------------------

    def _list_dir(self, task: _DirTask, stop: Callable[[], bool]) -> _DirResult:
        """List one directory (runs on a worker thread; touches no shared mutable state)."""
        res = _DirResult(task=task, flags=task.flags)
        if stop():
            res.cancelled = True
            return res
        try:
            it = os.scandir(task.ext_path)
        except OSError as exc:
            res.flags |= DirFlags.DENIED
            res.errors.append(_os_error(task.path, exc, "scandir"))
            return res

        get_attrs = entry_attrs
        cluster = self.cluster_size
        fs_type = self.fs_type
        dir_id = task.id
        files = res.files
        subdirs = res.subdirs
        count = 0
        with it:
            try:
                for entry in it:
                    count += 1
                    if count % CANCEL_CHECK_EVERY == 0 and stop():
                        res.cancelled = True
                        return res
                    name = entry.name
                    lossy = not (name.isascii() or paths.is_storable(name))
                    if lossy:
                        name = paths.display_name(name)
                        res.errors.append(_name_error(paths.join(task.path, name)))
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError as exc:
                        res.errors.append(_os_error(paths.join(task.path, name), exc, "stat"))
                        continue
                    attrs, tag = get_attrs(st, name)
                    mtime_ns = st.st_mtime_ns

                    if not attrs & _SLOW_FILE_MASK and not lossy:
                        # Fast path: plain local file.
                        size = st.st_size
                        alloc = estimate_alloc(size, cluster, fs_type)
                        files.append(
                            FileRecord(
                                dir_id,
                                name,
                                ext_of(name),
                                size,
                                alloc,
                                mtime_ns,
                                getattr(st, "st_birthtime_ns", None),
                                attrs,
                                0,
                            )
                        )
                        res.logical += size
                        res.alloc += alloc
                        continue

                    if is_directory(attrs):
                        kind = classify_entry(attrs, tag, True)
                        subdirs.append(_SubDir(name, entry.path, attrs, mtime_ns, kind, lossy))
                        continue

                    rec = self._file_record(dir_id, name, entry.path, st, attrs, tag)
                    if lossy:
                        rec = rec._replace(flags=rec.flags | FileFlags.NAME_LOSSY)
                    files.append(rec)
                    res.logical += rec.size
                    res.alloc += rec.alloc_est
                    if rec.flags & FileFlags.CLOUD:
                        res.cloud += rec.size
                    elif rec.flags & FileFlags.REPARSE:
                        res.reparse_skipped += 1
            except OSError as exc:
                # The enumeration itself failed midway: children are incomplete.
                res.flags |= DirFlags.PARTIAL
                res.errors.append(_os_error(task.path, exc, "scandir"))
        return res

    def _file_record(
        self, dir_id: int, name: str, ext_path: str, st: Any, attrs: int, tag: int
    ) -> FileRecord:
        """Build the record of a non-directory entry that missed the fast path."""
        kind = classify_entry(attrs, tag, False)
        flags = int(file_flags_for(kind, attrs))
        size: int = st.st_size
        if kind is EntryKind.CLOUD_FILE:
            # Placeholder: data is in the cloud; never opened, local allocation 0.
            alloc = 0
        elif kind is EntryKind.LINK_FILE:
            size = 0
            alloc = 0
        elif (kind is EntryKind.NON_LINK_REPARSE_FILE and tag in EXACT_ALLOC_REPARSE_TAGS) or (
            kind is EntryKind.NORMAL_FILE and attrs & _NEEDS_EXACT_ALLOC
        ):
            exact = _exact_alloc(ext_path)
            if exact is not None:
                alloc = exact
                flags |= FileFlags.ALLOC_EXACT
            else:
                alloc = estimate_alloc(size, self.cluster_size, self.fs_type)
        else:
            # NORMAL_FILE (hidden/system), SYNC_FILE and reparse files behind any tag other
            # than WOF/Dedup (ProjFS, HSM, vendor filters): cluster rounding, nothing opened.
            alloc = estimate_alloc(size, self.cluster_size, self.fs_type)
        return FileRecord(
            dir_id,
            name,
            ext_of(name),
            size,
            alloc,
            st.st_mtime_ns,
            getattr(st, "st_birthtime_ns", None),
            attrs,
            flags,
        )

    # --- coordinator side ----------------------------------------------------------------------

    def scan(
        self,
        ctx: ScanContext,
        plan: ScanPlan,
        sink: RecordSink,
        cancel: threading.Event,
        progress_cb: ProgressCallback | None = None,
    ) -> ScanStats:
        """See :meth:`Scanner.scan`.

        ``cancel`` and ``sink.cancel_event`` are both honoured. A ``WriterError`` raised by
        the sink ends the walk with ``cancelled=True`` (the writer keeps the cause).
        """
        walk = _Walk(self, ctx, plan, sink, cancel, progress_cb)
        return walk.run()


class _Walk:
    """State of one :meth:`ScandirScanner.scan` call (coordinator thread only)."""

    def __init__(
        self,
        scanner: ScandirScanner,
        ctx: ScanContext,
        plan: ScanPlan,
        sink: RecordSink,
        cancel: threading.Event,
        progress_cb: ProgressCallback | None,
    ) -> None:
        self.scanner = scanner
        self.ctx = ctx
        self.plan = plan
        self.sink = sink
        self.cancel = cancel
        self.progress_cb = progress_cb
        self.halt = threading.Event()
        """Internal stop flag (set on exceptions so workers return quickly)."""

        self.ids = IdAllocator(ctx.dir_id_base)
        self.dir_buf: list[DirRecord] = []
        self.file_buf: list[FileRecord] = []
        self.err_buf: list[ScanError] = []
        self.pending: list[_DirTask] = []

        self.dirs = 0
        self.files = 0
        self.logical = 0
        self.alloc = 0
        self.cloud = 0
        self.errors = 0
        self.denied = 0
        self.partial = 0
        self.reparse_skipped = 0
        self.excluded = 0
        self.current: str | None = None

        self.started = time.monotonic()
        self.last_progress = 0.0

        root_key = ctx.root_key
        self.descend_sync = plan.descend_sync_dirs
        self.exclude_names = plan.exclude_names
        self.exclude_keys = frozenset(
            k
            for k in (_trim_key(raw) for raw in plan.exclude_keys)
            if k and not paths.is_same_or_ancestor(k, root_key)
        )

    # --- stop handling -------------------------------------------------------------------------

    def stop_requested(self) -> bool:
        """True once the caller, the sink or the walk itself asked to stop."""
        return self.halt.is_set() or self.cancel.is_set() or self.sink.cancel_event.is_set()

    # --- record emission -----------------------------------------------------------------------

    def _emit_dir(self, rec: DirRecord) -> None:
        self.dir_buf.append(rec)
        self.dirs += 1
        if rec.flags & DirFlags.DENIED:
            self.denied += 1
        elif rec.flags & _NOT_LISTED:
            self.partial += 1

    def _flush(self, force: bool = False) -> None:
        """Send buffered records, dirs first. Raises _StopScan if the sink failed."""
        if not force and len(self.dir_buf) + len(self.file_buf) < FLUSH_RECORDS:
            return
        try:
            while self.dir_buf:
                chunk, self.dir_buf = self.dir_buf[:MAX_BATCH], self.dir_buf[MAX_BATCH:]
                self.sink.put_dirs(chunk)
            while self.file_buf:
                chunk2, self.file_buf = self.file_buf[:MAX_BATCH], self.file_buf[MAX_BATCH:]
                self.sink.put_files(chunk2)
            if self.err_buf:
                errs, self.err_buf = self.err_buf, []
                self.sink.put_errors(errs)
        except WriterError as exc:
            raise _StopScan from exc

    def _progress(self, final: bool = False) -> None:
        if self.progress_cb is None:
            return
        now = time.monotonic()
        if not final and now - self.last_progress < PROGRESS_INTERVAL_S:
            return
        self.last_progress = now
        self.progress_cb(
            ScanProgress(
                dirs=self.dirs,
                files=self.files,
                logical_bytes=self.logical,
                alloc_bytes=self.alloc,
                errors=self.errors,
                elapsed_s=now - self.started,
                current=self.current,
            )
        )

    # --- walk ----------------------------------------------------------------------------------

    def _root_task(self) -> _DirTask | None:
        """Emit or prepare the root. Returns the task to list, or None for a leaf root."""
        ctx = self.ctx
        root_id = self.ids.allocate()
        ext_root = paths.to_extended(ctx.root)
        name = os.path.basename(ctx.root.rstrip("\\/")) or ctx.root  # noqa: PTH119
        try:
            # Parent listing, never an open: the root may be a cloud entry (DESIGN §4.2).
            st = fileid.entry_stat(ext_root)
        except OSError as exc:
            self._record_errors([_os_error(ctx.root, exc, "stat")])
            self._emit_dir(
                DirRecord(
                    root_id,
                    ctx.scan_id,
                    None,
                    ctx.root,
                    ctx.root_key,
                    0,
                    None,
                    int(DirFlags.SCAN_ROOT | DirFlags.DENIED),
                )
            )
            return None
        attrs, tag = entry_attrs(st, name)
        mtime_ns = st.st_mtime_ns
        if not is_directory(attrs):
            # Preflight refuses non-directories; be defensive anyway.
            self._record_errors(
                [ScanError(ctx.root, None, "scan root is not a directory", op="other")]
            )
            self._emit_dir(
                DirRecord(
                    root_id,
                    ctx.scan_id,
                    None,
                    ctx.root,
                    ctx.root_key,
                    attrs,
                    mtime_ns,
                    int(DirFlags.SCAN_ROOT | DirFlags.DENIED),
                )
            )
            return None
        kind = classify_entry(attrs, tag, True)
        flags = int(dir_flags_for(kind, attrs) | DirFlags.SCAN_ROOT)
        sync_leaf = kind is EntryKind.SYNC_DIR and not self.descend_sync
        if kind in _LEAF_DIR_KINDS or sync_leaf:
            if kind is EntryKind.LINK_DIR:
                self.reparse_skipped += 1
            if sync_leaf:
                # The router refuses sync roots unless opted in; be defensive anyway.
                flags |= DirFlags.EXCLUDED
                self.excluded += 1
            self._emit_dir(
                DirRecord(
                    root_id, ctx.scan_id, None, ctx.root, ctx.root_key, attrs, mtime_ns, flags
                )
            )
            return None
        return _DirTask(root_id, None, ext_root, ctx.root, ctx.root_key, attrs, mtime_ns, flags)

    def _record_errors(self, errors: list[ScanError]) -> None:
        self.errors += len(errors)
        self.err_buf.extend(errors)

    def _handle(self, res: _DirResult) -> None:
        """Process one finished listing: emit its records and queue its subdirectories."""
        task = res.task
        scan_id = self.ctx.scan_id
        self.current = task.path
        errors = res.errors
        if res.files:
            self.file_buf.extend(res.files)
            self.files += len(res.files)
        self.logical += res.logical
        self.alloc += res.alloc
        self.cloud += res.cloud
        self.reparse_skipped += res.reparse_skipped

        join = paths.join
        key_of = paths.key_from_canonical
        exclude_names = self.exclude_names
        exclude_keys = self.exclude_keys
        descend_sync = self.descend_sync
        parent_flags = res.flags
        leaves: list[DirRecord] = []
        new_tasks: list[_DirTask] = []
        seen: set[str] = set()
        # One block per listing: ids follow listing order and exceed the parent's id.
        for did, sd in zip(self.ids.allocate_block(len(res.subdirs)), res.subdirs, strict=True):
            path = join(task.path, sd.name)
            key = key_of(path)
            if key in seen:
                # Two on-disk names, one key (per-directory case-sensitive folder): storing
                # both would violate UNIQUE(scan_id, path_key) and abort the whole scan.
                # Skip the second one (and its subtree); the parent is incomplete.
                parent_flags |= DirFlags.PARTIAL
                if errors is res.errors:
                    errors = list(errors)
                errors.append(
                    ScanError(
                        path=path,
                        winerror=None,
                        message="the name collides with a sibling folder after case folding; "
                        "not scanned",
                        op="other",
                    )
                )
                continue
            seen.add(key)
            flags = int(dir_flags_for(sd.kind, sd.attrs))
            leaf = True
            if sd.lossy:
                # The stored path is a display form: it cannot be listed or acted on.
                flags |= DirFlags.NAME_LOSSY
            elif sd.kind is EntryKind.LINK_DIR:
                self.reparse_skipped += 1
            elif sd.kind is EntryKind.CLOUD_DIR:
                pass
            elif (
                # Sync folders (Cloud Files tag, no recall bits) are excluded leaves unless
                # the plan opts in (DESIGN §4.2, ADR-0009).
                (sd.kind is EntryKind.SYNC_DIR and not descend_sync)
                or (exclude_names and sd.name.casefold() in exclude_names)
                or key in exclude_keys
            ):
                flags |= DirFlags.EXCLUDED
                self.excluded += 1
            else:
                leaf = False
            if leaf:
                leaves.append(
                    DirRecord(did, scan_id, task.id, path, key, sd.attrs, sd.mtime_ns, flags)
                )
            else:
                new_tasks.append(
                    _DirTask(did, task.id, sd.ext_path, path, key, sd.attrs, sd.mtime_ns, flags)
                )
        # The parent's record goes first (its children reference it); it carries PARTIAL
        # when a colliding sibling was skipped.
        self._emit_dir(
            DirRecord(
                task.id,
                scan_id,
                task.parent_id,
                task.path,
                task.key,
                task.attrs,
                task.mtime_ns,
                parent_flags,
            )
        )
        for leaf_rec in leaves:
            self._emit_dir(leaf_rec)
        if errors:
            self._record_errors(errors)
        # Reverse so that the LIFO stack pops children in listing order (depth first keeps
        # the number of pending tasks small).
        new_tasks.reverse()
        self.pending.extend(new_tasks)
        self._flush()

    def run(self) -> ScanStats:
        cancelled = False
        try:
            root = self._root_task()
            if root is not None:
                self.pending.append(root)
                if self.plan.strategy is ScanStrategy.SCANDIR_PARALLEL and self.plan.workers > 1:
                    cancelled = self._run_parallel()
                else:
                    cancelled = self._run_sequential()
            if not cancelled:
                self._flush(force=True)
        except _StopScan:
            cancelled = True
        finally:
            self.halt.set()
        if cancelled:
            # Best effort: the writer discards these when aborting anyway.
            self.dir_buf.clear()
            self.file_buf.clear()
        self._progress(final=True)
        return ScanStats(
            dirs=self.dirs,
            files=self.files,
            logical_bytes=self.logical,
            alloc_bytes=self.alloc,
            cloud_bytes=self.cloud,
            errors=self.errors,
            denied_dirs=self.denied,
            reparse_skipped=self.reparse_skipped,
            excluded_dirs=self.excluded,
            elapsed_s=time.monotonic() - self.started,
            cancelled=cancelled,
            partial_dirs=self.partial,
        )

    def _run_sequential(self) -> bool:
        list_dir = self.scanner._list_dir
        stop = self.stop_requested
        while self.pending:
            if stop():
                return True
            res = list_dir(self.pending.pop(), stop)
            if res.cancelled:
                return True
            self._handle(res)
            self._progress()
        return False

    def _run_parallel(self) -> bool:
        list_dir = self.scanner._list_dir
        stop = self.stop_requested
        workers = self.plan.workers
        max_inflight = workers * INFLIGHT_PER_WORKER
        inflight: set[Future[_DirResult]] = set()
        executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="stadv-scan")
        try:
            while self.pending or inflight:
                if stop():
                    return True
                while self.pending and len(inflight) < max_inflight:
                    inflight.add(executor.submit(list_dir, self.pending.pop(), stop))
                done, still = wait(
                    inflight, timeout=PROGRESS_INTERVAL_S, return_when=FIRST_COMPLETED
                )
                inflight = set(still)
                for fut in done:
                    res = fut.result()
                    if res.cancelled:
                        return True
                    self._handle(res)
                self._progress()
            return False
        finally:
            # Make queued/in-flight listings return immediately, then join the threads.
            self.halt.set()
            executor.shutdown(wait=True, cancel_futures=True)


def _trim_key(key: str) -> str:
    """Drop trailing separators from an exclude key (drive roots keep theirs)."""
    trimmed = key.rstrip("\\/")
    if not trimmed:
        return key
    if trimmed.endswith(":") and len(trimmed) == 2:
        return key
    return trimmed
