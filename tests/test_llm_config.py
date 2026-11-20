"""Prices and the cost guard, settings, and the Credential Manager key store (fake)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from whereismygb.core.appdirs import AppDirs, ensure_dirs
from whereismygb.core.errors import UnsafeLocationError
from whereismygb.llm import keystore
from whereismygb.llm.pricing import (
    DEFAULT_COST_CAP_USD,
    OVERRIDE_FILE,
    CostCapError,
    CostGuard,
    UnknownPriceError,
    load_price_table,
    resolve_price,
)
from whereismygb.llm.privacy import PrivacyLevel
from whereismygb.llm.settings import SETTINGS_FILE, AISettings, load_settings, save_settings


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    base = tmp_path / "data"
    ensure_dirs(AppDirs(data=base, cache=base / "cache", log=base / "logs"))
    return base


# --- prices ---------------------------------------------------------------------------------


def test_builtin_price_table() -> None:
    t = load_price_table()
    assert t.last_verified == "2026-11-20"
    assert t.default_model == "claude-opus-5-5"
    opus, sonnet, haiku = (
        t.get(m) for m in ("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5")
    )
    assert opus is not None and (opus.input_per_mtok, opus.output_per_mtok) == (4.0, 20.0)
    assert sonnet is not None and (sonnet.input_per_mtok, sonnet.output_per_mtok) == (2.0, 10.0)
    assert haiku is not None and (haiku.input_per_mtok, haiku.output_per_mtok) == (0.1, 0.5)
    assert opus.server_fallback and sonnet.server_fallback and not haiku.server_fallback
    assert t.selectable("anthropic") == ["claude-haiku-5-5", "claude-opus-5-5", "claude-sonnet-5-5"]
    assert opus.cost(1_000_000, 1_000_000) == pytest.approx(24.0)


def test_user_override_merges_and_bad_override_is_ignored(data_dir: Path) -> None:
    (data_dir / OVERRIDE_FILE).write_text(
        json.dumps(
            {
                "last_verified": "2026-12-01",
                "models": {
                    "gpt-x": {"provider": "openai", "input_per_mtok": 1, "output_per_mtok": 2}
                },
            }
        ),
        encoding="utf-8",
    )
    t = load_price_table(data_dir)
    assert t.get("gpt-x") is not None and t.get("claude-opus-5-5") is not None
    assert t.last_verified == "2026-12-01"
    (data_dir / OVERRIDE_FILE).write_text('{"models": {"m": {"input_per_mtok": -1}}}', "utf-8")
    t = load_price_table(data_dir)
    assert t.override_error is not None and t.get("m") is None


def test_unknown_price_needs_an_explicit_cap() -> None:
    t = load_price_table()
    with pytest.raises(UnknownPriceError):
        resolve_price(t, "mystery-model", explicit_cap=False)
    price, assumed = resolve_price(t, "mystery-model", explicit_cap=True)
    assert assumed and price.output_per_mtok == t.most_expensive().output_per_mtok
    price, assumed = resolve_price(t, "claude-haiku-5-5", explicit_cap=False)
    assert not assumed


def test_cost_guard_stops_before_the_cap() -> None:
    assert DEFAULT_COST_CAP_USD == 1.0
    g = CostGuard(1.0)
    g.check(0.6)
    g.add(0.5, 0.6)
    g.check(0.5)
    g.add(None, 0.4)  # no usage: the worst case is booked
    assert g.spent_usd == pytest.approx(0.9)
    with pytest.raises(CostCapError):
        g.check(0.2)
    assert CostGuard.estimate([0.1, 0.1]) > 0.2
    with pytest.raises(ValueError):
        CostGuard(0)


# --- settings -------------------------------------------------------------------------------


def test_settings_default_off_and_roundtrip(data_dir: Path) -> None:
    s = load_settings(data_dir)
    assert s == AISettings() and not s.enabled and s.provider == "bundled"
    custom = AISettings(
        enabled=True,
        provider="anthropic",
        model="claude-haiku-5-5",
        cost_cap_usd=2.5,
        cost_cap_explicit=True,
        privacy=PrivacyLevel.OFF,
    )
    save_settings(data_dir, custom)
    assert load_settings(data_dir) == custom
    assert "key" not in (data_dir / SETTINGS_FILE).read_text(encoding="utf-8").replace("_", "")


def test_settings_bad_fields_fall_back(data_dir: Path, tmp_path: Path) -> None:
    (data_dir / SETTINGS_FILE).write_text(
        json.dumps({"enabled": "yes", "provider": "skynet", "cost_cap_usd": -3, "privacy": "none"}),
        encoding="utf-8",
    )
    assert load_settings(data_dir) == AISettings()
    (data_dir / SETTINGS_FILE).write_text("{", encoding="utf-8")
    assert load_settings(data_dir) == AISettings()
    with pytest.raises(UnsafeLocationError):
        save_settings(tmp_path / "foreign", AISettings())


# --- key store (fake win32cred) ---------------------------------------------------------------


class _NotFound(Exception):
    winerror = 1168


class FakeCred:
    def __init__(self) -> None:
        self.store: dict[str, dict[str, Any]] = {}
        self.fail = False

    def CredWrite(self, cred: dict[str, Any], flags: int) -> None:  # noqa: N802 - pywin32 API
        if self.fail:
            raise RuntimeError("denied " + str(cred["CredentialBlob"]))
        blob = str(cred["CredentialBlob"]).encode("utf-16-le")
        self.store[cred["TargetName"]] = {**cred, "CredentialBlob": blob}

    def CredRead(self, target: str, typ: int, flags: int) -> dict[str, Any]:  # noqa: N802
        if self.fail:
            raise RuntimeError("denied")
        if target not in self.store:
            raise _NotFound()
        return self.store[target]

    def CredDelete(self, target: str, typ: int, flags: int) -> None:  # noqa: N802
        if target not in self.store:
            raise _NotFound()
        del self.store[target]


@pytest.fixture
def cred(monkeypatch: pytest.MonkeyPatch) -> FakeCred:
    fake = FakeCred()
    monkeypatch.setattr(keystore, "cred_api", fake)
    return fake


def test_keys_roundtrip_in_the_credential_manager(cred: FakeCred) -> None:
    assert keystore.get_key("anthropic") is None
    keystore.set_key("anthropic", "  sk-ant-test-123  ")
    assert keystore.get_key("anthropic") == "sk-ant-test-123"
    entry = cred.store["WhereIsMyGB/anthropic"]
    assert entry["Type"] == 1 and entry["Persist"] == 2 and entry["UserName"] == "whereismygb"
    assert keystore.has_key("anthropic")
    assert keystore.delete_key("anthropic") is True
    assert keystore.delete_key("anthropic") is False


def test_keys_are_validated_and_never_in_errors(cred: FakeCred) -> None:
    for bad in ("", "has space", "x" * 2000, "tab\there"):
        with pytest.raises(ValueError):
            keystore.set_key("anthropic", bad)
    with pytest.raises(ValueError):
        keystore.target_name("someone")
    cred.fail = True
    with pytest.raises(keystore.KeyStoreError) as info:
        keystore.set_key("anthropic", "sk-secret-value")
    assert "sk-secret-value" not in str(info.value)
    assert info.value.__cause__ is None and info.value.__suppress_context__
    with pytest.raises(keystore.KeyStoreError):
        keystore.get_key("anthropic")
