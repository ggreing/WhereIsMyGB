"""The single scan.db writer thread (DESIGN §5.1, ADR-0005). Only SQLite files in tmp_path."""

from __future__ import annotations

import random
import sqlite3
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from storage_advisor.core import paths
from storage_advisor.core.errors import UnsafeLocationError, WriterError
from storage_advisor.core.models import (
    DirFlags,
    DirRecord,
    DriveType,
    FileRecord,
    FsType,
    Media,
    Preflight,
    ScanContext,
    ScanError,
    ScanPlan,
    ScanStats,
    ScanStatus,
    ScanStrategy,
)
from storage_advisor.store import queries as store_queries
from storage_advisor.store import schema as schema_mod
from storage_advisor.store import writer as writer_mod
from storage_advisor.store.schema import SCAN_DB_NAME, open_scan_db
from storage_advisor.store.writer import IdAllocator, Writer, _Command

ROOT = "C:\\data" if sys.platform == "win32" else "/data"
PLAN = ScanPlan(strategy=ScanStrategy.SCANDIR_PARALLEL, workers=4)


def preflight(root: str = ROOT) -> Preflight:
    return Preflight(
        root_input=root,
        root=root,
        root_key=paths.key_from_canonical(root),
        volume_root=None,
        volume_guid=None,
        fs_type=FsType.NTFS,
        fs_name="NTFS",
        drive_type=DriveType.FIXED,
        media=Media.SSD,
        cluster_size=4096,
        volume_serial=1234,
        free_bytes=1,
        total_bytes=2,
        is_remote=False,
        is_subst=False,
        elevated=False,
    )


def stats(dirs: int, files: int, *, errors: int = 0, cancelled: bool = False) -> ScanStats:
    return ScanStats(
        dirs=dirs,
        files=files,
        logical_bytes=0,
        alloc_bytes=0,
        cloud_bytes=0,
        errors=errors,
        denied_dirs=0,
        reparse_skipped=0,
        excluded_dirs=0,
        elapsed_s=0.0,
        cancelled=cancelled,
    )


def dir_rec(ctx: ScanContext, did: int, parent: int | None, path: str) -> DirRecord:
    flags = DirFlags.SCAN_ROOT if parent is None else DirFlags.NONE
    return DirRecord(
        did, ctx.scan_id, parent, path, paths.key_from_canonical(path), 0x10, 1, int(flags)
    )


def file_rec(dir_id: int, name: str, size: int = 10, alloc: int = 4096) -> FileRecord:
    return FileRecord(dir_id, name, "bin", size, alloc, 5, 5, 0x20, 0)


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "cache" / SCAN_DB_NAME


def read(db_path: Path, sql: str, *args: object) -> list[tuple[object, ...]]:
    conn = sqlite3.connect(db_path)
    try:
        return [tuple(r) for r in conn.execute(sql, args).fetchall()]
    finally:
        conn.close()


def scan_status(db_path: Path, scan_id: int) -> str:
    return str(read(db_path, "SELECT status FROM scan WHERE id = ?", scan_id)[0][0])


def run_with_timeout(fn: Callable[[], None], timeout: float = 10.0) -> BaseException | None:
    """Run ``fn`` in a thread; fail the test if it does not return within ``timeout``."""
    box: list[BaseException | None] = [None]

    def target() -> None:
        try:
            fn()
        except BaseException as exc:
            box[0] = exc

    t = threading.Thread(target=target, daemon=True)
    t.start()
    t.join(timeout)
    assert not t.is_alive(), "producer stayed blocked after the writer failed"
    return box[0]


# --- IdAllocator --------------------------------------------------------------------------------


def test_id_allocator_is_thread_safe() -> None:
    alloc = IdAllocator(100)
    got: list[int] = []
    lock = threading.Lock()

    def work() -> None:
        mine = [alloc.allocate() for _ in range(2000)]
        mine.extend(alloc.allocate_block(5))
        with lock:
            got.extend(mine)

    threads = [threading.Thread(target=work) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(got) == list(range(100, 100 + 8 * 2005))
    assert alloc.next_id == 100 + 8 * 2005
    with pytest.raises(ValueError):
        alloc.allocate_block(-1)


# --- happy path ---------------------------------------------------------------------------------


def test_happy_path_200k_rows(db_path: Path) -> None:
    n_dirs, files_per_dir = 20_000, 9  # 20k dirs + 180k files = 200k rows
    t0 = time.perf_counter()
    with Writer(db_path) as w:
        ctx = w.start(preflight(), PLAN)
        assert ctx.dir_id_base == 1
        assert len(ctx.scan_uid) == 32
        ids = IdAllocator(ctx.dir_id_base)
        root_id = ids.allocate()
        w.put_dirs([dir_rec(ctx, root_id, None, ROOT)])
        batch_d: list[DirRecord] = []
        batch_f: list[FileRecord] = []
        for i in range(n_dirs - 1):
            did = ids.allocate()
            batch_d.append(dir_rec(ctx, did, root_id, paths.join(ROOT, f"d{i}")))
            batch_f.extend(file_rec(did, f"f{j}") for j in range(files_per_dir))
            if len(batch_d) >= 200:
                w.put_dirs(batch_d)
                w.put_files(batch_f)
                batch_d, batch_f = [], []
        w.put_dirs(batch_d)
        w.put_files(batch_f + [file_rec(root_id, f"r{j}") for j in range(files_per_dir)])
        row = w.finish_scan(stats(n_dirs, n_dirs * files_per_dir))
        assert w.rows_written == n_dirs * (1 + files_per_dir)
    elapsed = time.perf_counter() - t0

    assert row.status is ScanStatus.COMPLETED
    assert row.entries == n_dirs * (1 + files_per_dir)
    assert row.finished_at is not None
    assert row.media is Media.SSD and row.strategy == PLAN.strategy.value
    assert read(db_path, "SELECT COUNT(*) FROM dir") == [(n_dirs,)]
    assert read(db_path, "SELECT COUNT(*) FROM file") == [(n_dirs * files_per_dir,)]
    root_agg = read(db_path, "SELECT agg_files, agg_alloc FROM dir WHERE id = ?", root_id)
    assert root_agg == [(n_dirs * files_per_dir, n_dirs * files_per_dir * 4096)]
    assert elapsed < 60, f"writing 200k rows took {elapsed:.1f}s"
    # wal_checkpoint(TRUNCATE) ran and the connection is closed: the WAL is empty or gone.
    wal = db_path.with_name(SCAN_DB_NAME + "-wal")
    assert not wal.exists() or wal.stat().st_size == 0


def test_second_scan_continues_ids_and_retention_removes_first(db_path: Path) -> None:
    with Writer(db_path) as w:
        ctx = w.start(preflight(), PLAN)
        w.put_dirs([dir_rec(ctx, ctx.dir_id_base, None, ROOT)])
        w.put_dirs([dir_rec(ctx, ctx.dir_id_base + 1, ctx.dir_id_base, paths.join(ROOT, "x"))])
        first = w.finish_scan(stats(2, 0))
    with Writer(db_path) as w:
        ctx2 = w.start(preflight(), PLAN)
        assert ctx2.dir_id_base == ctx.dir_id_base + 2
        assert ctx2.scan_uid != ctx.scan_uid
        w.put_dirs([dir_rec(ctx2, ctx2.dir_id_base, None, ROOT)])
        second = w.finish_scan(stats(1, 0))
    assert read(db_path, "SELECT id FROM scan") == [(second.id,)]
    assert first.id != second.id
    assert read(db_path, "SELECT COUNT(*) FROM dir") == [(1,)]


def test_put_errors_are_counted(db_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    with Writer(db_path) as w:
        ctx = w.start(preflight(), PLAN)
        w.put_dirs([dir_rec(ctx, ctx.dir_id_base, None, ROOT)])
        w.put_errors([ScanError(f"{ROOT}\\e{i}", 5, "denied") for i in range(150)])
        w.put_errors([])
        assert w.error_count == 150
        row = w.finish_scan(stats(1, 0, errors=3))
    assert row.errors == 150
    logged = [r for r in caplog.records if r.name == "storage_advisor.store.writer"]
    assert len([r for r in logged if "scan error" in r.getMessage()]) == 100


def test_fk_ordering_with_shuffled_producer_threads(db_path: Path) -> None:
    """Many producers interleave; each puts a dir before anything that references it."""
    n_threads, per_thread = 8, 300
    with Writer(db_path, queue_max=4, batch_rows=97, flush_interval_s=0.01) as w:
        ctx = w.start(preflight(), PLAN)
        ids = IdAllocator(ctx.dir_id_base)
        root_id = ids.allocate()
        w.put_dirs([dir_rec(ctx, root_id, None, ROOT)])
        counts = [0, 0]
        lock = threading.Lock()

        def produce(seed: int) -> None:
            rng = random.Random(seed)  # noqa: S311 - test shuffling only
            known = [root_id]
            pending_files: list[FileRecord] = []
            n_files = 0
            for i in range(per_thread):
                parent = rng.choice(known)
                did = ids.allocate()
                w.put_dirs([dir_rec(ctx, did, parent, paths.join(ROOT, f"t{seed}-{i}"))])
                known.append(did)
                k = rng.randint(0, 4)
                pending_files.extend(file_rec(rng.choice(known), f"f{i}-{j}") for j in range(k))
                n_files += k
                if rng.random() < 0.3:
                    rng.shuffle(pending_files)
                    w.put_files(pending_files)
                    pending_files = []
                if rng.random() < 0.05:
                    time.sleep(0.001)
            w.put_files(pending_files)
            with lock:
                counts[0] += per_thread
                counts[1] += n_files

        threads = [threading.Thread(target=produce, args=(s,)) for s in range(n_threads)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert w.error is None
        row = w.finish_scan(stats(counts[0] + 1, counts[1]))
    assert row.status is ScanStatus.COMPLETED
    assert read(db_path, "SELECT COUNT(*) FROM dir") == [(counts[0] + 1,)]
    assert read(db_path, "SELECT COUNT(*) FROM file") == [(counts[1],)]
    assert read(db_path, "SELECT COUNT(*) FROM dir WHERE parent_id >= id") == [(0,)]
    assert read(db_path, "SELECT agg_files FROM dir WHERE id = ?", root_id) == [(counts[1],)]


def test_timed_flush_commits_without_reaching_batch_rows(db_path: Path) -> None:
    with Writer(db_path, batch_rows=1_000_000, flush_interval_s=0.05) as w:
        ctx = w.start(preflight(), PLAN)
        w.put_dirs([dir_rec(ctx, ctx.dir_id_base, None, ROOT)])
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and w.rows_written == 0:
            time.sleep(0.01)
        assert w.rows_written == 1
        assert read(db_path, "SELECT COUNT(*) FROM dir") == [(1,)]
        w.finish_scan(stats(1, 0))


# --- failure and cancellation -------------------------------------------------------------------


def test_writer_failure_aborts_scan_and_releases_producers(db_path: Path) -> None:
    w = Writer(db_path, queue_max=1, batch_rows=1)
    try:
        ctx = w.start(preflight(), PLAN)
        # Orphan dir: parent 999999 does not exist -> FK IntegrityError in the writer thread.
        w.put_dirs([dir_rec(ctx, ctx.dir_id_base + 5, 999_999, paths.join(ROOT, "orphan"))])
        assert w.cancel_event.wait(10), "writer failure did not set cancel_event"

        def flood() -> None:
            while True:
                w.put_files([file_rec(ctx.dir_id_base, "x")])

        exc = run_with_timeout(flood)
        assert isinstance(exc, WriterError)
        assert isinstance(w.error, sqlite3.IntegrityError)
        with pytest.raises(WriterError) as info:
            w.finish_scan(stats(1, 1))
        assert info.value.code == "writer_failed"
        w.abort("again")  # idempotent, never raises
    finally:
        w.close()
        w.close()
    assert scan_status(db_path, ctx.scan_id) == ScanStatus.ABORTED.value


def test_blocked_producers_return_when_flush_fails(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = threading.Event()
    real_flush = Writer._flush

    def slow_failing_flush(self: Writer, conn: sqlite3.Connection) -> None:
        if not gate.wait(10):
            raise AssertionError("gate never opened")
        real_flush(self, conn)
        raise sqlite3.OperationalError("simulated I/O error")

    monkeypatch.setattr(Writer, "_flush", slow_failing_flush)
    w = Writer(db_path, queue_max=2, batch_rows=1)
    try:
        ctx = w.start(preflight(), PLAN)
        w.put_dirs([dir_rec(ctx, ctx.dir_id_base, None, ROOT)])
        results: list[BaseException | None] = []

        def producer() -> None:
            try:
                for _ in range(1000):
                    w.put_files([file_rec(ctx.dir_id_base, "x")])
            except WriterError as exc:
                results.append(exc)
                return
            results.append(None)

        threads = [threading.Thread(target=producer, daemon=True) for _ in range(4)]
        for t in threads:
            t.start()
        time.sleep(0.3)  # producers are now blocked on the full queue
        assert any(t.is_alive() for t in threads)
        gate.set()
        for t in threads:
            t.join(10)
            assert not t.is_alive()
        assert len(results) == 4
        assert all(isinstance(r, WriterError) for r in results)
        assert w.cancel_event.is_set()
    finally:
        w.close()
    assert scan_status(db_path, ctx.scan_id) == ScanStatus.ABORTED.value


def test_disk_full_is_reported(db_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SQLITE_FULL from a page-count cap (a real "database or disk is full" error)."""

    def capped_open(path: Path, readonly: bool = False) -> sqlite3.Connection:
        conn = open_scan_db(path, readonly)
        pages = int(conn.execute("PRAGMA page_count").fetchone()[0])
        conn.execute(f"PRAGMA max_page_count = {pages + 20}").fetchall()
        return conn

    monkeypatch.setattr(writer_mod, "open_scan_db", capped_open)
    w = Writer(db_path, batch_rows=500)
    try:
        ctx = w.start(preflight(), PLAN)
        w.put_dirs([dir_rec(ctx, ctx.dir_id_base, None, ROOT)])

        def fill() -> None:
            i = 0
            while True:  # until the writer reports the failure
                w.put_files([file_rec(ctx.dir_id_base, f"{'n' * 200}{i}-{j}") for j in range(500)])
                i += 1

        exc = run_with_timeout(fill, timeout=30)
        assert isinstance(exc, WriterError)
        assert exc.code == "disk_full"
        with pytest.raises(WriterError) as info:
            w.finish_scan(stats(1, 0))
        assert info.value.code == "disk_full"
    finally:
        w.close()
    assert scan_status(db_path, ctx.scan_id) == ScanStatus.ABORTED.value


def test_cancel_drops_rows_and_finish_raises(db_path: Path) -> None:
    w = Writer(db_path)
    try:
        ctx = w.start(preflight(), PLAN)
        w.put_dirs([dir_rec(ctx, ctx.dir_id_base, None, ROOT)])
        w.cancel_event.set()
        w.put_files([file_rec(ctx.dir_id_base, "dropped")])  # returns immediately
        with pytest.raises(WriterError) as info:
            w.finish_scan(stats(1, 1, cancelled=True))
        assert info.value.code == "cancelled"
        assert w.status is ScanStatus.ABORTED
    finally:
        w.close()
    assert scan_status(db_path, ctx.scan_id) == ScanStatus.ABORTED.value
    assert read(db_path, "SELECT COUNT(*) FROM file") == [(0,)]


def test_stats_cancelled_flag_aborts(db_path: Path) -> None:
    with Writer(db_path) as w:
        ctx = w.start(preflight(), PLAN)
        with pytest.raises(WriterError) as info:
            w.finish_scan(stats(0, 0, cancelled=True))
        assert info.value.code == "cancelled"
    assert scan_status(db_path, ctx.scan_id) == ScanStatus.ABORTED.value


def test_context_manager_aborts_on_exception(db_path: Path) -> None:
    scan_id = 0
    with pytest.raises(KeyError), Writer(db_path) as w:
        scan_id = w.start(preflight(), PLAN).scan_id
        raise KeyError("boom")
    assert scan_status(db_path, scan_id) == ScanStatus.ABORTED.value
    assert read(db_path, "SELECT finished_at IS NOT NULL FROM scan") == [(1,)]


def test_abort_then_finish_is_rejected(db_path: Path) -> None:
    with Writer(db_path) as w:
        w.start(preflight(), PLAN)
        w.abort("user")
        w.abort("user")
        assert w.status is ScanStatus.ABORTED
        with pytest.raises(RuntimeError, match="not running"):
            w.finish_scan(stats(0, 0))


def test_start_twice_and_finish_before_start(db_path: Path) -> None:
    w = Writer(db_path)
    try:
        with pytest.raises(RuntimeError):
            w.finish_scan(stats(0, 0))
        w.start(preflight(), PLAN)
        with pytest.raises(RuntimeError):
            w.start(preflight(), PLAN)
    finally:
        w.close()


def test_put_after_close_is_dropped_without_blocking(db_path: Path) -> None:
    w = Writer(db_path, queue_max=1)
    ctx = w.start(preflight(), PLAN)
    w.close()
    rec = dir_rec(ctx, ctx.dir_id_base, None, ROOT)
    assert run_with_timeout(lambda: [w.put_dirs([rec]) for _ in range(10)] and None) is None
    assert read(db_path, "SELECT COUNT(*) FROM dir") == [(0,)]
    assert scan_status(db_path, ctx.scan_id) == ScanStatus.ABORTED.value


def test_invalid_arguments(db_path: Path) -> None:
    with pytest.raises(ValueError):
        Writer(db_path, queue_max=0)
    with pytest.raises(ValueError):
        Writer(db_path, flush_interval_s=0)


@pytest.mark.skipif(sys.platform != "win32", reason="UNC paths are Windows-only")
def test_start_on_unc_location_keeps_error_type() -> None:
    w = Writer(Path(r"\\server\share\stadv\scan.db"))
    try:
        with pytest.raises(UnsafeLocationError):
            w.start(preflight(), PLAN)
    finally:
        w.close()


def test_schema_module_is_used(db_path: Path) -> None:
    # Guards the contract that the writer opens scan.db through store.schema.
    assert writer_mod.open_scan_db is schema_mod.open_scan_db


@pytest.fixture(autouse=True)
def _no_leaked_writer_threads() -> Iterator[None]:
    yield
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if not any(t.name == "stadv-writer" for t in threading.enumerate()):
            return
        time.sleep(0.02)
    raise AssertionError("a stadv-writer thread is still running after the test")


# --- abort while finish_scan is draining (review finding) ----------------------------------------


def _complete_first_scan(db_path: Path) -> int:
    with Writer(db_path) as w:
        ctx = w.start(preflight(), PLAN)
        w.put_dirs([dir_rec(ctx, ctx.dir_id_base, None, ROOT)])
        w.put_files([file_rec(ctx.dir_id_base, "keep.bin")])
        return w.finish_scan(stats(1, 1)).id


def test_abort_during_finish_drain_never_completes_the_scan(db_path: Path) -> None:
    first = _complete_first_scan(db_path)
    w = Writer(db_path, queue_max=8, batch_rows=1)
    gate = threading.Event()
    finish_exc: list[BaseException | None] = [None]
    try:
        ctx = w.start(preflight(), PLAN)
        base = ctx.dir_id_base
        w.put_dirs([dir_rec(ctx, base, None, ROOT)])
        # Hold the writer thread so the rows and the finish command pile up behind it.
        held = threading.Event()

        def hold(_conn: object) -> object:
            held.set()
            return gate.wait(10)

        w._enqueue_control(_Command(hold, flush_first=False))
        assert held.wait(5)
        for i in range(5):
            w.put_files([file_rec(base, f"f{i}")])
        before = w._queue.qsize()

        def finish() -> None:
            try:
                w.finish_scan(stats(1, 5))
            except BaseException as exc:
                finish_exc[0] = exc

        t = threading.Thread(target=finish)
        t.start()
        deadline = time.monotonic() + 5
        while w._queue.qsize() <= before and time.monotonic() < deadline:
            time.sleep(0.005)
        assert w._queue.qsize() > before, "finish_scan did not queue its command"

        # Ctrl+C arrives while finish_scan waits for the drain: abort() from the controller.
        aborter = threading.Thread(target=w.abort, args=("interrupted",))
        aborter.start()
        deadline = time.monotonic() + 5
        while not w._discard and time.monotonic() < deadline:
            time.sleep(0.005)
        gate.set()
        aborter.join(10)
        t.join(10)
        assert not t.is_alive() and not aborter.is_alive()
    finally:
        gate.set()
        w.close()

    exc = finish_exc[0]
    assert isinstance(exc, WriterError) and exc.code == "cancelled"
    assert scan_status(db_path, ctx.scan_id) == ScanStatus.ABORTED.value
    # Retention did not run: the previous complete scan is still there.
    assert scan_status(db_path, first) == ScanStatus.COMPLETED.value
    assert read(db_path, "SELECT COUNT(*) FROM dir WHERE scan_id = ?", first) == [(1,)]


def test_cancel_inside_finish_rolls_back(db_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    first = _complete_first_scan(db_path)
    w = Writer(db_path)
    real_aggregate = store_queries.aggregate

    def aggregate_then_cancel(conn: sqlite3.Connection, scan_id: int) -> None:
        real_aggregate(conn, scan_id)
        w.cancel_event.set()  # cancellation lands while the transaction is open

    monkeypatch.setattr(store_queries, "aggregate", aggregate_then_cancel)
    try:
        ctx = w.start(preflight(), PLAN)
        w.put_dirs([dir_rec(ctx, ctx.dir_id_base, None, ROOT)])
        with pytest.raises(WriterError) as info:
            w.finish_scan(stats(1, 0))
        assert info.value.code == "cancelled"
    finally:
        w.close()
    assert scan_status(db_path, ctx.scan_id) == ScanStatus.ABORTED.value
    assert read(db_path, "SELECT agg_files FROM dir WHERE scan_id = ?", ctx.scan_id) == [(None,)]
    assert scan_status(db_path, first) == ScanStatus.COMPLETED.value


def test_finish_requires_the_running_row(db_path: Path) -> None:
    w = Writer(db_path)
    try:
        ctx = w.start(preflight(), PLAN)
        w.put_dirs([dir_rec(ctx, ctx.dir_id_base, None, ROOT)])
        # Someone else marked the row aborted (e.g. a concurrent cleanup).
        conn = sqlite3.connect(db_path)
        conn.execute("UPDATE scan SET status = 'aborted' WHERE id = ?", (ctx.scan_id,))
        conn.commit()
        conn.close()
        with pytest.raises(WriterError) as info:
            w.finish_scan(stats(1, 0))
        assert info.value.code == "writer_failed"
    finally:
        w.close()
    assert scan_status(db_path, ctx.scan_id) == ScanStatus.ABORTED.value


def test_finish_survives_a_failing_reread(db_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_a: object) -> object:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(store_queries, "get_scan", broken)
    with Writer(db_path) as w:
        ctx = w.start(preflight(), PLAN)
        w.put_dirs([dir_rec(ctx, ctx.dir_id_base, None, ROOT)])
        row = w.finish_scan(stats(1, 0, errors=3))
    assert row.status is ScanStatus.COMPLETED
    assert row.id == ctx.scan_id and row.scan_uid == ctx.scan_uid
    assert row.entries == 1 and row.errors == 3
    assert row.media is Media.SSD and row.cluster_size == 4096
    assert scan_status(db_path, ctx.scan_id) == ScanStatus.COMPLETED.value
