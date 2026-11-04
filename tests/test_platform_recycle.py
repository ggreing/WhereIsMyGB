r"""``platform.recycle`` (registry mocked), ``platform.processes`` and the new
``platform.fileid`` helpers used by the clean executor. Read-only; tmp_path only."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from storage_advisor.core import paths
from storage_advisor.core.attrs import FILE_ATTRIBUTE_DIRECTORY, is_directory
from storage_advisor.platform import fileid, processes, recycle
from storage_advisor.platform.recycle import (
    BITBUCKET_KEY,
    HKCU,
    HKLM,
    POLICY_KEY,
    STORAGE_SENSE_KEY,
    STORAGE_SENSE_POLICY_KEY,
    BinSettings,
    StorageSense,
)

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows probe")
GUID = "{11111111-2222-3333-4444-555555555555}"
VOLUME = f"\\\\?\\Volume{GUID}\\"


@pytest.fixture
def registry(monkeypatch: pytest.MonkeyPatch) -> dict[tuple[str, str, str], object]:
    values: dict[tuple[str, str, str], object] = {}
    monkeypatch.setattr(
        recycle, "registry_reader", lambda hive, sub, name: values.get((hive, sub, name))
    )
    return values


def test_guid_of_volume() -> None:
    assert recycle.guid_of_volume(VOLUME) == GUID
    assert recycle.guid_of_volume("C:\\") is None
    assert recycle.guid_of_volume("{unterminated") is None


def test_bin_settings(registry: dict[tuple[str, str, str], object]) -> None:
    sub = BITBUCKET_KEY + "\\" + GUID
    assert recycle.bin_settings(VOLUME) == BinSettings(None, None)
    assert recycle.bin_settings("C:\\") == BinSettings(None, None)
    registry[(HKCU, sub, "MaxCapacity")] = 49702
    registry[(HKCU, sub, "NukeOnDelete")] = 0
    assert recycle.bin_settings(VOLUME) == BinSettings(49702, False)
    registry[(HKCU, sub, "NukeOnDelete")] = 1
    assert recycle.bin_settings(VOLUME) == BinSettings(49702, True)


@pytest.mark.parametrize("bad", ["1", b"", True, 1.0, ["1"]])
@pytest.mark.parametrize("name", ["MaxCapacity", "NukeOnDelete"])
def test_bin_settings_of_the_wrong_type_are_unknown(
    registry: dict[tuple[str, str, str], object], name: str, bad: object
) -> None:
    registry[(HKCU, BITBUCKET_KEY + "\\" + GUID, name)] = bad
    with pytest.raises(ValueError, match="not an integer"):
        recycle.bin_settings(VOLUME)


def test_policies(registry: dict[tuple[str, str, str], object]) -> None:
    assert recycle.no_recycle_files() is False and recycle.recycle_bin_size_policy() is None
    registry[(HKCU, POLICY_KEY, "NoRecycleFiles")] = 0
    assert recycle.no_recycle_files() is False
    registry[(HKLM, POLICY_KEY, "NoRecycleFiles")] = 1
    assert recycle.no_recycle_files() is True
    registry[(HKLM, POLICY_KEY, "RecycleBinSize")] = 7
    assert recycle.recycle_bin_size_policy() == 7
    registry[(HKCU, POLICY_KEY, "RecycleBinSize")] = 9
    assert recycle.recycle_bin_size_policy() == 7  # the smaller of HKCU and HKLM
    registry[(HKCU, POLICY_KEY, "RecycleBinSize")] = 3
    assert recycle.recycle_bin_size_policy() == 3


@pytest.mark.parametrize("name", ["NoRecycleFiles", "RecycleBinSize"])
@pytest.mark.parametrize("hive", [HKCU, HKLM])
def test_policies_of_the_wrong_type_are_unknown(
    registry: dict[tuple[str, str, str], object], name: str, hive: str
) -> None:
    registry[(hive, POLICY_KEY, name)] = "1"  # REG_SZ
    probe = (
        recycle.no_recycle_files if name == "NoRecycleFiles" else recycle.recycle_bin_size_policy
    )
    with pytest.raises(ValueError, match="not an integer"):
        probe()


def test_storage_sense(registry: dict[tuple[str, str, str], object]) -> None:
    assert recycle.storage_sense() == StorageSense(None, None)
    assert recycle.storage_sense().recoverable_days is None
    registry[(HKCU, STORAGE_SENSE_KEY, "01")] = 1
    registry[(HKCU, STORAGE_SENSE_KEY, "08")] = 30
    assert recycle.storage_sense() == StorageSense(True, 30)
    assert recycle.storage_sense().recoverable_days == 30
    registry[(HKCU, STORAGE_SENSE_KEY, "08")] = 0
    assert recycle.storage_sense().recoverable_days is None  # never empties the bin
    registry[(HKCU, STORAGE_SENSE_KEY, "01")] = 0
    registry[(HKCU, STORAGE_SENSE_KEY, "08")] = 30
    assert recycle.storage_sense().enabled is False
    assert recycle.storage_sense().recoverable_days is None


def test_storage_sense_machine_policy_overrides(
    registry: dict[tuple[str, str, str], object],
) -> None:
    registry[(HKCU, STORAGE_SENSE_KEY, "01")] = 0
    registry[(HKCU, STORAGE_SENSE_KEY, "08")] = 60
    registry[(HKLM, STORAGE_SENSE_POLICY_KEY, "ConfigStorageSenseGlobal")] = 1
    assert recycle.storage_sense() == StorageSense(True, 60)
    registry[(HKLM, STORAGE_SENSE_POLICY_KEY, "ConfigStorageSenseRecycleBinCleanupThreshold")] = 1
    assert recycle.storage_sense().recoverable_days == 1
    registry[(HKLM, STORAGE_SENSE_POLICY_KEY, "ConfigStorageSenseGlobal")] = 0
    registry[(HKCU, STORAGE_SENSE_KEY, "01")] = 1
    assert recycle.storage_sense().enabled is False
    registry[(HKLM, STORAGE_SENSE_POLICY_KEY, "ConfigStorageSenseGlobal")] = "x"  # ignored
    assert recycle.storage_sense().enabled is True


@windows_only
def test_registry_reader_is_read_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """The default reader opens keys with KEY_READ; here OpenKey is a fake."""
    import winreg

    seen: list[int] = []

    class Key:
        def __enter__(self) -> Key:
            return self

        def __exit__(self, *_a: object) -> None:
            return None

    def open_key(hive: object, sub: str, reserved: int, access: int) -> Key:
        seen.append(access)
        if sub == "missing":
            raise FileNotFoundError(sub)
        return Key()

    monkeypatch.setattr(winreg, "OpenKey", open_key)
    monkeypatch.setattr(winreg, "QueryValueEx", lambda key, name: (42, winreg.REG_DWORD))
    assert recycle._read_registry(HKCU, "x", "v") == 42
    assert recycle._read_registry(HKLM, "missing", "v") is None
    assert seen == [winreg.KEY_READ, winreg.KEY_READ]


@windows_only
def test_bin_usage_and_sid() -> None:
    assert recycle.bin_usage("C:\\") is not None  # SHQueryRecycleBinW: read-only query
    assert recycle.bin_usage("Q:\\no\\such\\volume") is None
    sid = recycle.current_user_sid()
    assert sid is not None and sid.startswith("S-1-")


@windows_only
def test_running_executables() -> None:
    names = processes.running_executables()
    assert names[Path(sys.executable).name.casefold()] >= 1


@windows_only
def test_entry_info_list_and_lock(tmp_path: Path) -> None:
    base = Path(paths.canonical(tmp_path))
    d = base / "d"
    d.mkdir()
    f = d / "f.txt"
    f.write_bytes(b"12345")
    info = fileid.entry_info(str(f))
    assert info is not None and info.name == "f.txt" and info.size == 5 and info.mtime_ns > 0
    dinfo = fileid.entry_info(str(d))
    assert dinfo is not None and is_directory(dinfo.attrs)
    assert fileid.entry_info(str(d / "missing")) is None
    assert fileid.entry_info(str(d / "*.txt")) is None  # wildcards are never expanded
    assert fileid.entry_info("C:\\") is None  # drive roots have no listing entry
    listed = fileid.list_entries(str(d))
    assert [(e.name, e.size) for e in listed] == [("f.txt", 5)]
    assert not listed[0].attrs & FILE_ATTRIBUTE_DIRECTORY
    with pytest.raises(OSError):
        fileid.list_entries(str(d / "missing"))
    assert fileid.is_locked(str(f)) is False
    assert fileid.is_locked(str(d / "missing")) is True
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    k32.CreateFileW.restype = wintypes.HANDLE
    h = k32.CreateFileW(str(f), 0x80000000, 0x1 | 0x2, None, 3, 0, None)  # no FILE_SHARE_DELETE
    try:
        assert fileid.is_locked(str(f)) is True
    finally:
        k32.CloseHandle(h)
    assert fileid.is_locked(str(f)) is False


@pytest.mark.skipif(sys.platform == "win32", reason="non-Windows fallback")
def test_posix_fallbacks(tmp_path: Path) -> None:  # pragma: no cover - POSIX CI only
    assert recycle.bin_usage("/") is None and recycle.current_user_sid() is None
    assert processes.running_executables() == {}
    (tmp_path / "f").write_text("x")
    assert fileid.entry_info(str(tmp_path / "f")) is not None
    assert fileid.is_locked(str(tmp_path / "f")) is False
