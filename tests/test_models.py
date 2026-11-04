"""Tests for shared models, size helpers and the scan.db v1 DDL."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from storage_advisor.core.models import (
    DirFlags,
    DirRecord,
    FileFlags,
    FileRecord,
    FsType,
    ScanStats,
    ext_of,
)
from storage_advisor.core.sizes import NTFS_RESIDENT_MAX, estimate_alloc, format_size
from storage_advisor.store.schema import SCHEMA_VERSION, apply_schema


@pytest.mark.parametrize(
    ("name", "ext"),
    [
        ("a.TXT", "txt"),
        ("a.tar.gz", "gz"),
        (".gitignore", None),
        ("..x", None),
        ("name.", None),
        ("noext", None),
        ("사진.JPG", "jpg"),
    ],
)
def test_ext_of(name: str, ext: str | None) -> None:
    assert ext_of(name) == ext


def test_shared_flag_bits_are_aligned() -> None:
    for name in ("REPARSE", "CLOUD", "DENIED", "SYSTEM", "HIDDEN", "LOCKED", "CLOUD_TAGGED"):
        assert int(DirFlags[name]) == int(FileFlags[name])


def test_flag_values_are_stable() -> None:
    # Persisted in scan.db: these must never change.
    assert DirFlags.REPARSE == 1
    assert DirFlags.CLOUD_DESCENDANT == 4
    assert DirFlags.EXCLUDED == 1 << 16
    assert FileFlags.REPARSE_NONLINK == 1 << 16
    assert FileFlags.ALLOC_EXACT == 1 << 20


@pytest.mark.parametrize(
    ("raw", "fs"),
    [("NTFS", FsType.NTFS), ("refs", FsType.REFS), ("exFAT", FsType.EXFAT),
     ("FAT32", FsType.FAT32), ("CSVFS", FsType.OTHER), ("", FsType.UNKNOWN),
     (None, FsType.UNKNOWN)],
)  # fmt: skip
def test_fs_type_from_name(raw: str | None, fs: FsType) -> None:
    assert FsType.from_name(raw) is fs


def test_scan_stats_entries() -> None:
    stats = ScanStats(
        dirs=2, files=5, logical_bytes=0, alloc_bytes=0, cloud_bytes=0, errors=0,
        denied_dirs=0, reparse_skipped=0, excluded_dirs=0, elapsed_s=0.0,
    )  # fmt: skip
    assert stats.entries == 7


@pytest.mark.parametrize(
    ("size", "cluster", "fs", "expected"),
    [
        (0, 4096, FsType.NTFS, 0),
        (NTFS_RESIDENT_MAX, 4096, FsType.NTFS, 0),
        (NTFS_RESIDENT_MAX + 1, 4096, FsType.NTFS, 4096),
        (4096, 4096, FsType.NTFS, 4096),
        (4097, 4096, FsType.NTFS, 8192),
        (0, 4096, FsType.REFS, 4096),
        (1, 65536, FsType.REFS, 65536),
        (0, 32768, FsType.EXFAT, 0),
        (1, 32768, FsType.EXFAT, 32768),
        (1000, 0, FsType.NTFS, 1000),
    ],
)
def test_estimate_alloc(size: int, cluster: int, fs: FsType, expected: int) -> None:
    assert estimate_alloc(size, cluster, fs) == expected


def test_estimate_alloc_rejects_negative() -> None:
    with pytest.raises(ValueError, match="size"):
        estimate_alloc(-1, 4096, FsType.NTFS)


@pytest.mark.parametrize(
    ("n", "text"),
    [(0, "0 B"), (1023, "1023 B"), (1536, "1.5 KB"), (10 * 1024**3, "10.0 GB"),
     (-2048, "-2.0 KB"), (3 * 1024**5, "3.0 PB"), (5 * 1024**6, "5120.0 PB")],
)  # fmt: skip
def test_format_size(n: int, text: str) -> None:
    assert format_size(n) == text


# --- schema DDL ---------------------------------------------------------------------------------


@pytest.fixture
def conn() -> Iterator[sqlite3.Connection]:
    c = sqlite3.connect(":memory:", isolation_level=None)
    try:
        c.execute("PRAGMA foreign_keys=ON")
        apply_schema(c)
        yield c
    finally:
        c.close()


def test_schema_creates_all_objects(conn: sqlite3.Connection) -> None:
    names = {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")
    }
    assert {"scan", "dir", "file", "finding", "llm_job", "finding_immutable"} <= names
    assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION


def _insert_scan(conn: sqlite3.Connection) -> int:
    cur = conn.execute(
        "INSERT INTO scan (scan_uid, root, root_key, started_at, status, strategy, media) "
        "VALUES ('u1', 'C:\\R', 'c:\\r', 0, 'running', 'scandir-sequential', 'ssd')"
    )
    assert cur.lastrowid is not None
    return cur.lastrowid


def test_records_insert_by_field_name(conn: sqlite3.Connection) -> None:
    scan_id = _insert_scan(conn)
    d = DirRecord(10, scan_id, None, "C:\\R", "c:\\r", 0x10, 1, int(DirFlags.SCAN_ROOT))
    conn.execute(
        f"INSERT INTO dir ({', '.join(DirRecord._fields)}) "  # noqa: S608 (constant names)
        f"VALUES ({', '.join('?' * len(DirRecord._fields))})",
        d,
    )
    f = FileRecord(10, "a.txt", "txt", 5, 0, 1, 1, 0x20, 0)
    conn.execute(
        f"INSERT INTO file ({', '.join(FileRecord._fields)}) "  # noqa: S608 (constant names)
        f"VALUES ({', '.join('?' * len(FileRecord._fields))})",
        f,
    )
    assert conn.execute("SELECT COUNT(*) FROM file").fetchone()[0] == 1


def test_schema_rejects_bad_media(conn: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO scan (scan_uid, root, root_key, started_at, status, strategy, media) "
            "VALUES ('u2', 'r', 'r', 0, 'running', 's', 'floppy')"
        )


def test_schema_finding_protected_must_be_unselectable(conn: sqlite3.Connection) -> None:
    scan_id = _insert_scan(conn)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO finding (scan_id, target_kind, target_id, source, risk, action, "
            "selectable, reclaim_alloc) VALUES (?, 'dir', 1, 'protected', 'never', 'trash', 1, 0)",
            (scan_id,),
        )


def test_schema_finding_verdict_is_immutable(conn: sqlite3.Connection) -> None:
    scan_id = _insert_scan(conn)
    conn.execute(
        "INSERT INTO finding (scan_id, target_kind, target_id, source, risk, action, "
        "selectable, reclaim_alloc) VALUES (?, 'dir', 1, 'unmatched', 'review', 'trash', 1, 0)",
        (scan_id,),
    )
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        conn.execute("UPDATE finding SET risk = 'safe'")
