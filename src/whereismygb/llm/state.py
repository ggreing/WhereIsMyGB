"""``state.db``: the advisory labeller's persistent results and consent records (DESIGN §5.4).

``state.db`` lives in the owned data folder (never in scan.db, whose ``finding`` rows the
labeller must not touch). Schema v1 is the DESIGN §5.4 DDL: ``llm_result`` (the result
cache), ``user_mark`` (created now, used by a later slice) and ``consent``. A database
with a newer ``user_version`` is refused (never downgraded); an empty one is created.

* :func:`cache_key`: ``sha256`` of the canonical JSON of the bucketed payload *as sent*
  plus backend, endpoint class, model, prompt and schema versions, privacy level, secret
  ``key_id`` and language (DESIGN §8.7).
* :class:`ResultCache`: results are reused for 30 days (``created_at``); a reason is
  stored as the model wrote it (masked for a masked request) and unmasked for display.
* :class:`ConsentStore`: one record per (provider, host, privacy level). A non-bundled
  backend refuses to send anything without the record for its exact host and level.

Writes are single short transactions from the labeller's worker thread (the scan writer
never touches this file).
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from whereismygb.core.appdirs import is_owned
from whereismygb.core.errors import UnsafeLocationError
from whereismygb.core.lock import check_local_location
from whereismygb.llm.contract import (
    PROMPT_VERSION,
    SCHEMA_VERSION,
    Classification,
    Confidence,
    Label,
    sanitize_reason,
)

__all__ = [
    "CACHE_MAX_AGE_S",
    "STATE_DB_NAME",
    "STATE_SCHEMA_VERSION",
    "CacheMeta",
    "CachedResult",
    "ConsentStore",
    "ResultCache",
    "StateDbError",
    "cache_key",
    "open_state_db",
]

STATE_DB_NAME = "state.db"
STATE_SCHEMA_VERSION = 1
#: Results older than this are classified again (DESIGN §8.7).
CACHE_MAX_AGE_S = 30 * 86_400

# DESIGN §5.4 v1, comments translated.
STATE_DB_DDL = """
CREATE TABLE llm_result (
  cache_key      TEXT PRIMARY KEY,
  label          TEXT NOT NULL,
  confidence     TEXT NOT NULL CHECK (confidence IN ('low','med','high')),
  reason         TEXT,              -- stored masked; unmasked by recomputation for display
  lang           TEXT NOT NULL,
  backend        TEXT NOT NULL, endpoint_class TEXT NOT NULL, model TEXT NOT NULL,
  prompt_version INTEGER NOT NULL, schema_version INTEGER NOT NULL,
  privacy_level  TEXT NOT NULL, key_id TEXT,
  tokens_in INTEGER, tokens_out INTEGER, cost_usd REAL,
  created_at     INTEGER NOT NULL
);
CREATE TABLE user_mark (
  path_key TEXT PRIMARY KEY, path TEXT NOT NULL,
  mark TEXT NOT NULL CHECK (mark IN ('keep','ignore')), created_at INTEGER NOT NULL
);
CREATE TABLE consent (                -- per endpoint
  provider TEXT NOT NULL, host TEXT NOT NULL, privacy_level TEXT NOT NULL,
  granted_at INTEGER NOT NULL, PRIMARY KEY (provider, host, privacy_level)
);
"""

_PRAGMAS = (
    "PRAGMA journal_mode=WAL",
    "PRAGMA synchronous=NORMAL",
    "PRAGMA busy_timeout=5000",
    "PRAGMA foreign_keys=ON",
)


class StateDbError(Exception):
    """state.db cannot be used (newer schema, damaged file)."""


def open_state_db(data_dir: Path) -> sqlite3.Connection:
    """Open (and create when new) ``<data_dir>/state.db``.

    Raises:
        UnsafeLocationError: ``data_dir`` is not an owned local folder.
        StateDbError: the database has another schema version or is not SQLite.
    """
    if not is_owned(data_dir):
        raise UnsafeLocationError(f"not an owned WhereIsMyGB folder: {data_dir}", code="not_owned")
    check_local_location(data_dir)
    path = data_dir / STATE_DB_NAME
    conn = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
    try:
        for p in _PRAGMAS:
            conn.execute(p)
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        empty = conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0] == 0
        if version == 0 and empty:
            conn.executescript(
                f"BEGIN;\n{STATE_DB_DDL}\nPRAGMA user_version={STATE_SCHEMA_VERSION};\nCOMMIT;"
            )
        elif version != STATE_SCHEMA_VERSION:
            raise StateDbError(
                f"{path} has schema version {version}, expected {STATE_SCHEMA_VERSION}"
            )
    except sqlite3.DatabaseError as exc:
        conn.close()
        raise StateDbError(f"{path} cannot be used: {exc}") from exc
    except BaseException:
        conn.close()
        raise
    return conn


# --- the cache ----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CacheMeta:
    """Everything besides the payload that decides whether a result can be reused."""

    backend: str
    endpoint_class: str
    model: str
    privacy_level: str
    key_id: str | None
    lang: str
    prompt_version: int = PROMPT_VERSION
    schema_version: int = SCHEMA_VERSION


def cache_key(payload: Mapping[str, Any], meta: CacheMeta) -> str:
    """See module docstring."""
    doc = {
        "payload": payload,
        "backend": meta.backend,
        "endpoint_class": meta.endpoint_class,
        "model": meta.model,
        "prompt_version": meta.prompt_version,
        "schema_version": meta.schema_version,
        "privacy_level": meta.privacy_level,
        "key_id": meta.key_id,
        "lang": meta.lang,
    }
    text = json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class CachedResult:
    classification: Classification
    created_at: int


class ResultCache:
    """Read / write ``llm_result`` (see module docstring)."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        *,
        max_age_s: int = CACHE_MAX_AGE_S,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._conn = conn
        self._max_age_s = max_age_s
        self._clock = clock

    def get(self, key: str) -> CachedResult | None:
        row = self._conn.execute(
            "SELECT label, confidence, reason, created_at FROM llm_result WHERE cache_key = ?",
            (key,),
        ).fetchone()
        if row is None:
            return None
        created = int(row[3])
        if self._clock() - created > self._max_age_s:
            return None
        try:
            label, conf = Label(row[0]), Confidence(row[1])
        except ValueError:
            return None
        return CachedResult(Classification(label, conf, sanitize_reason(row[2] or "")), created)

    def put(
        self,
        key: str,
        c: Classification,
        meta: CacheMeta,
        *,
        tokens_in: int | None = None,
        tokens_out: int | None = None,
        cost_usd: float | None = None,
    ) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO llm_result (cache_key, label, confidence, reason, lang, "
            "backend, endpoint_class, model, prompt_version, schema_version, privacy_level, "
            "key_id, tokens_in, tokens_out, cost_usd, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                key,
                c.label.value,
                c.confidence.value,
                c.reason,
                meta.lang,
                meta.backend,
                meta.endpoint_class,
                meta.model,
                meta.prompt_version,
                meta.schema_version,
                meta.privacy_level,
                meta.key_id,
                tokens_in,
                tokens_out,
                cost_usd,
                int(self._clock()),
            ),
        )

    def purge_expired(self) -> int:
        """Delete results older than the maximum age; returns how many."""
        cur = self._conn.execute(
            "DELETE FROM llm_result WHERE created_at < ?", (int(self._clock()) - self._max_age_s,)
        )
        return cur.rowcount


# --- consent ------------------------------------------------------------------------------


class ConsentStore:
    """Consent records per (provider, host, privacy level) (see module docstring)."""

    def __init__(self, conn: sqlite3.Connection, *, clock: Callable[[], float] = time.time):
        self._conn = conn
        self._clock = clock

    def has(self, provider: str, host: str, privacy_level: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM consent WHERE provider = ? AND host = ? AND privacy_level = ?",
            (provider, host.casefold(), privacy_level),
        ).fetchone()
        return row is not None

    def grant(self, provider: str, host: str, privacy_level: str) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO consent (provider, host, privacy_level, granted_at) "
            "VALUES (?, ?, ?, ?)",
            (provider, host.casefold(), privacy_level, int(self._clock())),
        )

    def revoke(self, provider: str, host: str | None = None) -> None:
        if host is None:
            self._conn.execute("DELETE FROM consent WHERE provider = ?", (provider,))
        else:
            self._conn.execute(
                "DELETE FROM consent WHERE provider = ? AND host = ?", (provider, host.casefold())
            )

    def records(self) -> list[tuple[str, str, str, int]]:
        rows = self._conn.execute(
            "SELECT provider, host, privacy_level, granted_at FROM consent ORDER BY 1, 2, 3"
        ).fetchall()
        return [(str(r[0]), str(r[1]), str(r[2]), int(r[3])) for r in rows]
