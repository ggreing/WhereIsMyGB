"""Known-folder and registry probes used by the rule layer, against fakes only.

No test here reads the real registry: ``winreg`` is replaced by an in-memory fake.
"""

from __future__ import annotations

import sys
import uuid
from types import SimpleNamespace, TracebackType
from typing import Any

import pytest

from storage_advisor.platform import known_folders, win_env

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows registry API")

REG_SZ, REG_EXPAND_SZ, REG_DWORD = 1, 2, 4


class _Key:
    def __init__(self, path: str, tree: dict[str, Any]) -> None:
        self.path = path
        self.tree = tree

    def __enter__(self) -> _Key:
        return self

    def __exit__(
        self, t: type[BaseException] | None, e: BaseException | None, tb: TracebackType | None
    ) -> None:
        return None


def fake_winreg(tree: dict[str, Any]) -> SimpleNamespace:
    """``tree`` maps ``HIVE\\path`` to {"values": {name: (data, type)}, "subkeys": [...]}."""

    def open_key(root: object, sub: str, reserved: int = 0, access: int = 0) -> _Key:
        base = root.path if isinstance(root, _Key) else str(root)
        path = f"{base}\\{sub}"
        if path not in tree:
            raise OSError(2, "not found")
        return _Key(path, tree)

    def query(key: _Key, name: str) -> tuple[object, int]:
        values = tree[key.path].get("values", {})
        if name not in values:
            raise OSError(2, "no value")
        data, kind = values[name]
        return data, kind

    def enum_key(key: _Key, i: int) -> str:
        subs = tree[key.path].get("subkeys", [])
        if i >= len(subs):
            raise OSError(259, "no more")
        return str(subs[i])

    def enum_value(key: _Key, i: int) -> tuple[str, object, int]:
        items = list(tree[key.path].get("values", {}).items())
        if i >= len(items):
            raise OSError(259, "no more")
        name, (data, kind) = items[i]
        return name, data, kind

    return SimpleNamespace(
        HKEY_CURRENT_USER="HKCU",
        HKEY_LOCAL_MACHINE="HKLM",
        KEY_READ=0x20019,
        REG_SZ=REG_SZ,
        REG_EXPAND_SZ=REG_EXPAND_SZ,
        REG_DWORD=REG_DWORD,
        OpenKey=open_key,
        QueryValueEx=query,
        EnumKey=enum_key,
        EnumValue=enum_value,
        ExpandEnvironmentStrings=lambda s: s.replace("%USERPROFILE%", r"C:\Users\fake"),
        HKEYType=_Key,
    )


def test_user_environment_expands_and_strips(monkeypatch: pytest.MonkeyPatch) -> None:
    tree = {
        r"HKCU\Environment": {
            "values": {
                "TEMP": (r"%USERPROFILE%\AppData\Local\Temp", REG_EXPAND_SZ),
                "TMP": ("  ", REG_SZ),
                "ODD": (5, REG_DWORD),
            }
        }
    }
    monkeypatch.setattr(win_env, "winreg", fake_winreg(tree))
    assert win_env.user_environment("TEMP") == r"C:\Users\fake\AppData\Local\Temp"
    assert win_env.user_environment("TMP") == ""
    assert win_env.user_environment("ODD") is None
    assert win_env.user_environment("MISSING") is None


def test_registered_sync_roots(monkeypatch: pytest.MonkeyPatch) -> None:
    accounts = r"HKCU\Software\Microsoft\OneDrive\Accounts"
    manager = r"HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\SyncRootManager"
    tree = {
        accounts: {"subkeys": ["Personal", "Business1", "Broken"]},
        accounts + r"\Personal": {"values": {"UserFolder": (r"C:\Users\fake\OneDrive", REG_SZ)}},
        accounts + r"\Business1": {
            "values": {"UserFolder": (r"C:\Users\fake\OneDrive - Org", REG_SZ)}
        },
        accounts + r"\Broken": {"values": {}},
        manager: {"subkeys": ["Dropbox!S-1-5", "NoRoots"]},
        manager + r"\Dropbox!S-1-5\UserSyncRoots": {
            "values": {"S-1-5-21": (r"C:\Users\fake\Dropbox", REG_SZ), "x": (1, REG_DWORD)}
        },
        manager + r"\NoRoots": {},
    }
    monkeypatch.setattr(win_env, "winreg", fake_winreg(tree))
    assert win_env.registered_sync_roots() == [
        r"C:\Users\fake\OneDrive",
        r"C:\Users\fake\OneDrive - Org",
        r"C:\Users\fake\Dropbox",
    ]


def test_registered_sync_roots_without_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(win_env, "winreg", fake_winreg({}))
    assert win_env.registered_sync_roots() == []


def test_known_folder_ids_are_guids() -> None:
    for guid in known_folders.KNOWN_FOLDER_IDS.values():
        uuid.UUID(guid)
    assert known_folders.known_folder_path("NoSuchFolder") is None


def test_known_folder_lookup_failures_are_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    def lookup(guid: str) -> str | None:
        if guid == known_folders.KNOWN_FOLDER_IDS["Windows"]:
            raise OSError("boom")
        if guid == known_folders.KNOWN_FOLDER_IDS["Profile"]:
            return r"C:\Users\fake"
        return None

    monkeypatch.setattr(known_folders, "_lookup", lookup)
    assert known_folders.all_known_folders() == {"Profile": r"C:\Users\fake"}
