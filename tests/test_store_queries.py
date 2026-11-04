"""aggregate / retention / purge_stale and the read queries (DESIGN §4.4, §5.2)."""

from __future__ import annotations

import sqlite3
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from storage_advisor.core import paths
from storage_advisor.core.models import DirFlags, DirRecord, FileFlags, FileRecord, ScanStatus
from storage_advisor.store import queries
from storage_advisor.store.schema import SCAN_DB_NAME, open_scan_db

ROOT = "C:\\data" if sys.platform == "win32" else "/data"

_DIR_SQL = (
    f"INSERT INTO dir ({', '.join(DirRecord._fields)}) "  # noqa: S608 - fixed columns
    f"VALUES ({', '.join('?' * len(DirRecord._fields))})"
)
_FILE_SQL = (
    f"INSERT INTO file ({', '.join(FileRecord._fields)}) "  # noqa: S608 - fixed columns
    f"VALUES ({', '.join('?' * len(FileRecord._fields))})"
)


@pytest.fixture
def db(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    conn = open_scan_db(tmp_path / SCAN_DB_NAME)
    try:
        yield conn
    finally:
        conn.close()


def p(*parts: str, root: str = ROOT) -> str:
    out = root
    for part in parts:
        out = paths.join(out, part)
    return out


def key(path: str) -> str:
    return paths.key_from_canonical(path)


def add_scan(
    conn: sqlite3.Connection,
    root: str = ROOT,
    *,
    status: ScanStatus = ScanStatus.COMPLETED,
    started_at: int | None = None,
    finished_at: int | None = None,
    uid: str | None = None,
) -> int:
    now = int(time.time())
    started = now if started_at is None else started_at
    count = conn.execute("SELECT COUNT(*) FROM scan").fetchone()[0]
    cur = conn.execute(
        "INSERT INTO scan (scan_uid, root, root_key, started_at, finished_at, status, strategy, "
        "media) VALUES (?, ?, ?, ?, ?, ?, 'scandir-sequential', 'ssd')",
        (
            uid or f"{count + 1:032x}",
            root,
            key(root),
            started,
            finished_at if finished_at is not None else started + count,
            status.value,
        ),
    )
    assert cur.lastrowid is not None
    return cur.lastrowid


def next_dir_id(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM dir").fetchone()[0])


def d(
    did: int,
    scan_id: int,
    parent: int | None,
    path: str,
    *,
    flags: int = 0,
    mtime_ns: int | None = None,
    agg: tuple[int, int, int, int, int | None] | None = None,
) -> DirRecord:
    a: tuple[int | None, ...] = agg if agg is not None else (None, None, None, None, None)
    return DirRecord(did, scan_id, parent, path, key(path), 0x10, mtime_ns, flags, None, *a)


def f(
    dir_id: int,
    name: str,
    size: int,
    alloc: int,
    *,
    mtime_ns: int | None = 1,
    flags: int = 0,
) -> FileRecord:
    return FileRecord(dir_id, name, None, size, alloc, mtime_ns, None, 0x20, flags)


def insert(conn: sqlite3.Connection, dirs: list[DirRecord], files: list[FileRecord]) -> None:
    conn.executemany(_DIR_SQL, dirs)
    conn.executemany(_FILE_SQL, files)


def agg_row(conn: sqlite3.Connection, did: int) -> tuple[int, int, int, int, int | None, int]:
    r = conn.execute(
        "SELECT agg_files, agg_logical, agg_alloc, agg_shared_alloc, agg_newest_mtime_ns, flags "
        "FROM dir WHERE id = ?",
        (did,),
    ).fetchone()
    return (r[0], r[1], r[2], r[3], r[4], r[5])


def build_tree(conn: sqlite3.Connection, scan_id: int, root: str = ROOT) -> dict[str, int]:
    """root
    ├── a/            (files 100/4096 mtime 5, 10/0 mtime 50)
    │   └── a1/       (file 1000/4096 HARDLINKED mtime 7)
    ├── b/  COLLAPSED (supplied agg 7 files, 700, 8192, 0, mtime 70; its file rows ignored)
    ├── c/            (cloud file 5000/0, mtime None)
    │   └── c1/ CLOUD (no files)
    └── e/            (empty, mtime 3)
    plus a root file 1/0 mtime 2.
    """
    base = next_dir_id(conn)
    ids = {n: base + i for i, n in enumerate(["root", "a", "a1", "b", "c", "c1", "e"])}
    dirs = [
        d(ids["root"], scan_id, None, root, flags=DirFlags.SCAN_ROOT),
        d(ids["a"], scan_id, ids["root"], p("a", root=root)),
        d(ids["a1"], scan_id, ids["a"], p("a", "a1", root=root)),
        d(
            ids["b"],
            scan_id,
            ids["root"],
            p("b", root=root),
            flags=DirFlags.COLLAPSED,
            agg=(7, 700, 8192, 0, 70),
        ),
        d(ids["c"], scan_id, ids["root"], p("c", root=root)),
        d(ids["c1"], scan_id, ids["c"], p("c", "c1", root=root), flags=DirFlags.CLOUD),
        d(ids["e"], scan_id, ids["root"], p("e", root=root), mtime_ns=3),
    ]
    files = [
        f(ids["root"], "r.txt", 1, 0, mtime_ns=2),
        f(ids["a"], "x.bin", 100, 4096, mtime_ns=5),
        f(ids["a"], "y.bin", 10, 0, mtime_ns=50),
        f(ids["a1"], "h.dat", 1000, 4096, mtime_ns=7, flags=FileFlags.HARDLINKED),
        f(ids["b"], "ignored.bin", 999_999, 999_999, mtime_ns=999),
        f(ids["c"], "cloud.docx", 5000, 0, mtime_ns=None, flags=FileFlags.CLOUD),
    ]
    insert(conn, dirs, files)
    return ids


# --- aggregate ----------------------------------------------------------------------------------


def test_aggregate_hand_built_tree(db: sqlite3.Connection) -> None:
    sid = add_scan(db)
    ids = build_tree(db, sid)
    queries.aggregate(db, sid)

    cd = int(DirFlags.CLOUD_DESCENDANT)
    assert agg_row(db, ids["a1"]) == (1, 1000, 4096, 4096, 7, 0)
    assert agg_row(db, ids["a"]) == (3, 1110, 8192, 4096, 50, 0)
    assert agg_row(db, ids["b"]) == (7, 700, 8192, 0, 70, int(DirFlags.COLLAPSED))
    assert agg_row(db, ids["c1"]) == (0, 0, 0, 0, None, int(DirFlags.CLOUD))
    assert agg_row(db, ids["c"]) == (1, 5000, 0, 0, None, cd)
    assert agg_row(db, ids["e"]) == (0, 0, 0, 0, 3, 0)
    root = agg_row(db, ids["root"])
    assert root == (1 + 3 + 7 + 1, 1 + 1110 + 700 + 5000, 8192 + 8192, 4096, 70, root[5])
    assert root[5] == int(DirFlags.SCAN_ROOT) | cd


def test_aggregate_is_idempotent_and_recomputes_cloud_bit(db: sqlite3.Connection) -> None:
    sid = add_scan(db)
    ids = build_tree(db, sid)
    queries.aggregate(db, sid)
    first = [agg_row(db, i) for i in ids.values()]
    # A stale CLOUD_DESCENDANT bit is cleared on the next run.
    db.execute(
        "UPDATE dir SET flags = flags | ? WHERE id = ?",
        (int(DirFlags.CLOUD_DESCENDANT), ids["e"]),
    )
    queries.aggregate(db, sid)
    assert [agg_row(db, i) for i in ids.values()] == first


def test_aggregate_only_touches_its_scan(db: sqlite3.Connection) -> None:
    s1 = add_scan(db, p("one"))
    ids1 = build_tree(db, s1, p("one"))
    s2 = add_scan(db, p("two"))
    ids2 = build_tree(db, s2, p("two"))
    queries.aggregate(db, s2)
    assert agg_row(db, ids1["root"])[0] is None
    assert agg_row(db, ids2["root"])[0] == 12


def test_aggregate_empty_scan(db: sqlite3.Connection) -> None:
    sid = add_scan(db)
    queries.aggregate(db, sid)  # no rows: no error


def test_aggregate_large_tree_is_fast(db: sqlite3.Connection) -> None:
    sid = add_scan(db)
    n_dirs, files_per_dir = 30_000, 5
    dirs = [d(1, sid, None, ROOT, flags=DirFlags.SCAN_ROOT)]
    # A 4-ary tree: dir i (i >= 2) hangs below dir (i - 2) // 4 + 1.
    for i in range(2, n_dirs + 1):
        parent = (i - 2) // 4 + 1
        dirs.append(d(i, sid, parent, p(f"d{i}")))
    files = [
        f(i, f"f{j}", 10, 4096, mtime_ns=i)
        for i in range(1, n_dirs + 1)
        for j in range(files_per_dir)
    ]
    db.execute("BEGIN")
    insert(db, dirs, files)
    db.execute("COMMIT")
    t0 = time.perf_counter()
    queries.aggregate(db, sid)
    elapsed = time.perf_counter() - t0
    root = agg_row(db, 1)
    assert root[:5] == (n_dirs * files_per_dir, n_dirs * 50, n_dirs * 5 * 4096, 0, n_dirs)
    assert elapsed < 30, f"aggregate took {elapsed:.1f}s"


# --- retention / purge --------------------------------------------------------------------------


def _count(conn: sqlite3.Connection, table: str, scan_id: int) -> int:
    if table == "file":
        sql = "SELECT COUNT(*) FROM file WHERE dir_id IN (SELECT id FROM dir WHERE scan_id = ?)"
    else:
        sql = f"SELECT COUNT(*) FROM {table} WHERE scan_id = ?"  # noqa: S608 - test tables
    return int(conn.execute(sql, (scan_id,)).fetchone()[0])


def _add_children(conn: sqlite3.Connection, scan_id: int) -> None:
    """A finding and an llm_job on the scan root, so retention must delete them first."""
    root_id = conn.execute(
        "SELECT id FROM dir WHERE scan_id = ? AND parent_id IS NULL", (scan_id,)
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO finding (scan_id, target_kind, target_id, source, risk, action, selectable, "
        "reclaim_alloc) VALUES (?, 'dir', ?, 'unmatched', 'review', 'explain_only', 0, 0)",
        (scan_id, root_id),
    )
    conn.execute(
        "INSERT INTO llm_job (scan_id, dir_id, cache_key, status, updated_at) "
        "VALUES (?, ?, 'k', 'pending', 1)",
        (scan_id, root_id),
    )


def test_retention_deletes_overlapping_scans_in_chunks(db: sqlite3.Connection) -> None:
    same = add_scan(db, p("users"))
    build_tree(db, same, p("users"))
    _add_children(db, same)
    ancestor = add_scan(db, ROOT)
    build_tree(db, ancestor, ROOT)
    descendant = add_scan(db, p("users", "bob"), status=ScanStatus.ABORTED)
    build_tree(db, descendant, p("users", "bob"))
    unrelated = add_scan(db, p("usersx"))
    build_tree(db, unrelated, p("usersx"))
    keep = add_scan(db, p("users"))
    build_tree(db, keep, p("users"))

    removed = queries.retention(db, key(p("users")), keep, chunk_rows=2)

    assert removed == 3
    remaining = {r[0] for r in db.execute("SELECT id FROM scan")}
    assert remaining == {unrelated, keep}
    for sid in (same, ancestor, descendant):
        for table in ("dir", "file", "finding", "llm_job"):
            assert _count(db, table, sid) == 0
    assert _count(db, "dir", keep) == 7
    assert _count(db, "file", keep) == 6
    assert _count(db, "dir", unrelated) == 7
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    assert not db.in_transaction


def test_retention_nothing_to_delete(db: sqlite3.Connection) -> None:
    keep = add_scan(db)
    build_tree(db, keep)
    assert queries.retention(db, key(ROOT), keep) == 0
    assert _count(db, "dir", keep) == 7


def test_purge_stale(db: sqlite3.Connection) -> None:
    now = 1_000_000
    old = now - 86_400 - 1
    old_running = add_scan(db, p("a"), status=ScanStatus.RUNNING, started_at=old)
    build_tree(db, old_running, p("a"))
    old_aborted = add_scan(db, p("b"), status=ScanStatus.ABORTED, started_at=old)
    fresh_running = add_scan(db, p("c"), status=ScanStatus.RUNNING, started_at=now - 10)
    old_completed = add_scan(db, p("d"), status=ScanStatus.COMPLETED, started_at=old)

    assert queries.purge_stale(db, now=now) == 2

    remaining = {r[0] for r in db.execute("SELECT id FROM scan")}
    assert remaining == {fresh_running, old_completed}
    assert old_running not in remaining and old_aborted not in remaining
    assert _count(db, "dir", old_running) == 0


# --- reads --------------------------------------------------------------------------------------


def test_scan_selection_queries(db: sqlite3.Connection) -> None:
    older = add_scan(db, ROOT, finished_at=100, uid="abcdef" + "0" * 26)
    newer = add_scan(db, ROOT, finished_at=200, uid="abcdee" + "1" * 26)
    other = add_scan(db, p("x"), finished_at=300, uid="123456" + "2" * 26)
    add_scan(db, ROOT, status=ScanStatus.RUNNING, finished_at=400, uid="ffffff" + "3" * 26)

    cur = queries.current_scan(db, key(ROOT))
    assert cur is not None and cur.id == newer
    latest = queries.latest_scan(db)
    assert latest is not None and latest.id == other
    assert queries.current_scan(db, key(p("nothing"))) is None
    assert [s.id for s in queries.completed_scans(db)] == [other, newer, older]

    by_uid = queries.scan_by_uid_prefix(db, "ABCDEF")
    assert by_uid is not None and by_uid.id == older
    assert queries.scan_by_uid_prefix(db, "abcde0") is None
    running = queries.scan_by_uid_prefix(db, "ffffff")
    assert running is not None and running.status is ScanStatus.RUNNING
    with pytest.raises(ValueError, match="6 hex"):
        queries.scan_by_uid_prefix(db, "abc")
    with pytest.raises(ValueError, match="6 hex"):
        queries.scan_by_uid_prefix(db, "zzzzzzz")


def test_scan_by_uid_prefix_ambiguous(db: sqlite3.Connection) -> None:
    add_scan(db, uid="aaaaaa" + "0" * 26)
    add_scan(db, uid="aaaaaa" + "1" * 26)
    assert queries.scan_by_uid_prefix(db, "aaaaaa") is None
    assert queries.scan_by_uid_prefix(db, "aaaaaa1") is not None


def test_dir_and_file_reads(db: sqlite3.Connection) -> None:
    sid = add_scan(db)
    ids = build_tree(db, sid)
    queries.aggregate(db, sid)

    root = queries.root_dir(db, sid)
    assert root.id == ids["root"] and root.parent_id is None and root.files == 12
    a = queries.find_dir(db, sid, key(p("a")))
    assert a is not None and a.id == ids["a"] and a.alloc == 8192 and a.shared_alloc == 4096
    assert queries.find_dir(db, sid, key(p("zzz"))) is None

    kids = queries.child_dirs(db, ids["root"])
    # agg_alloc DESC, then path: a and b tie at 8192, c and e tie at 0.
    assert [k.id for k in kids] == [ids["a"], ids["b"], ids["c"], ids["e"]]
    assert [k.id for k in queries.child_dirs(db, ids["root"], limit=1)] == [ids["a"]]

    top = queries.top_files(db, ids["root"], limit=3)
    # alloc_est DESC, then size DESC.
    assert [t.path for t in top] == [p("b", "ignored.bin"), p("a", "a1", "h.dat"), p("a", "x.bin")]
    sub = queries.top_files(db, ids["a"])
    assert {t.path for t in sub} == {p("a", "x.bin"), p("a", "y.bin"), p("a", "a1", "h.dat")}

    totals = queries.scan_totals(db, sid)
    assert totals.dirs == 7
    assert totals.files == 12
    assert totals.alloc == 16384
    assert totals.cloud_logical == 5000
    assert (totals.denied_dirs, totals.reparse_skipped, totals.excluded_dirs) == (0, 0, 0)


def test_scan_totals_counts_flags(db: sqlite3.Connection) -> None:
    sid = add_scan(db)
    dirs = [
        d(1, sid, None, ROOT, flags=DirFlags.SCAN_ROOT),
        d(2, sid, 1, p("denied"), flags=DirFlags.DENIED),
        d(3, sid, 1, p("partial"), flags=DirFlags.PARTIAL),
        d(4, sid, 1, p("link"), flags=DirFlags.REPARSE),
        d(5, sid, 1, p("$recycle.bin"), flags=DirFlags.EXCLUDED),
    ]
    insert(db, dirs, [f(1, "l.lnk", 0, 0, flags=FileFlags.REPARSE)])
    queries.aggregate(db, sid)
    t = queries.scan_totals(db, sid)
    assert (t.denied_dirs, t.reparse_skipped, t.excluded_dirs) == (2, 2, 1)


def test_root_dir_missing_raises(db: sqlite3.Connection) -> None:
    sid = add_scan(db)
    with pytest.raises(LookupError):
        queries.root_dir(db, sid)


class _FailOnDirDelete:
    """Connection proxy that fails the N-th ``DELETE FROM dir`` (simulates a crash/kill)."""

    def __init__(self, conn: sqlite3.Connection, fail_at: int) -> None:
        self._conn = conn
        self._fail_at = fail_at
        self._seen = 0

    @property
    def in_transaction(self) -> bool:
        return self._conn.in_transaction

    def execute(self, sql: str, params: object = ()) -> sqlite3.Cursor:
        if sql.startswith("DELETE FROM dir"):
            self._seen += 1
            if self._seen == self._fail_at:
                raise sqlite3.OperationalError("simulated interruption")
        return self._conn.execute(sql, params)  # type: ignore[arg-type]


def test_interrupted_delete_is_invisible_to_readers(db: sqlite3.Connection) -> None:
    victim = add_scan(db, ROOT, finished_at=200)
    build_tree(db, victim, ROOT)
    proxy = _FailOnDirDelete(db, fail_at=2)
    with pytest.raises(sqlite3.OperationalError):
        queries.delete_scan(proxy, victim, chunk_rows=1)  # type: ignore[arg-type]
    assert not db.in_transaction
    # Some rows are gone, the scan row is still there, but no reader selects it any more.
    assert 0 < _count(db, "dir", victim) < 7
    assert queries.get_scan(db, victim) is not None
    assert queries.get_scan(db, victim).status is ScanStatus.ABORTED  # type: ignore[union-attr]
    assert queries.current_scan(db, key(ROOT)) is None
    assert queries.latest_scan(db) is None
    assert queries.completed_scans(db) == []
    # The next startup cleanup finishes the job, whatever the scan's age.
    assert queries.purge_stale(db) == 1
    assert _count(db, "dir", victim) == 0
    assert db.execute("SELECT COUNT(*) FROM scan").fetchone()[0] == 0


def test_purge_stale_removes_fresh_aborted_scans(db: sqlite3.Connection) -> None:
    now = int(time.time())
    aborted = add_scan(db, p("a"), status=ScanStatus.ABORTED, started_at=now - 5)
    build_tree(db, aborted, p("a"))
    running = add_scan(db, p("b"), status=ScanStatus.RUNNING, started_at=now - 5)
    assert queries.purge_stale(db, now=now) == 1
    remaining = {r[0] for r in db.execute("SELECT id FROM scan")}
    assert remaining == {running}
