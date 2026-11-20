"""scan.db schema v1 (DESIGN §5.3) and connection setup (DESIGN §5.1).

``SCAN_DB_DDL`` and :func:`apply_schema` are final. :func:`open_scan_db` is owned by the
store agent.

scan.db is a regenerable cache: a database whose ``user_version`` differs from
``SCHEMA_VERSION`` is deleted and recreated when opened for writing. The full v1 schema,
including ``finding`` and ``llm_job``, is created now so later milestones need no migration.
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

from whereismygb.core.appdirs import MARKER_NAME, is_owned
from whereismygb.core.errors import ScanDbUnavailableError, UnsafeLocationError
from whereismygb.core.lock import check_local_location

__all__ = [
    "BIG_FILE_MIN",
    "SCAN_DB_DDL",
    "SCAN_DB_FILES",
    "SCAN_DB_NAME",
    "SCAN_DB_PRAGMAS",
    "SCHEMA_VERSION",
    "apply_schema",
    "open_scan_db",
]

#: ``PRAGMA user_version`` of scan.db. The tables are the DESIGN §5.3 v1 schema; the number
#: also versions how stored values are derived: 2 = ``path_key`` uses the length-preserving
#: simple fold of ``core.paths.key_from_canonical`` instead of ``str.casefold`` (databases
#: written with casefolded keys are recreated, scan.db being a regenerable cache);
#: 3 = every completed scan carries its ``finding`` rows (M2 judge; DDL unchanged);
#: 4 = ``finding`` also checks ``bulk_ok -> selectable`` and ``never -> not
#: selectable``, and the immutability trigger covers every verdict column (target,
#: action, sync_root, block_reason, scan_id, rule_ids); 5 = the partial index ``file_big``
#: (large files for the space view, ADR-0011) and the ``drive_root_child`` verdict of the
#: judge. Older databases are recreated.
SCHEMA_VERSION = 5

#: Lower bound (bytes, 100 MiB) of the partial index ``file_big``: the space view's large
#: files are read from this small index instead of the whole ``file`` table. Keep it equal
#: to the literal in the DDL.
BIG_FILE_MIN = 104_857_600

_log = logging.getLogger(__name__)

SCAN_DB_NAME = "scan.db"

#: The only file names scan.db recreation may delete (self-owned dir contract, DESIGN §9.2).
SCAN_DB_FILES = (SCAN_DB_NAME, f"{SCAN_DB_NAME}-wal", f"{SCAN_DB_NAME}-shm")

#: Applied, in order, to every connection (read-only ones skip ``journal_mode``).
SCAN_DB_PRAGMAS = (
    "PRAGMA journal_mode=WAL",
    "PRAGMA synchronous=NORMAL",
    "PRAGMA busy_timeout=5000",
    "PRAGMA temp_store=MEMORY",
    "PRAGMA foreign_keys=ON",
)

# Statements are verbatim from DESIGN §5.3; comments are translated to English.
SCAN_DB_DDL = """
CREATE TABLE scan (
  id            INTEGER PRIMARY KEY,
  scan_uid      TEXT    NOT NULL UNIQUE,         -- random UUID (for handles)
  root          TEXT    NOT NULL,                -- canonical
  root_key      TEXT    NOT NULL,                -- path_key
  started_at    INTEGER NOT NULL,                -- epoch s
  finished_at   INTEGER,
  status        TEXT    NOT NULL CHECK (status IN ('running','completed','aborted')),
  strategy      TEXT    NOT NULL,
  media         TEXT    NOT NULL CHECK (media IN ('ssd','hdd','unknown','remote')),
  fs_type       TEXT,
  volume_serial INTEGER,
  cluster_size  INTEGER,
  entries       INTEGER NOT NULL DEFAULT 0,
  errors        INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX scan_root ON scan(root_key, status, finished_at);

CREATE TABLE dir (
  id         INTEGER PRIMARY KEY,                -- pre-assigned by the scanner
  scan_id    INTEGER NOT NULL REFERENCES scan(id),
  parent_id  INTEGER REFERENCES dir(id),
  path       TEXT    NOT NULL,                   -- canonical (display)
  path_key   TEXT    NOT NULL,                   -- casefold canonical (comparison)
  file_id    TEXT,                               -- 'volserial:fileid' (cleanup candidates only)
  attrs      INTEGER NOT NULL,
  mtime_ns   INTEGER,
  flags      INTEGER NOT NULL DEFAULT 0,         -- REPARSE, CLOUD, CLOUD_DESCENDANT, SYNC_ROOT,
                                                 -- DENIED, COLLAPSED, STRUCTURAL, PROTECTED
  agg_files  INTEGER, agg_logical INTEGER, agg_alloc INTEGER,
  agg_shared_alloc INTEGER,                      -- estimated hard-link shared part
  agg_newest_mtime_ns INTEGER,
  UNIQUE (scan_id, path_key)
);
CREATE INDEX dir_parent ON dir(parent_id);

CREATE TABLE file (
  id        INTEGER PRIMARY KEY,
  dir_id    INTEGER NOT NULL REFERENCES dir(id),
  name      TEXT    NOT NULL,
  ext       TEXT,
  size      INTEGER NOT NULL,
  alloc_est INTEGER NOT NULL,
  mtime_ns  INTEGER,
  btime_ns  INTEGER,
  attrs     INTEGER NOT NULL,
  flags     INTEGER NOT NULL DEFAULT 0,
  file_id   TEXT                                  -- cleanup / duplicate candidates only
);
CREATE INDEX file_dir ON file(dir_id);
CREATE INDEX file_big ON file(alloc_est) WHERE alloc_est >= 104857600;

-- Verdicts: exactly one per target (the strictest verdict wins, DESIGN §6.1)
CREATE TABLE finding (
  id               INTEGER PRIMARY KEY,
  scan_id          INTEGER NOT NULL REFERENCES scan(id),
  target_kind      TEXT    NOT NULL CHECK (target_kind IN ('dir','file')),
  target_id        INTEGER NOT NULL,
  source           TEXT    NOT NULL CHECK (source IN ('structural','protected','rule','duplicate','unmatched')),
  rule_ids         TEXT,                           -- every matched rule_id (JSON array)
  risk             TEXT    NOT NULL CHECK (risk IN ('safe','likely_safe','review','never')),
  action           TEXT    NOT NULL CHECK (action IN ('trash','native_command','explain_only')),
  selectable       INTEGER NOT NULL CHECK (selectable IN (0,1)),       -- effective value incl. ancestor/descendant protection
  default_selected INTEGER NOT NULL DEFAULT 0 CHECK (default_selected IN (0,1)),
  sync_root        INTEGER NOT NULL DEFAULT 0 CHECK (sync_root IN (0,1)),
  bulk_ok          INTEGER NOT NULL DEFAULT 0 CHECK (bulk_ok IN (0,1)), -- bulk selection allowed
  reclaim_alloc    INTEGER NOT NULL,               -- exclusive allocation
  shared_alloc     INTEGER NOT NULL DEFAULT 0,
  dup_group_id     INTEGER,                        -- v0.2
  block_reason     TEXT,                           -- 'bin_capacity','path_too_long','app_running',...
  UNIQUE (scan_id, target_kind, target_id),
  CHECK (selectable = 0 OR action = 'trash'),
  CHECK (default_selected = 0 OR (selectable = 1 AND risk = 'safe' AND source = 'rule' AND sync_root = 0)),
  CHECK (source NOT IN ('structural','protected') OR (risk = 'never' AND selectable = 0 AND action = 'explain_only')),
  CHECK (source NOT IN ('unmatched','duplicate') OR (risk = 'review' AND default_selected = 0)),
  CHECK (sync_root = 0 OR (risk IN ('review','never') AND default_selected = 0)),
  CHECK (bulk_ok = 0 OR source = 'rule'),
  CHECK (bulk_ok = 0 OR selectable = 1),
  CHECK (risk <> 'never' OR selectable = 0)
);
CREATE INDEX finding_scan_risk ON finding(scan_id, risk, reclaim_alloc DESC);
CREATE TRIGGER finding_immutable BEFORE UPDATE OF risk, selectable, default_selected, source, bulk_ok,
  target_kind, target_id, action, sync_root, block_reason, scan_id, rule_ids ON finding
BEGIN SELECT RAISE(ABORT, 'finding verdict is immutable'); END;

CREATE TABLE llm_job (
  id          INTEGER PRIMARY KEY,
  scan_id     INTEGER NOT NULL REFERENCES scan(id),
  dir_id      INTEGER NOT NULL REFERENCES dir(id),
  cache_key   TEXT    NOT NULL,
  status      TEXT    NOT NULL CHECK (status IN ('pending','in_flight','done','failed','skipped')),
  attempts    INTEGER NOT NULL DEFAULT 0,
  owner_pid   INTEGER, owner_started_at INTEGER,
  last_error  TEXT,
  updated_at  INTEGER NOT NULL,
  UNIQUE (scan_id, dir_id)
);
CREATE INDEX llm_job_dir ON llm_job(dir_id);
CREATE INDEX llm_job_status ON llm_job(status, updated_at);

-- v0.2: dup_group(id, scan_id, full_hash, size, member_count),
--       dup_member(group_id, file_id, role CHECK(role IN ('keep','trash','undecided'))),
--       hash_cache(file_key, size, mtime_ns, change_time, partial, full)
"""


def apply_schema(conn: sqlite3.Connection) -> None:
    """Create every v1 table/index/trigger on an EMPTY database and set ``user_version``.

    Runs as one ``executescript`` (which commits any pending transaction first).

    Raises:
        sqlite3.OperationalError: if any object already exists.
    """
    conn.executescript(f"BEGIN;\n{SCAN_DB_DDL}\nPRAGMA user_version={SCHEMA_VERSION};\nCOMMIT;")


def _db_files(path: Path) -> tuple[Path, ...]:
    """The database file and its WAL/SHM companions (``SCAN_DB_FILES`` for scan.db)."""
    name = path.name
    return (path, path.with_name(f"{name}-wal"), path.with_name(f"{name}-shm"))


def _apply_pragmas(conn: sqlite3.Connection, *, readonly: bool) -> None:
    for pragma in SCAN_DB_PRAGMAS:
        if readonly and "journal_mode" in pragma:
            continue
        conn.execute(pragma).fetchall()


def _user_version(conn: sqlite3.Connection) -> int:
    row = conn.execute("PRAGMA user_version").fetchone()
    return int(row[0])


def _is_empty(conn: sqlite3.Connection) -> bool:
    return bool(conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0] == 0)


def _connect(target: str, *, uri: bool = False) -> sqlite3.Connection:
    conn = sqlite3.connect(target, uri=uri, isolation_level=None, check_same_thread=True)
    conn.row_factory = sqlite3.Row
    return conn


def _open_readonly(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise ScanDbUnavailableError(
            f"no scan database at {path}; run 'whereismygb scan' first", code="missing"
        )
    try:
        conn = _connect(f"{path.absolute().as_uri()}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        raise ScanDbUnavailableError(f"cannot open {path}: {exc}", code="unreadable") from exc
    try:
        _apply_pragmas(conn, readonly=True)
        version = _user_version(conn)
    except sqlite3.Error as exc:
        conn.close()
        raise ScanDbUnavailableError(f"cannot read {path}: {exc}", code="unreadable") from exc
    if version != SCHEMA_VERSION:
        conn.close()
        raise ScanDbUnavailableError(
            f"{path} has schema version {version}, expected {SCHEMA_VERSION}; "
            "run 'whereismygb scan' to rebuild it",
            code="version",
        )
    return conn


def _needs_recreate(path: Path) -> bool:
    """True if an existing file at ``path`` is not a usable v1 scan.db."""
    if not path.exists():
        return False
    try:
        conn = sqlite3.connect(path, isolation_level=None)
    except sqlite3.Error:
        return True
    try:
        version = _user_version(conn)
        return version != SCHEMA_VERSION and not (version == 0 and _is_empty(conn))
    except sqlite3.DatabaseError:
        return True
    finally:
        conn.close()


def _delete_db_files(path: Path) -> None:
    for f in _db_files(path):
        try:
            f.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise ScanDbUnavailableError(
                f"cannot recreate {path}: {f.name} could not be removed ({exc})",
                code="recreate_failed",
            ) from exc


def open_scan_db(path: Path, readonly: bool = False) -> sqlite3.Connection:
    """Open scan.db at ``path`` and apply ``SCAN_DB_PRAGMAS``. Owner: store agent.

    Read-write (``readonly=False``):
        * Refuse UNC/device paths and mapped network drives
          (``core.lock.check_local_location``, ``UnsafeLocationError``).
        * Create the parent directory if needed (it must already be a self-owned dir from
          ``core.appdirs``).
        * If the file exists and ``PRAGMA user_version`` != ``SCHEMA_VERSION`` (or the file
          is not a database), delete exactly the database file and its ``-wal``/``-shm``
          companions (``SCAN_DB_FILES`` for scan.db), then recreate. The deletion happens
          only when the parent directory carries the ``.whereismygb-owned`` marker
          (``UnsafeLocationError(code="not_owned")`` otherwise, DESIGN §9.2). Empty
          database -> :func:`apply_schema`.
        * ``check_same_thread=True`` (each thread opens its own connection);
          ``isolation_level=None`` (explicit BEGIN/COMMIT).
    Read-only (``readonly=True``):
        * ``sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)``; skip ``journal_mode``.
        * Missing file or version mismatch ->
          :class:`whereismygb.core.errors.ScanDbUnavailableError` (never recreate).

    Returns a connection with ``row_factory = sqlite3.Row``.

    Raises:
        UnsafeLocationError: network location, or a stale database in a directory without
            the ownership marker (read-write only).
        ScanDbUnavailableError: read-only open failed, or a stale database could not be
            removed (``code="recreate_failed"``, e.g. another process has it open).
        sqlite3.Error: the database cannot be created or initialized.
    """
    if readonly:
        return _open_readonly(path)

    check_local_location(path.parent)
    path.parent.mkdir(parents=True, exist_ok=True)
    if _needs_recreate(path):
        # Deleting is only allowed inside self-owned directories (DESIGN §9.2).
        if not is_owned(path.parent):
            raise UnsafeLocationError(
                f"refusing to recreate {path}: {path.parent} has no {MARKER_NAME} marker",
                code="not_owned",
            )
        _log.info("recreating %s (schema version mismatch or not a database)", path)
        _delete_db_files(path)
    conn = _connect(str(path))
    try:
        _apply_pragmas(conn, readonly=False)
        if _user_version(conn) == 0 and _is_empty(conn):
            apply_schema(conn)
        elif _user_version(conn) != SCHEMA_VERSION:  # raced with another writer
            raise ScanDbUnavailableError(f"{path} changed while opening it", code="recreate_failed")
    except BaseException:
        conn.close()
        raise
    return conn
