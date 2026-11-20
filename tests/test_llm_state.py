"""state.db: the result cache and consent records (DESIGN §5.4, §8.7)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from whereismygb.core.appdirs import AppDirs, ensure_dirs
from whereismygb.core.errors import UnsafeLocationError
from whereismygb.llm.contract import Classification, Confidence, Label
from whereismygb.llm.state import (
    CACHE_MAX_AGE_S,
    STATE_DB_NAME,
    CacheMeta,
    ConsentStore,
    ResultCache,
    StateDbError,
    cache_key,
    open_state_db,
)

META = CacheMeta("anthropic", "remote", "claude-opus-5-5", "balanced", "kid", "ko")


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    base = tmp_path / "data"
    ensure_dirs(AppDirs(data=base, cache=base / "cache", log=base / "logs"))
    return base


def test_open_creates_schema_v1(data_dir: Path) -> None:
    conn = open_state_db(data_dir)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"llm_result", "user_mark", "consent"} <= tables
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
    finally:
        conn.close()
    open_state_db(data_dir).close()  # reopening is fine


def test_open_refuses_other_versions_and_foreign_dirs(tmp_path: Path, data_dir: Path) -> None:
    with pytest.raises(UnsafeLocationError):
        open_state_db(tmp_path / "foreign")
    c = sqlite3.connect(data_dir / STATE_DB_NAME)
    c.execute("CREATE TABLE x (a)")
    c.execute("PRAGMA user_version=7")
    c.commit()
    c.close()
    with pytest.raises(StateDbError, match="version 7"):
        open_state_db(data_dir)


def test_cache_key_depends_on_every_part() -> None:
    payload = {"path": "<D:1>", "size": "1-5GB"}
    base = cache_key(payload, META)
    assert cache_key(dict(reversed(list(payload.items()))), META) == base
    for change in (
        {"backend": "openai_compat"},
        {"endpoint_class": "loopback"},
        {"model": "claude-haiku-5-5"},
        {"privacy_level": "off"},
        {"key_id": "other"},
        {"lang": "en"},
        {"prompt_version": 99},
        {"schema_version": 99},
    ):
        import dataclasses

        assert cache_key(payload, dataclasses.replace(META, **change)) != base  # type: ignore[arg-type]
    assert cache_key({**payload, "size": "5-20GB"}, META) != base


def test_cache_put_get_and_expiry(data_dir: Path) -> None:
    now = [1_000_000.0]
    conn = open_state_db(data_dir)
    try:
        cache = ResultCache(conn, clock=lambda: now[0])
        c = Classification(Label.ML_MODEL_OR_DATASET, Confidence.MED, "weights <D:1a2b3c4d>")
        assert cache.get("k") is None
        cache.put("k", c, META, tokens_in=10, tokens_out=5, cost_usd=0.001)
        hit = cache.get("k")
        assert hit is not None and hit.classification == c
        now[0] += CACHE_MAX_AGE_S + 1
        assert cache.get("k") is None
        assert cache.purge_expired() == 1
        conn.execute(
            "INSERT INTO llm_result (cache_key, label, confidence, reason, lang, backend, "
            "endpoint_class, model, prompt_version, schema_version, privacy_level, created_at) "
            "VALUES ('bad', 'delete_everything', 'low', '', 'en', 'b', 'remote', 'm', 1, 1, "
            "'balanced', ?)",
            (int(now[0]),),
        )
        assert cache.get("bad") is None  # an unknown label in the file is never trusted
    finally:
        conn.close()


def test_consent_records(data_dir: Path) -> None:
    conn = open_state_db(data_dir)
    try:
        store = ConsentStore(conn, clock=lambda: 5.0)
        assert not store.has("anthropic", "api.anthropic.com", "balanced")
        store.grant("anthropic", "API.Anthropic.com", "balanced")
        assert store.has("anthropic", "api.anthropic.com", "balanced")
        assert not store.has("anthropic", "api.anthropic.com", "off")
        assert not store.has("openai_compat", "api.anthropic.com", "balanced")
        assert store.records() == [("anthropic", "api.anthropic.com", "balanced", 5)]
        store.revoke("anthropic")
        assert store.records() == []
    finally:
        conn.close()
