"""Every forbidden finding combination is rejected by scan.db (DESIGN §5.3, §12)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from storage_advisor.core.models import FindingRecord
from storage_advisor.rules.engine import InvariantError, validate_record
from storage_advisor.store.schema import apply_schema
from storage_advisor.store.writer import _FINDING_INSERT

GOOD = FindingRecord(
    scan_id=1,
    target_kind="dir",
    target_id=1,
    source="rule",
    rule_ids='["dev.pycache"]',
    risk="safe",
    action="trash",
    selectable=1,
    default_selected=1,
    sync_root=0,
    bulk_ok=1,
    reclaim_alloc=4096,
    shared_alloc=0,
)


@pytest.fixture
def conn() -> Iterator[sqlite3.Connection]:
    c = sqlite3.connect(":memory:", isolation_level=None)
    c.execute("PRAGMA foreign_keys=ON")
    apply_schema(c)
    c.execute(
        "INSERT INTO scan (id, scan_uid, root, root_key, started_at, status, strategy, media) "
        "VALUES (1, 'abc', 'C:\\x', 'c:\\x', 0, 'running', 's', 'ssd')"
    )
    yield c
    c.close()


FORBIDDEN = {
    "bad target kind": {"target_kind": "folder"},
    "bad source": {"source": "llm"},
    "bad risk": {"risk": "unknown"},
    "bad action": {"action": "delete"},
    "selectable without trash": {"action": "native_command", "default_selected": 0, "bulk_ok": 0},
    "default selected but not selectable": {"selectable": 0, "bulk_ok": 0},
    "default selected but likely safe": {"risk": "likely_safe"},
    "default selected unmatched": {"source": "unmatched", "risk": "review", "bulk_ok": 0},
    "default selected in sync root": {"sync_root": 1},
    "structural selectable": {
        "source": "structural",
        "risk": "never",
        "action": "explain_only",
        "default_selected": 0,
        "bulk_ok": 0,
    },
    "protected not never": {
        "source": "protected",
        "risk": "review",
        "selectable": 0,
        "action": "explain_only",
        "default_selected": 0,
        "bulk_ok": 0,
    },
    "protected trash": {
        "source": "protected",
        "risk": "never",
        "selectable": 0,
        "action": "trash",
        "default_selected": 0,
        "bulk_ok": 0,
    },
    "unmatched not review": {
        "source": "unmatched",
        "risk": "likely_safe",
        "default_selected": 0,
        "bulk_ok": 0,
    },
    "duplicate default": {"source": "duplicate", "risk": "review", "bulk_ok": 0},
    "sync root safe": {"sync_root": 1, "default_selected": 0},
    "bulk on unmatched": {"source": "unmatched", "risk": "review", "default_selected": 0},
    "selectable flag 2": {"selectable": 2},
    # schema v4 defence in depth
    "bulk but not selectable": {
        "selectable": 0,
        "default_selected": 0,
        "action": "native_command",
    },
    "never but selectable": {"risk": "never", "default_selected": 0, "bulk_ok": 0},
}


@pytest.mark.parametrize("name", sorted(FORBIDDEN))
def test_forbidden_combinations_raise_integrity_error(conn: sqlite3.Connection, name: str) -> None:
    rec = GOOD._replace(**FORBIDDEN[name])  # type: ignore[arg-type]
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(_FINDING_INSERT, rec)


@pytest.mark.parametrize("name", sorted(FORBIDDEN))
def test_engine_validator_agrees_with_the_schema(name: str) -> None:
    rec = GOOD._replace(**FORBIDDEN[name])  # type: ignore[arg-type]
    if name.startswith("bad ") or name == "selectable flag 2":
        return  # enum values come from the engine's own enums
    with pytest.raises(InvariantError):
        validate_record(rec)


def test_good_rows_and_uniqueness(conn: sqlite3.Connection) -> None:
    validate_record(GOOD)
    conn.execute(_FINDING_INSERT, GOOD)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(_FINDING_INSERT, GOOD)  # one finding per target
    conn.execute(_FINDING_INSERT, GOOD._replace(target_kind="file"))


IMMUTABLE = {
    "risk": "'review'",
    "selectable": "0",
    "default_selected": "0",
    "source": "'unmatched'",
    "bulk_ok": "0",
    "target_kind": "'file'",
    "target_id": "99",
    "action": "'explain_only'",
    "sync_root": "1",
    "block_reason": "'app_running'",
    "scan_id": "1",
    "rule_ids": "'[]'",
}


@pytest.mark.parametrize("column", sorted(IMMUTABLE))
def test_verdict_columns_are_immutable(conn: sqlite3.Connection, column: str) -> None:
    conn.execute(_FINDING_INSERT, GOOD)
    value = IMMUTABLE[column]
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        conn.execute(f"UPDATE finding SET {column} = {value}")  # noqa: S608


def test_sizes_may_still_change(conn: sqlite3.Connection) -> None:
    conn.execute(_FINDING_INSERT, GOOD)
    conn.execute("UPDATE finding SET reclaim_alloc = 1, shared_alloc = 2, dup_group_id = 3")
