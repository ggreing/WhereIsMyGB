"""Aggregation, retention and read queries on scan.db (DESIGN §4.4, §5.2). Owner: store agent.

Write functions (``aggregate``, ``retention``, ``purge_stale``, ``delete_scan``) are only
ever called on the writer's connection (inside the writer thread) or under the
``DataDirLock`` at startup. They expect an ``isolation_level=None`` connection (as returned
by ``open_scan_db``) and manage their own transactions. Read functions work on read-only
connections.
"""

from __future__ import annotations

import json
import sqlite3
import time
from array import array
from bisect import bisect_left
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from types import TracebackType
from typing import Any

from whereismygb.core import paths
from whereismygb.core.models import DirFlags, FileFlags, Media, ScanRow, ScanStatus
from whereismygb.store.schema import BIG_FILE_MIN

__all__ = [
    "DirSummary",
    "FileSummary",
    "FindingRow",
    "LargeFile",
    "ScanTotals",
    "TargetRow",
    "aggregate",
    "child_dirs",
    "child_names",
    "completed_scans",
    "count_flagged_dirs",
    "current_scan",
    "delete_scan",
    "dir_flag_counts",
    "dirs_at_least",
    "direct_files",
    "file_by_name",
    "find_dir",
    "finding_count",
    "finding_targets",
    "findings",
    "flagged_dirs",
    "get_scan",
    "large_files",
    "large_files_under",
    "latest_scan",
    "purge_stale",
    "retention",
    "root_dir",
    "scan_by_uid",
    "scan_by_uid_prefix",
    "scan_totals",
    "subtree_dirs",
    "subtree_ext_alloc",
    "subtree_has_ext",
    "top_files",
]

# --- writes -------------------------------------------------------------------------------------


def aggregate(conn: sqlite3.Connection, scan_id: int) -> None:
    """Fill ``dir.agg_*`` for every dir of ``scan_id`` and propagate CLOUD_DESCENDANT.

    For each dir D (subtree = D and all descendants):

    * ``agg_files``  = number of file rows in the subtree;
    * ``agg_logical`` = SUM(file.size); ``agg_alloc`` = SUM(file.alloc_est);
    * ``agg_shared_alloc`` = SUM(alloc_est) of files with ``FileFlags.HARDLINKED``;
    * ``agg_newest_mtime_ns`` = MAX(mtime_ns) over subtree files and dirs (NULLs ignored).
    * COLLAPSED dirs contribute their scanner-supplied ``agg_*`` instead of file rows
      (their own file rows and child dirs, if any, are ignored).
    * ``DirFlags.CLOUD_DESCENDANT`` is OR-ed into every proper ancestor of a dir with
      ``DirFlags.CLOUD`` (or ``CLOUD_DESCENDANT``) or of a file with ``FileFlags.CLOUD``.
      The bit is recomputed from scratch, so re-running ``aggregate`` is idempotent.

    Child ids are always greater than parent ids, so one pass over dir ids in descending
    order computes everything bottom-up. Memory: nine int64 arrays (~72 bytes per dir);
    file rows are reduced in SQL with ``GROUP BY dir_id``. Runs in one transaction.
    """
    with _Transaction(conn):
        _aggregate(conn, scan_id)


def retention(
    conn: sqlite3.Connection, root_key: str, keep_scan_id: int, *, chunk_rows: int = 10_000
) -> int:
    """Delete every other scan whose root overlaps ``root_key`` (same root, ancestor or
    descendant per ``paths.is_same_or_ancestor`` in either direction), any status.

    Deletes child tables first (llm_job, finding, file, dir, then scan), in transactions of
    about ``chunk_rows`` dir rows. Within a scan delete dirs in descending id order so
    ``dir.parent_id`` foreign keys are never violated. Returns the number of scans removed.
    """
    others = conn.execute(
        "SELECT id, root_key FROM scan WHERE id != ? ORDER BY id", (keep_scan_id,)
    ).fetchall()
    victims = [
        int(sid)
        for sid, key in others
        if paths.is_same_or_ancestor(key, root_key) or paths.is_same_or_ancestor(root_key, key)
    ]
    for sid in victims:
        delete_scan(conn, sid, chunk_rows=chunk_rows)
    return len(victims)


def purge_stale(
    conn: sqlite3.Connection, *, now: int | None = None, max_age_s: int = 86_400
) -> int:
    """Startup cleanup: delete ``aborted`` scans and ``running`` scans whose ``started_at``
    is older than ``max_age_s`` (chunked as in :func:`retention`). Call only while holding
    ``DataDirLock``. Returns the number of scans removed."""
    cutoff = (int(time.time()) if now is None else now) - max_age_s
    victims = [
        int(row[0])
        for row in conn.execute(
            "SELECT id FROM scan WHERE status = ? OR (status = ? AND started_at < ?) ORDER BY id",
            (ScanStatus.ABORTED.value, ScanStatus.RUNNING.value, cutoff),
        ).fetchall()
    ]
    for sid in victims:
        delete_scan(conn, sid)
    return len(victims)


def delete_scan(conn: sqlite3.Connection, scan_id: int, *, chunk_rows: int = 10_000) -> None:
    """Delete one scan and all of its rows, children first, in chunked transactions.

    First the scan row is marked ``aborted`` in its own committed transaction, so readers
    (``current_scan``, ``latest_scan``, ``completed_scans``, which take no lock) stop
    selecting it before any of its rows disappear. Then: llm_job, finding, then (file, dir)
    per descending dir-id range of about ``chunk_rows`` ids, then the scan row. Each chunk
    commits on its own, so an interruption leaves a consistent, partially deleted
    ``aborted`` scan that a later :func:`purge_stale` (or retention) finishes.
    """
    chunk_rows = max(1, chunk_rows)
    with _Transaction(conn):
        conn.execute(
            "UPDATE scan SET status = ?, finished_at = COALESCE(finished_at, ?) "
            "WHERE id = ? AND status != ?",
            (ScanStatus.ABORTED.value, int(time.time()), scan_id, ScanStatus.ABORTED.value),
        )
    for table in ("llm_job", "finding"):
        while True:
            with _Transaction(conn):
                cur = conn.execute(
                    f"DELETE FROM {table} WHERE id IN "  # noqa: S608 - fixed table names
                    f"(SELECT id FROM {table} WHERE scan_id = ? LIMIT ?)",
                    (scan_id, chunk_rows),
                )
            if cur.rowcount < chunk_rows:
                break
    lo, hi = conn.execute(
        "SELECT MIN(id), MAX(id) FROM dir WHERE scan_id = ?", (scan_id,)
    ).fetchone()
    if lo is not None:
        top = int(hi)
        while top >= lo:
            bottom = max(int(lo), top - chunk_rows + 1)
            with _Transaction(conn):
                conn.execute(
                    "DELETE FROM file WHERE dir_id IN "
                    "(SELECT id FROM dir WHERE id BETWEEN ? AND ? AND scan_id = ?)",
                    (bottom, top, scan_id),
                )
                conn.execute(
                    "DELETE FROM dir WHERE id BETWEEN ? AND ? AND scan_id = ?",
                    (bottom, top, scan_id),
                )
            top = bottom - 1
    with _Transaction(conn):
        conn.execute("DELETE FROM scan WHERE id = ?", (scan_id,))


# --- reads --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DirSummary:
    """A dir row with its aggregates (None aggregates are reported as 0)."""

    id: int
    parent_id: int | None
    path: str
    flags: int
    files: int
    logical: int
    alloc: int
    shared_alloc: int
    newest_mtime_ns: int | None


@dataclass(frozen=True, slots=True)
class FileSummary:
    """A file row joined with its directory path."""

    dir_id: int
    path: str
    size: int
    alloc_est: int
    mtime_ns: int | None
    flags: int


@dataclass(frozen=True, slots=True)
class ScanTotals:
    """Whole-scan figures for the report header."""

    dirs: int
    files: int
    logical: int
    alloc: int
    cloud_logical: int
    """SUM(size) of ``FileFlags.CLOUD`` files ("cloud-only N GB, local 0")."""
    denied_dirs: int
    """Dirs with DENIED or PARTIAL ("areas not scanned")."""
    reparse_skipped: int
    excluded_dirs: int


@dataclass(frozen=True, slots=True)
class FindingRow:
    """A ``finding`` row joined with the target's display path."""

    id: int
    target_kind: str
    target_id: int
    path: str
    source: str
    rule_ids: tuple[str, ...]
    risk: str
    action: str
    selectable: bool
    default_selected: bool
    sync_root: bool
    bulk_ok: bool
    reclaim_alloc: int
    shared_alloc: int
    block_reason: str | None


def _rule_ids(text: object) -> tuple[str, ...]:
    if not isinstance(text, str):
        return ()
    try:
        value = json.loads(text)
    except ValueError:
        return ()
    if not isinstance(value, list):
        return ()
    return tuple(str(v) for v in value)


def findings(
    conn: sqlite3.Connection, scan_id: int, *, risks: Iterable[str] | None = None
) -> list[FindingRow]:
    """Findings of ``scan_id`` (optionally only these risks), largest reclaim first."""
    params: list[object] = [scan_id]
    where = "f.scan_id = ?"
    if risks is not None:
        wanted = sorted(set(risks))
        if not wanted:
            return []
        where += f" AND f.risk IN ({', '.join('?' * len(wanted))})"
        params.extend(wanted)
    rows = conn.execute(
        f"""
        SELECT f.id, f.target_kind, f.target_id, d.path, fd.path, fl.name, f.source,
               f.rule_ids, f.risk, f.action, f.selectable, f.default_selected, f.sync_root,
               f.bulk_ok, f.reclaim_alloc, f.shared_alloc, f.block_reason
        FROM finding f
        LEFT JOIN dir d ON f.target_kind = 'dir' AND d.id = f.target_id
        LEFT JOIN file fl ON f.target_kind = 'file' AND fl.id = f.target_id
        LEFT JOIN dir fd ON fd.id = fl.dir_id
        WHERE {where}
        ORDER BY f.reclaim_alloc DESC, f.id
        """,  # noqa: S608 - placeholders only
        params,
    ).fetchall()
    out: list[FindingRow] = []
    for r in rows:
        if r[1] == "dir":
            path = str(r[3]) if r[3] is not None else "?"
        else:
            path = paths.join(str(r[4]), str(r[5])) if r[4] is not None else "?"
        out.append(
            FindingRow(
                id=int(r[0]),
                target_kind=str(r[1]),
                target_id=int(r[2]),
                path=path,
                source=str(r[6]),
                rule_ids=_rule_ids(r[7]),
                risk=str(r[8]),
                action=str(r[9]),
                selectable=bool(r[10]),
                default_selected=bool(r[11]),
                sync_root=bool(r[12]),
                bulk_ok=bool(r[13]),
                reclaim_alloc=int(r[14]),
                shared_alloc=int(r[15]),
                block_reason=None if r[16] is None else str(r[16]),
            )
        )
    return out


@dataclass(frozen=True, slots=True)
class TargetRow:
    """A finding with everything the clean executor re-checks (DESIGN §7.1 steps 1-4).

    For a file target the aggregates describe the file itself: ``agg_files`` 1,
    ``agg_logical`` its size, ``agg_alloc`` its ``alloc_est``, ``newest_mtime_ns`` its
    mtime.
    """

    finding: FindingRow
    path_key: str
    file_id: str | None
    """``'volserial:fileid'`` recorded at scan time (None when never probed)."""
    flags: int
    mtime_ns: int | None
    agg_files: int
    agg_logical: int
    agg_alloc: int
    newest_mtime_ns: int | None


def finding_targets(
    conn: sqlite3.Connection, scan_id: int, finding_ids: Iterable[int] | None = None
) -> list[TargetRow]:
    """Findings of ``scan_id`` (optionally only ``finding_ids``) with target identity and
    aggregates, largest reclaim first."""
    rows = findings(conn, scan_id)
    if finding_ids is not None:
        wanted = set(finding_ids)
        rows = [r for r in rows if r.id in wanted]
    out: list[TargetRow] = []
    for f in rows:
        if f.target_kind == "dir":
            d = conn.execute(
                "SELECT path_key, file_id, flags, mtime_ns, agg_files, agg_logical, "
                "agg_alloc, agg_newest_mtime_ns FROM dir WHERE id = ?",
                (f.target_id,),
            ).fetchone()
            if d is None:
                continue
            out.append(
                TargetRow(
                    finding=f,
                    path_key=str(d[0]),
                    file_id=None if d[1] is None else str(d[1]),
                    flags=int(d[2]),
                    mtime_ns=_opt_int(d[3]),
                    agg_files=int(d[4] or 0),
                    agg_logical=int(d[5] or 0),
                    agg_alloc=int(d[6] or 0),
                    newest_mtime_ns=_opt_int(d[7]),
                )
            )
        else:
            r = conn.execute(
                "SELECT file_id, flags, mtime_ns, size, alloc_est FROM file WHERE id = ?",
                (f.target_id,),
            ).fetchone()
            if r is None:
                continue
            out.append(
                TargetRow(
                    finding=f,
                    path_key=paths.key_from_canonical(f.path),
                    file_id=None if r[0] is None else str(r[0]),
                    flags=int(r[1]),
                    mtime_ns=_opt_int(r[2]),
                    agg_files=1,
                    agg_logical=int(r[3]),
                    agg_alloc=int(r[4]),
                    newest_mtime_ns=_opt_int(r[2]),
                )
            )
    return out


def finding_count(conn: sqlite3.Connection, scan_id: int) -> int:
    """Number of findings stored for ``scan_id``."""
    row = conn.execute("SELECT COUNT(*) FROM finding WHERE scan_id = ?", (scan_id,)).fetchone()
    return int(row[0])


def get_scan(conn: sqlite3.Connection, scan_id: int) -> ScanRow | None:
    """The scan row with this id (any status)."""
    row = conn.execute("SELECT * FROM scan WHERE id = ?", (scan_id,)).fetchone()
    return None if row is None else _scan_row(row)


def current_scan(conn: sqlite3.Connection, root_key: str) -> ScanRow | None:
    """Latest ``completed`` scan whose ``root_key`` equals ``root_key`` (DESIGN §5.2)."""
    row = conn.execute(
        "SELECT * FROM scan WHERE root_key = ? AND status = ? "
        "ORDER BY finished_at DESC, id DESC LIMIT 1",
        (root_key, ScanStatus.COMPLETED.value),
    ).fetchone()
    return None if row is None else _scan_row(row)


def latest_scan(conn: sqlite3.Connection) -> ScanRow | None:
    """Most recently finished ``completed`` scan of any root."""
    row = conn.execute(
        "SELECT * FROM scan WHERE status = ? ORDER BY finished_at DESC, id DESC LIMIT 1",
        (ScanStatus.COMPLETED.value,),
    ).fetchone()
    return None if row is None else _scan_row(row)


def completed_scans(conn: sqlite3.Connection) -> list[ScanRow]:
    """Every ``completed`` scan, newest first (used to find the scan that contains a path)."""
    rows = conn.execute(
        "SELECT * FROM scan WHERE status = ? ORDER BY finished_at DESC, id DESC",
        (ScanStatus.COMPLETED.value,),
    ).fetchall()
    return [_scan_row(r) for r in rows]


def scan_by_uid(conn: sqlite3.Connection, scan_uid: str) -> ScanRow | None:
    """The scan with exactly this ``scan_uid`` (any status)."""
    row = conn.execute("SELECT * FROM scan WHERE scan_uid = ?", (scan_uid,)).fetchone()
    return None if row is None else _scan_row(row)


def scan_by_uid_prefix(conn: sqlite3.Connection, prefix: str) -> ScanRow | None:
    """The scan whose ``scan_uid`` starts with ``prefix`` (>= 6 hex chars), if unique.

    Any status is returned; callers that need a usable scan must check ``status``.

    Raises:
        ValueError: ``prefix`` is shorter than 6 characters or not hexadecimal.
    """
    prefix = prefix.strip().casefold()
    if len(prefix) < 6 or any(c not in "0123456789abcdef" for c in prefix):
        raise ValueError("a scan id prefix needs at least 6 hex characters")
    rows = conn.execute(
        "SELECT * FROM scan WHERE substr(scan_uid, 1, ?) = ? LIMIT 2", (len(prefix), prefix)
    ).fetchall()
    return _scan_row(rows[0]) if len(rows) == 1 else None


def root_dir(conn: sqlite3.Connection, scan_id: int) -> DirSummary:
    """The scan's root dir (``parent_id IS NULL``).

    Raises:
        LookupError: the scan has no dir rows.
    """
    row = conn.execute(
        f"SELECT {_DIR_COLS} FROM dir WHERE parent_id IS NULL AND scan_id = ? "  # noqa: S608
        "ORDER BY id LIMIT 1",
        (scan_id,),
    ).fetchone()
    if row is None:
        raise LookupError(f"scan {scan_id} has no root dir")
    return _dir_summary(row)


def find_dir(conn: sqlite3.Connection, scan_id: int, path_key: str) -> DirSummary | None:
    """The dir with this exact ``path_key`` in ``scan_id``."""
    row = conn.execute(
        f"SELECT {_DIR_COLS} FROM dir WHERE scan_id = ? AND path_key = ?",  # noqa: S608
        (scan_id, path_key),
    ).fetchone()
    return None if row is None else _dir_summary(row)


def child_dirs(conn: sqlite3.Connection, dir_id: int, *, limit: int = 20) -> list[DirSummary]:
    """Direct child dirs of ``dir_id`` ordered by ``agg_alloc`` DESC, then path."""
    rows = conn.execute(
        f"SELECT {_DIR_COLS} FROM dir WHERE parent_id = ? "  # noqa: S608
        "ORDER BY COALESCE(agg_alloc, 0) DESC, path LIMIT ?",
        (dir_id, limit),
    ).fetchall()
    return [_dir_summary(r) for r in rows]


def subtree_dirs(
    conn: sqlite3.Connection, dir_id: int, *, max_depth: int = 3
) -> list[tuple[int, DirSummary]]:
    """``(depth, dir)`` for every descendant of ``dir_id`` down to ``max_depth`` levels.

    Depth 1 is a direct child. Ordered by ``agg_alloc`` DESC, then depth, then path, so an
    ancestor always comes before a descendant of equal size. ``dir_id`` itself is excluded.
    """
    if max_depth < 1:
        return []
    rows = conn.execute(
        f"""
        WITH RECURSIVE sub(id, depth) AS (
          SELECT id, 1 FROM dir WHERE parent_id = :base
          UNION ALL
          SELECT d.id, sub.depth + 1 FROM dir d JOIN sub ON d.parent_id = sub.id
          WHERE sub.depth < :max_depth
        )
        SELECT {_DIR_COLS_D}, sub.depth
        FROM sub JOIN dir d ON d.id = sub.id
        ORDER BY COALESCE(d.agg_alloc, 0) DESC, sub.depth, d.path
        """,  # noqa: S608
        {"base": dir_id, "max_depth": max_depth},
    ).fetchall()
    return [(int(r[9]), _dir_summary(r)) for r in rows]


def flagged_dirs(
    conn: sqlite3.Connection, scan_id: int, mask: int, *, limit: int = 20
) -> list[DirSummary]:
    """Dirs of ``scan_id`` with any bit of ``mask`` set, ordered by path."""
    rows = conn.execute(
        f"SELECT {_DIR_COLS} FROM dir WHERE scan_id = ? AND (flags & ?) != 0 "  # noqa: S608
        "ORDER BY path LIMIT ?",
        (scan_id, mask, limit),
    ).fetchall()
    return [_dir_summary(r) for r in rows]


def count_flagged_dirs(conn: sqlite3.Connection, scan_id: int, mask: int) -> int:
    """Number of dirs of ``scan_id`` with any bit of ``mask`` set."""
    row = conn.execute(
        "SELECT COUNT(*) FROM dir WHERE scan_id = ? AND (flags & ?) != 0", (scan_id, mask)
    ).fetchone()
    return int(row[0])


def top_files(conn: sqlite3.Connection, dir_id: int, *, limit: int = 20) -> list[FileSummary]:
    """Largest files (by ``alloc_est`` DESC, then ``size`` DESC) in the subtree of ``dir_id``."""
    rows = conn.execute(
        """
        WITH RECURSIVE sub(id) AS (
          SELECT ? UNION ALL SELECT d.id FROM dir d JOIN sub ON d.parent_id = sub.id
        )
        SELECT f.dir_id, d.path, f.name, f.size, f.alloc_est, f.mtime_ns, f.flags
        FROM file f JOIN sub ON f.dir_id = sub.id JOIN dir d ON d.id = f.dir_id
        ORDER BY f.alloc_est DESC, f.size DESC, f.id
        LIMIT ?
        """,
        (dir_id, limit),
    ).fetchall()
    return [
        FileSummary(
            dir_id=int(r[0]),
            path=paths.join(str(r[1]), str(r[2])),
            size=int(r[3]),
            alloc_est=int(r[4]),
            mtime_ns=None if r[5] is None else int(r[5]),
            flags=int(r[6]),
        )
        for r in rows
    ]


@dataclass(frozen=True, slots=True)
class LargeFile:
    """A file row of :func:`large_files` (its id and folder id included)."""

    id: int
    dir_id: int
    path: str
    size: int
    alloc_est: int
    mtime_ns: int | None
    flags: int


_FILE_ROW = "f.id, f.dir_id, d.path, f.name, f.size, f.alloc_est, f.mtime_ns, f.flags"


def _large_file(r: Any) -> LargeFile:
    return LargeFile(
        id=int(r[0]),
        dir_id=int(r[1]),
        path=paths.join(str(r[2]), str(r[3])),
        size=int(r[4]),
        alloc_est=int(r[5]),
        mtime_ns=None if r[6] is None else int(r[6]),
        flags=int(r[7]),
    )


def _big_clause(min_alloc: int) -> tuple[str, str]:
    """``(FROM clause, WHERE condition)`` for files of at least ``min_alloc`` bytes. When
    ``min_alloc`` allows it the partial index ``file_big`` is forced (``INDEXED BY``) and
    its literal bound is repeated (SQLite only uses a partial index when the WHERE
    implies the index's, which a bound parameter alone never does): the query then
    reads only the files above the floor, whatever the planner's statistics say."""
    if min_alloc >= BIG_FILE_MIN:
        return (
            "file f INDEXED BY file_big JOIN dir d ON d.id = f.dir_id",
            f"f.alloc_est >= {BIG_FILE_MIN} AND f.alloc_est >= ?",
        )
    return "file f JOIN dir d ON d.id = f.dir_id", "f.alloc_est >= ?"


def large_files(
    conn: sqlite3.Connection,
    scan_id: int,
    *,
    min_alloc: int,
    limit: int = 500,
    offset: int = 0,
) -> list[LargeFile]:
    """Files of ``scan_id`` with ``alloc_est >= min_alloc``, largest first (at most
    ``limit``, after skipping ``offset``). With ``min_alloc >= BIG_FILE_MIN`` the query
    reads only the partial index ``file_big``, not the whole ``file`` table."""
    source, where = _big_clause(min_alloc)
    rows = conn.execute(
        f"""
        SELECT {_FILE_ROW}
        FROM {source}
        WHERE {where} AND d.scan_id = ?
        ORDER BY f.alloc_est DESC, f.size DESC, f.id
        LIMIT ? OFFSET ?
        """,  # noqa: S608 - constants and placeholders only
        (min_alloc, scan_id, limit, offset),
    ).fetchall()
    return [_large_file(r) for r in rows]


def large_files_under(
    conn: sqlite3.Connection, scan_id: int, dir_key: str, *, min_alloc: int, limit: int = 20
) -> list[LargeFile]:
    """Files of at least ``min_alloc`` bytes anywhere below the folder ``dir_key`` (its
    path key), largest first. Bounded by the partial index ``file_big`` (when
    ``min_alloc >= BIG_FILE_MIN``) instead of a recursive walk of the subtree."""
    source, where = _big_clause(min_alloc)
    sep = "/" if dir_key.startswith("/") else "\\"  # POSIX keys start with "/"
    prefix = dir_key if dir_key.endswith(sep) else dir_key + sep
    rows = conn.execute(
        f"""
        SELECT {_FILE_ROW}
        FROM {source}
        WHERE {where} AND d.scan_id = ?
          AND (d.path_key = ? OR substr(d.path_key, 1, ?) = ?)
        ORDER BY f.alloc_est DESC, f.size DESC, f.id
        LIMIT ?
        """,  # noqa: S608 - constants and placeholders only
        (min_alloc, scan_id, dir_key, len(prefix), prefix, limit),
    ).fetchall()
    return [_large_file(r) for r in rows]


def direct_files(conn: sqlite3.Connection, dir_id: int, *, limit: int = 20) -> list[LargeFile]:
    """The largest files directly in ``dir_id`` (index ``file_dir``; no recursion)."""
    rows = conn.execute(
        f"""
        SELECT {_FILE_ROW}
        FROM file f JOIN dir d ON d.id = f.dir_id
        WHERE f.dir_id = ?
        ORDER BY f.alloc_est DESC, f.size DESC, f.id
        LIMIT ?
        """,  # noqa: S608 - constants and placeholders only
        (dir_id, limit),
    ).fetchall()
    return [_large_file(r) for r in rows]


def dirs_at_least(conn: sqlite3.Connection, scan_id: int, min_alloc: int) -> list[DirSummary]:
    """Dirs of ``scan_id`` whose exclusive allocation (``agg_alloc - agg_shared_alloc``)
    is at least ``min_alloc``: one pass over the ``dir`` rows of the scan (stored
    aggregates, no recursion, no file rows)."""
    rows = conn.execute(
        f"SELECT {_DIR_COLS} FROM dir WHERE scan_id = ? "  # noqa: S608
        "AND COALESCE(agg_alloc, 0) - COALESCE(agg_shared_alloc, 0) >= ?",
        (scan_id, min_alloc),
    ).fetchall()
    return [_dir_summary(r) for r in rows]


def subtree_ext_alloc(
    conn: sqlite3.Connection, dir_id: int, *, limit: int = 5
) -> tuple[list[tuple[str, int]], int]:
    """``([(ext, alloc_est sum)...], total alloc_est)`` of the files anywhere below
    ``dir_id``: the ``limit`` extensions with the most allocated bytes (``""`` for files
    without one), largest first, and the total over every file. One recursive pass over
    the subtree's dir rows (index ``dir_parent``) and their file rows (``file_dir``)."""
    rows = conn.execute(
        """
        WITH RECURSIVE sub(id) AS (
          SELECT ? UNION ALL SELECT d.id FROM dir d JOIN sub ON d.parent_id = sub.id
        )
        SELECT COALESCE(f.ext, ''), SUM(f.alloc_est)
        FROM file f JOIN sub ON f.dir_id = sub.id
        GROUP BY COALESCE(f.ext, '')
        ORDER BY SUM(f.alloc_est) DESC, COALESCE(f.ext, '')
        """,
        (dir_id,),
    ).fetchall()
    total = sum(int(r[1] or 0) for r in rows)
    return [(str(r[0]), int(r[1] or 0)) for r in rows[:limit]], total


def subtree_has_ext(conn: sqlite3.Connection, dir_id: int, ext: str) -> bool:
    """Whether any file anywhere below ``dir_id`` has the (casefolded) extension ``ext``."""
    row = conn.execute(
        """
        WITH RECURSIVE sub(id) AS (
          SELECT ? UNION ALL SELECT d.id FROM dir d JOIN sub ON d.parent_id = sub.id
        )
        SELECT 1 FROM file f JOIN sub ON f.dir_id = sub.id WHERE f.ext = ? LIMIT 1
        """,
        (dir_id, ext),
    ).fetchone()
    return row is not None


def child_names(
    conn: sqlite3.Connection, dir_id: int, *, limit: int = 64
) -> list[tuple[str, bool, int]]:
    """``(name, is_dir, exclusive alloc)`` of the direct children of ``dir_id``: folders
    first by size, then files by size (at most ``limit`` of each). Names are the last
    segment of the stored path (folders) or ``file.name``."""
    dirs = conn.execute(
        "SELECT path, COALESCE(agg_alloc, 0) - COALESCE(agg_shared_alloc, 0) FROM dir "
        "WHERE parent_id = ? ORDER BY COALESCE(agg_alloc, 0) DESC, path LIMIT ?",
        (dir_id, limit),
    ).fetchall()
    files = conn.execute(
        "SELECT name, alloc_est FROM file WHERE dir_id = ? ORDER BY alloc_est DESC, name LIMIT ?",
        (dir_id, limit),
    ).fetchall()
    out: list[tuple[str, bool, int]] = []
    for r in dirs:
        path = str(r[0])
        name = path.rstrip("\\/").replace("/", "\\").rsplit("\\", 1)[-1]
        out.append((name, True, max(0, int(r[1] or 0))))
    out.extend((str(r[0]), False, int(r[1] or 0)) for r in files)
    return out


def file_by_name(conn: sqlite3.Connection, dir_id: int, name: str) -> LargeFile | None:
    """The file ``name`` (exact stored name) directly in ``dir_id``, or None."""
    row = conn.execute(
        f"SELECT {_FILE_ROW} FROM file f JOIN dir d ON d.id = f.dir_id "  # noqa: S608
        "WHERE f.dir_id = ? AND f.name = ? LIMIT 1",
        (dir_id, name),
    ).fetchone()
    return None if row is None else _large_file(row)


def dir_flag_counts(conn: sqlite3.Connection, scan_id: int) -> tuple[int, int]:
    """``(denied or partial dirs, excluded dirs)`` of ``scan_id`` from the ``dir`` table
    only (``scan_totals`` also passes over every file)."""
    row = conn.execute(
        "SELECT COALESCE(SUM((flags & ?) != 0), 0), COALESCE(SUM((flags & ?) != 0), 0) "
        "FROM dir WHERE scan_id = ?",
        (int(DirFlags.DENIED | DirFlags.PARTIAL), int(DirFlags.EXCLUDED), scan_id),
    ).fetchone()
    return int(row[0]), int(row[1])


def scan_totals(conn: sqlite3.Connection, scan_id: int) -> ScanTotals:
    """Totals for the report header (root aggregates + flag counts).

    ``reparse_skipped`` counts REPARSE dirs plus REPARSE (link) files.
    """
    root = root_dir(conn, scan_id)
    d = conn.execute(
        """
        SELECT COUNT(*),
               COALESCE(SUM((flags & :denied) != 0), 0),
               COALESCE(SUM((flags & :reparse) != 0), 0),
               COALESCE(SUM((flags & :excluded) != 0), 0)
        FROM dir WHERE scan_id = :scan
        """,
        {
            "scan": scan_id,
            "denied": int(DirFlags.DENIED | DirFlags.PARTIAL),
            "reparse": int(DirFlags.REPARSE),
            "excluded": int(DirFlags.EXCLUDED),
        },
    ).fetchone()
    f = conn.execute(
        """
        SELECT COALESCE(SUM(CASE WHEN f.flags & :cloud THEN f.size ELSE 0 END), 0),
               COALESCE(SUM((f.flags & :reparse) != 0), 0)
        FROM file f WHERE f.dir_id IN (SELECT id FROM dir WHERE scan_id = :scan)
        """,
        {"scan": scan_id, "cloud": int(FileFlags.CLOUD), "reparse": int(FileFlags.REPARSE)},
    ).fetchone()
    return ScanTotals(
        dirs=int(d[0]),
        files=root.files,
        logical=root.logical,
        alloc=root.alloc,
        cloud_logical=int(f[0]),
        denied_dirs=int(d[1]),
        reparse_skipped=int(d[2]) + int(f[1]),
        excluded_dirs=int(d[3]),
    )


# --- helpers ------------------------------------------------------------------------------------

_DIR_COLS = (
    "id, parent_id, path, flags, agg_files, agg_logical, agg_alloc, agg_shared_alloc, "
    "agg_newest_mtime_ns"
)
_DIR_COLS_D = ", ".join(f"d.{c.strip()}" for c in _DIR_COLS.split(","))

_NO_MTIME = -(2**63)
"""Sentinel for "no mtime seen" in the int64 aggregation arrays."""


class _Transaction:
    """``BEGIN``/``COMMIT`` (``ROLLBACK`` on error) on an ``isolation_level=None`` connection.

    Inside an already open transaction it does nothing (the caller owns the transaction).
    """

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self._own = False

    def __enter__(self) -> None:
        if not self._conn.in_transaction:
            self._conn.execute("BEGIN")
            self._own = True

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if not self._own:
            return
        if exc_type is None:
            self._conn.execute("COMMIT")
        elif self._conn.in_transaction:
            self._conn.execute("ROLLBACK")


def _opt_int(v: object) -> int | None:
    return None if v is None else int(v)  # type: ignore[call-overload]


def _scan_row(row: sqlite3.Row) -> ScanRow:
    return ScanRow(
        id=int(row["id"]),
        scan_uid=str(row["scan_uid"]),
        root=str(row["root"]),
        root_key=str(row["root_key"]),
        started_at=int(row["started_at"]),
        finished_at=_opt_int(row["finished_at"]),
        status=ScanStatus(row["status"]),
        strategy=str(row["strategy"]),
        media=Media(row["media"]),
        fs_type=None if row["fs_type"] is None else str(row["fs_type"]),
        volume_serial=_opt_int(row["volume_serial"]),
        cluster_size=_opt_int(row["cluster_size"]),
        entries=int(row["entries"]),
        errors=int(row["errors"]),
    )


def _dir_summary(r: sqlite3.Row) -> DirSummary:
    return DirSummary(
        id=int(r[0]),
        parent_id=_opt_int(r[1]),
        path=str(r[2]),
        flags=int(r[3]),
        files=int(r[4] or 0),
        logical=int(r[5] or 0),
        alloc=int(r[6] or 0),
        shared_alloc=int(r[7] or 0),
        newest_mtime_ns=_opt_int(r[8]),
    )


def _aggregate(conn: sqlite3.Connection, scan_id: int) -> None:
    collapsed = int(DirFlags.COLLAPSED)
    cloud_dir_bits = int(DirFlags.CLOUD | DirFlags.CLOUD_DESCENDANT)
    cloud_desc = int(DirFlags.CLOUD_DESCENDANT)

    ids = array("q")
    parent = array("q")
    flags = array("q")
    files = array("q")
    logical = array("q")
    alloc = array("q")
    shared = array("q")
    newest = array("q")
    for did, pid, fl, mt, af, al, aa, asd, an in conn.execute(
        "SELECT id, parent_id, flags, mtime_ns, agg_files, agg_logical, agg_alloc, "
        "agg_shared_alloc, agg_newest_mtime_ns FROM dir WHERE scan_id = ? ORDER BY id",
        (scan_id,),
    ):
        ids.append(did)
        parent.append(-1 if pid is None else pid)
        flags.append(fl & ~cloud_desc)  # CLOUD_DESCENDANT is recomputed from scratch
        own_newest = _NO_MTIME if mt is None else mt
        if fl & collapsed:
            files.append(af or 0)
            logical.append(al or 0)
            alloc.append(aa or 0)
            shared.append(asd or 0)
            newest.append(max(own_newest, _NO_MTIME if an is None else an))
        else:
            files.append(0)
            logical.append(0)
            alloc.append(0)
            shared.append(0)
            newest.append(own_newest)
    n = len(ids)
    if n == 0:
        return

    def index_of(dir_id: int) -> int:
        i = bisect_left(ids, dir_id)
        return i if i < n and ids[i] == dir_id else -1

    # Direct file sums per dir. Dir ids of different scans never interleave (every scan
    # allocates its ids above MAX(dir.id)), and index_of() drops any id not in this scan.
    for dir_id, cnt, size, alc, shr, mt, cloud in conn.execute(
        "SELECT dir_id, COUNT(*), SUM(size), SUM(alloc_est), "
        "SUM(CASE WHEN flags & ? THEN alloc_est ELSE 0 END), MAX(mtime_ns), MAX(flags & ?) "
        "FROM file WHERE dir_id BETWEEN ? AND ? GROUP BY dir_id",
        (int(FileFlags.HARDLINKED), int(FileFlags.CLOUD), ids[0], ids[-1]),
    ):
        i = index_of(dir_id)
        if i < 0 or flags[i] & collapsed:
            continue
        files[i] += cnt
        logical[i] += size or 0
        alloc[i] += alc or 0
        shared[i] += shr or 0
        if mt is not None and mt > newest[i]:
            newest[i] = mt
        if cloud:
            flags[i] |= cloud_desc

    # Children always have larger ids than their parents: one descending pass is bottom-up.
    for i in range(n - 1, -1, -1):
        pid = parent[i]
        if pid < 0:
            continue
        j = index_of(pid)
        if j < 0 or j >= i or flags[j] & collapsed:
            continue
        files[j] += files[i]
        logical[j] += logical[i]
        alloc[j] += alloc[i]
        shared[j] += shared[i]
        if newest[i] > newest[j]:
            newest[j] = newest[i]
        if flags[i] & cloud_dir_bits:
            flags[j] |= cloud_desc

    def updates() -> Iterator[tuple[int | None, ...]]:
        for i in range(n):
            nw = newest[i]
            yield (
                files[i],
                logical[i],
                alloc[i],
                shared[i],
                None if nw == _NO_MTIME else nw,
                flags[i],
                ids[i],
            )

    conn.executemany(
        "UPDATE dir SET agg_files = ?, agg_logical = ?, agg_alloc = ?, agg_shared_alloc = ?, "
        "agg_newest_mtime_ns = ?, flags = ? WHERE id = ?",
        updates(),
    )
