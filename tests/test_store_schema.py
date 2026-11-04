"""scan.db open/recreate behaviour and schema v1 constraints (DESIGN §5.1, §5.3)."""

from __future__ import annotations

import sqlite3
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from storage_advisor.core.appdirs import AppDirs, ensure_dirs
from storage_advisor.core.errors import ScanDbUnavailableError, UnsafeLocationError
from storage_advisor.store.schema import SCAN_DB_NAME, SCHEMA_VERSION, open_scan_db


@pytest.fixture
def db(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    conn = open_scan_db(tmp_path / SCAN_DB_NAME)
    try:
        yield conn
    finally:
        conn.close()


def _pragma(conn: sqlite3.Connection, name: str) -> Any:
    return conn.execute(f"PRAGMA {name}").fetchone()[0]


def _scan(conn: sqlite3.Connection, uid: str = "a" * 32) -> int:
    cur = conn.execute(
        "INSERT INTO scan (scan_uid, root, root_key, started_at, status, strategy, media) "
        "VALUES (?, 'C:\\x', 'c:\\x', 1, 'completed', 'scandir-sequential', 'ssd')",
        (uid,),
    )
    assert cur.lastrowid is not None
    return cur.lastrowid


def _dir(conn: sqlite3.Connection, scan_id: int, dir_id: int = 1) -> int:
    conn.execute(
        "INSERT INTO dir (id, scan_id, parent_id, path, path_key, attrs, flags) "
        "VALUES (?, ?, NULL, 'C:\\x', 'c:\\x', 16, 0)",
        (dir_id, scan_id),
    )
    return dir_id


_GOOD_FINDING: dict[str, Any] = {
    "target_kind": "dir",
    "target_id": 1,
    "source": "rule",
    "risk": "safe",
    "action": "trash",
    "selectable": 1,
    "default_selected": 1,
    "sync_root": 0,
    "bulk_ok": 1,
    "reclaim_alloc": 10,
}


def _finding(conn: sqlite3.Connection, scan_id: int, **over: Any) -> int:
    values = {**_GOOD_FINDING, **over, "scan_id": scan_id}
    cols = ", ".join(values)
    marks = ", ".join("?" * len(values))
    sql = f"INSERT INTO finding ({cols}) VALUES ({marks})"  # noqa: S608 - fixed columns
    cur = conn.execute(sql, tuple(values.values()))
    assert cur.lastrowid is not None
    return cur.lastrowid


def test_new_database_has_schema_and_pragmas(db: sqlite3.Connection) -> None:
    assert _pragma(db, "user_version") == SCHEMA_VERSION
    assert _pragma(db, "journal_mode") == "wal"
    assert _pragma(db, "synchronous") == 1  # NORMAL
    assert _pragma(db, "busy_timeout") == 5000
    assert _pragma(db, "temp_store") == 2  # MEMORY
    assert _pragma(db, "foreign_keys") == 1
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"scan", "dir", "file", "finding", "llm_job"} <= tables
    assert db.isolation_level is None
    assert isinstance(db.execute("SELECT 1 AS one").fetchone(), sqlite3.Row)


def test_reopen_keeps_data(tmp_path: Path) -> None:
    path = tmp_path / SCAN_DB_NAME
    conn = open_scan_db(path)
    _scan(conn)
    conn.close()
    conn = open_scan_db(path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM scan").fetchone()[0] == 1
    finally:
        conn.close()


def _own(directory: Path) -> None:
    """Give directory the self-owned marker that recreation requires (DESIGN §9.2)."""
    ensure_dirs(AppDirs(data=directory, cache=directory, log=directory))


def test_version_mismatch_recreates(tmp_path: Path) -> None:
    _own(tmp_path)
    path = tmp_path / SCAN_DB_NAME
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE legacy (x)")
    old.execute("PRAGMA user_version = 99")
    old.commit()
    old.close()
    conn = open_scan_db(path)
    try:
        assert _pragma(conn, "user_version") == SCHEMA_VERSION
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
        assert "legacy" not in names
        assert "scan" in names
    finally:
        conn.close()


def test_garbage_file_is_recreated(tmp_path: Path) -> None:
    _own(tmp_path)
    path = tmp_path / SCAN_DB_NAME
    path.write_bytes(b"this is not a sqlite database" * 100)
    (tmp_path / "unrelated.txt").write_text("keep me", encoding="utf-8")
    conn = open_scan_db(path)
    try:
        assert _pragma(conn, "user_version") == SCHEMA_VERSION
    finally:
        conn.close()
    assert (tmp_path / "unrelated.txt").read_text(encoding="utf-8") == "keep me"


def test_stale_database_in_unmarked_dir_is_not_deleted(tmp_path: Path) -> None:
    path = tmp_path / SCAN_DB_NAME
    garbage = b"someone else's scan.db" * 100
    path.write_bytes(garbage)
    with pytest.raises(UnsafeLocationError) as info:
        open_scan_db(path)
    assert info.value.code == "not_owned"
    assert path.read_bytes() == garbage


def test_readonly_missing_raises(tmp_path: Path) -> None:
    with pytest.raises(ScanDbUnavailableError) as info:
        open_scan_db(tmp_path / SCAN_DB_NAME, readonly=True)
    assert info.value.code == "missing"
    assert not (tmp_path / SCAN_DB_NAME).exists()


def test_readonly_version_mismatch_raises_and_keeps_file(tmp_path: Path) -> None:
    path = tmp_path / SCAN_DB_NAME
    old = sqlite3.connect(path)
    old.execute("PRAGMA user_version = 7")
    old.close()
    with pytest.raises(ScanDbUnavailableError) as info:
        open_scan_db(path, readonly=True)
    assert info.value.code == "version"
    assert path.exists()


def test_readonly_connection_cannot_write(tmp_path: Path) -> None:
    path = tmp_path / SCAN_DB_NAME
    open_scan_db(path).close()
    conn = open_scan_db(path, readonly=True)
    try:
        assert conn.execute("SELECT COUNT(*) FROM scan").fetchone()[0] == 0
        with pytest.raises(sqlite3.OperationalError):
            _scan(conn)
    finally:
        conn.close()


@pytest.mark.skipif(sys.platform != "win32", reason="UNC paths are Windows-only")
def test_unc_location_refused() -> None:
    # Refused by a pure string check before anything touches the path.
    with pytest.raises(UnsafeLocationError) as info:
        open_scan_db(Path(r"\\server\share\stadv\scan.db"))
    assert info.value.code == "unc"


# --- constraints --------------------------------------------------------------------------------


def test_scan_status_and_media_checks(db: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO scan (scan_uid, root, root_key, started_at, status, strategy, media) "
            "VALUES ('u1', 'r', 'r', 1, 'done', 's', 'ssd')"
        )
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO scan (scan_uid, root, root_key, started_at, status, strategy, media) "
            "VALUES ('u2', 'r', 'r', 1, 'running', 's', 'floppy')"
        )


def test_foreign_keys_enforced(db: sqlite3.Connection) -> None:
    sid = _scan(db)
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO file (dir_id, name, size, alloc_est, attrs) VALUES (999, 'x', 1, 1, 0)"
        )
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO dir (id, scan_id, parent_id, path, path_key, attrs) "
            "VALUES (5, ?, 4, 'p', 'p', 0)",
            (sid,),
        )


def test_dir_path_key_unique_per_scan(db: sqlite3.Connection) -> None:
    sid = _scan(db)
    _dir(db, sid, 1)
    with pytest.raises(sqlite3.IntegrityError):
        _dir(db, sid, 2)


def test_valid_finding_is_accepted(db: sqlite3.Connection) -> None:
    sid = _scan(db)
    _finding(db, sid)
    _finding(
        db,
        sid,
        target_id=2,
        source="structural",
        risk="never",
        action="explain_only",
        selectable=0,
        default_selected=0,
        bulk_ok=0,
    )
    _finding(
        db,
        sid,
        target_id=3,
        source="unmatched",
        risk="review",
        selectable=0,
        default_selected=0,
        bulk_ok=0,
    )


@pytest.mark.parametrize(
    "over",
    [
        pytest.param({"selectable": 1, "action": "explain_only", "default_selected": 0}, id="sel"),
        pytest.param({"risk": "likely_safe"}, id="default-not-safe"),
        pytest.param({"selectable": 0, "action": "trash"}, id="default-not-selectable"),
        pytest.param({"source": "duplicate", "risk": "review", "bulk_ok": 0}, id="default-dup"),
        pytest.param({"sync_root": 1}, id="default-sync-root"),
        pytest.param(
            {"source": "structural", "risk": "never", "default_selected": 0, "bulk_ok": 0},
            id="structural-selectable",
        ),
        pytest.param(
            {
                "source": "protected",
                "risk": "safe",
                "selectable": 0,
                "action": "explain_only",
                "default_selected": 0,
                "bulk_ok": 0,
            },
            id="protected-not-never",
        ),
        pytest.param(
            {"source": "unmatched", "risk": "safe", "default_selected": 0, "bulk_ok": 0},
            id="unmatched-not-review",
        ),
        pytest.param({"sync_root": 1, "risk": "safe", "default_selected": 0}, id="sync-root-safe"),
        pytest.param(
            {"source": "duplicate", "risk": "review", "default_selected": 0, "bulk_ok": 1},
            id="bulk-not-rule",
        ),
        pytest.param({"risk": "maybe"}, id="bad-risk"),
        pytest.param({"target_kind": "volume"}, id="bad-kind"),
    ],
)
def test_forbidden_finding_combinations(db: sqlite3.Connection, over: dict[str, Any]) -> None:
    sid = _scan(db)
    with pytest.raises(sqlite3.IntegrityError):
        _finding(db, sid, **over)


def test_finding_unique_target(db: sqlite3.Connection) -> None:
    sid = _scan(db)
    _finding(db, sid)
    with pytest.raises(sqlite3.IntegrityError):
        _finding(db, sid)


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("risk", "'review'"),
        ("selectable", "0"),
        ("default_selected", "0"),
        ("source", "'unmatched'"),
        ("bulk_ok", "0"),
    ],
)
def test_finding_verdict_is_immutable(db: sqlite3.Connection, column: str, value: str) -> None:
    sid = _scan(db)
    fid = _finding(db, sid)
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        db.execute(f"UPDATE finding SET {column} = {value} WHERE id = ?", (fid,))  # noqa: S608


def test_finding_non_verdict_columns_are_mutable(db: sqlite3.Connection) -> None:
    sid = _scan(db)
    fid = _finding(db, sid)
    # Schema v4: block_reason is part of the immutable verdict; sizes and the v0.2
    # duplicate group may still be filled in later.
    db.execute("UPDATE finding SET dup_group_id = 7, reclaim_alloc = 1 WHERE id = ?", (fid,))
    row = db.execute("SELECT dup_group_id, reclaim_alloc FROM finding WHERE id = ?", (fid,))
    assert tuple(row.fetchone()) == (7, 1)
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        db.execute("UPDATE finding SET block_reason = 'app_running' WHERE id = ?", (fid,))


def test_llm_job_status_check(db: sqlite3.Connection) -> None:
    sid = _scan(db)
    did = _dir(db, sid)
    db.execute(
        "INSERT INTO llm_job (scan_id, dir_id, cache_key, status, updated_at) "
        "VALUES (?, ?, 'k', 'pending', 1)",
        (sid, did),
    )
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO llm_job (scan_id, dir_id, cache_key, status, updated_at) "
            "VALUES (?, ?, 'k2', 'lost', 1)",
            (sid, did),
        )
