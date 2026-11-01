"""Tests for the read-only Windows environment probes."""

from __future__ import annotations

import sys

import pytest

from storage_advisor.platform import win_env

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows-only probe")
non_windows_only = pytest.mark.skipif(sys.platform == "win32", reason="non-Windows fallback")


def test_is_elevated_returns_bool() -> None:
    assert isinstance(win_env.is_elevated(), bool)


def test_long_paths_enabled_returns_bool_or_none() -> None:
    assert win_env.long_paths_enabled() in (True, False, None)


@non_windows_only
def test_fallbacks_off_windows() -> None:
    assert win_env.is_elevated() is False
    assert win_env.long_paths_enabled() is None


@windows_only
def test_is_elevated_is_stable_across_calls() -> None:
    assert win_env.is_elevated() == win_env.is_elevated()


@windows_only
def test_long_paths_missing_value_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    import winreg

    def raise_missing(*_args: object, **_kwargs: object) -> object:
        raise FileNotFoundError("value not found")

    monkeypatch.setattr(winreg, "QueryValueEx", raise_missing)
    assert win_env.long_paths_enabled() is None


@windows_only
@pytest.mark.parametrize(
    ("raw", "expected"),
    [((1, 4), True), ((0, 4), False), (("1", 1), None)],  # 4 == REG_DWORD, 1 == REG_SZ
)
def test_long_paths_value_interpretation(
    monkeypatch: pytest.MonkeyPatch, raw: tuple[object, int], expected: bool | None
) -> None:
    import winreg

    monkeypatch.setattr(winreg, "QueryValueEx", lambda *_args: raw)
    assert win_env.long_paths_enabled() is expected


@windows_only
def test_registry_is_opened_read_only(monkeypatch: pytest.MonkeyPatch) -> None:
    import winreg

    seen: list[int] = []
    real_open = winreg.OpenKey

    def spy(key: object, sub_key: str, reserved: int = 0, access: int = winreg.KEY_READ) -> object:
        seen.append(access)
        return real_open(key, sub_key, reserved, access)  # type: ignore[arg-type]

    monkeypatch.setattr(winreg, "OpenKey", spy)
    win_env.long_paths_enabled()
    assert seen == [winreg.KEY_READ]
