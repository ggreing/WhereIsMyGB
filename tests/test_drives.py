"""The fixed-drive list and its probe timeout (ADR-0011). Every Win32 call is a fake: no
test enumerates or probes the machine's drives (``conftest`` makes the real API fail)."""

from __future__ import annotations

import sys
import threading
import types
from collections.abc import Callable
from pathlib import Path

import pytest

from fixtures.drive_db import write_tree
from fixtures.system import make_ctx
from fixtures.trees import TreeBuilder
from storage_advisor.core.models import DriveType, FsType, Media, VolumeInfo
from storage_advisor.platform import drives
from storage_advisor.platform.drives import (
    DriveApi,
    DriveInfo,
    DriveStatus,
    letter_roots,
    list_drives,
    probe_drive,
    scannable_drives,
)
from storage_advisor.platform.drives import system_api as real_system_api
from storage_advisor.session.drives import (
    current_drive_scans,
    drive_choices,
    drive_name,
    status_text,
)


def bit(*letters: str) -> int:
    return sum(1 << (ord(c) - ord("A")) for c in letters)


TYPES = {
    "A": DriveType.NO_ROOT_DIR,
    "C": DriveType.FIXED,
    "D": DriveType.FIXED,
    "E": DriveType.REMOVABLE,
    "G": DriveType.FIXED,
    "H": DriveType.FIXED,
    "I": DriveType.FIXED,
    "Z": DriveType.REMOTE,
}
INFO = {
    "C": VolumeInfo("NTFS", FsType.NTFS, 1, 4096, label="Windows"),
    "D": VolumeInfo("ReFS", FsType.REFS, 2, 4096, label=""),
    "G": VolumeInfo("FAT32", FsType.FAT32, 3, 4096, label="Google Drive"),
    "H": VolumeInfo("NTFS", FsType.NTFS, 1, 4096),
}


def fake_api(
    *,
    mask: int | None = None,
    volume_info: Callable[[str], VolumeInfo] | None = None,
    drive_type: Callable[[str], DriveType] | None = None,
    calls: list[str] | None = None,
) -> DriveApi:
    def info(root: str) -> VolumeInfo:
        if calls is not None:
            calls.append(root)
        letter = root[0]
        if letter not in INFO:
            raise OSError(21, "The device is not ready")
        return INFO[letter]

    def free(root: str) -> tuple[int, int]:
        if root[0] == "D":
            raise OSError(5, "denied")
        return 10, 100

    def dos_device(drive: str) -> str | None:
        if drive == "H:":
            return "\\??\\C:\\some\\folder"
        if drive == "J:":
            return None  # QueryDosDeviceW failed
        return "\\Device\\HarddiskVolume3"

    return DriveApi(
        logical_drives=lambda: bit(*TYPES) if mask is None else mask,
        drive_type=drive_type or (lambda root: TYPES.get(root[0], DriveType.UNKNOWN)),
        volume_info=volume_info or info,
        disk_free=free,
        dos_device=dos_device,
        media=lambda root: Media.SSD,
        system_drive=lambda: "c:",
    )


def probe(root: str, api: DriveApi) -> DriveInfo:
    got = probe_drive(root, api)
    assert got is not None
    return got


def test_letter_roots_make_no_per_letter_call() -> None:
    def boom(_root: str) -> DriveType:
        raise AssertionError("GetDriveTypeW on the caller thread")

    api = fake_api(drive_type=boom)
    assert letter_roots(api) == [f"{c}:\\" for c in sorted(TYPES)]
    assert letter_roots(fake_api(mask=0)) == []


def test_probe_drops_letters_that_are_not_fixed() -> None:
    api = fake_api()
    for letter in "AEZ":
        assert probe_drive(f"{letter}:\\", api) is None


def test_probe_results_and_reasons() -> None:
    api = fake_api()
    c = probe("C:\\", api)
    assert (c.status, c.label, c.fs_type, c.is_system, c.media) == (
        DriveStatus.OK,
        "Windows",
        FsType.NTFS,
        True,
        Media.SSD,
    )
    assert (c.total_bytes, c.free_bytes, c.used_bytes, c.scannable) == (100, 10, 90, True)
    d = probe("D:\\", api)
    assert d.scannable and d.total_bytes is None and d.used_bytes is None and not d.is_system
    g = probe("G:\\", api)
    assert (g.status, g.detail, g.media) == (DriveStatus.UNSUPPORTED_FS, "FAT32", Media.UNKNOWN)
    h = probe("H:\\", api)
    assert (h.status, h.detail) == (DriveStatus.SUBST, "\\??\\C:\\some\\folder")
    # SUBST cannot be ruled out: never offered (fail closed).
    j = probe(
        "J:\\", fake_api(volume_info=lambda r: INFO["C"], drive_type=lambda r: DriveType.FIXED)
    )
    assert (j.status, j.scannable) == (DriveStatus.UNAVAILABLE, False)
    i = probe("I:\\", api)
    assert (i.status, i.detail, i.scannable) == (
        DriveStatus.UNAVAILABLE,
        "The device is not ready",
        False,
    )


def test_list_drives_reports_every_fixed_drive() -> None:
    got = list_drives(fake_api(), timeout_s=5)
    assert [(d.letter, d.status) for d in got] == [
        ("C", DriveStatus.OK),
        ("D", DriveStatus.OK),
        ("G", DriveStatus.UNSUPPORTED_FS),
        ("H", DriveStatus.SUBST),
        ("I", DriveStatus.UNAVAILABLE),
    ]
    assert [d.letter for d in scannable_drives(got)] == ["C", "D"]


def test_a_hanging_drive_times_out_and_is_not_probed_twice() -> None:
    release = threading.Event()
    calls: list[str] = []

    def info(root: str) -> VolumeInfo:
        calls.append(root)
        if root[0] == "D":
            release.wait(10)
        return INFO.get(root[0], INFO["C"])

    api = fake_api(mask=bit("C", "D"), volume_info=info)
    try:
        first = list_drives(api, timeout_s=0.2)
        assert [(d.letter, d.status) for d in first] == [
            ("C", DriveStatus.OK),
            ("D", DriveStatus.TIMEOUT),
        ]
        second = list_drives(api, timeout_s=0.2)
        assert second[1].status is DriveStatus.TIMEOUT
        assert calls.count("D:\\") == 1  # the stuck probe was not started again
    finally:
        release.set()
    for t in threading.enumerate():
        if t.name == "stadv-drive-D":
            t.join(5)
    third = list_drives(api, timeout_s=5)
    assert third[1].status is DriveStatus.OK and calls.count("D:\\") == 2


def test_a_hanging_drive_type_query_is_bounded_by_the_deadline() -> None:
    """``GetDriveTypeW`` of a hung virtual drive runs inside the probe thread: the list
    still comes back within the timeout, with that letter reported as ``timeout``."""
    import time

    release = threading.Event()

    def drive_type(root: str) -> DriveType:
        if root[0] == "V":
            release.wait(10)
        return TYPES.get(root[0], DriveType.FIXED)

    api = fake_api(mask=bit("C", "E", "V"), drive_type=drive_type)
    try:
        start = time.monotonic()
        got = list_drives(api, timeout_s=0.3)
        assert time.monotonic() - start < 3
        assert [(d.letter, d.status) for d in got] == [
            ("C", DriveStatus.OK),
            ("V", DriveStatus.TIMEOUT),  # E: (removable) is dropped
        ]
    finally:
        release.set()
    for t in threading.enumerate():
        if t.name == "stadv-drive-V":
            t.join(5)


def test_a_crashing_probe_is_reported_unavailable() -> None:
    def boom(_root: str) -> VolumeInfo:
        raise RuntimeError("driver bug")

    (only,) = list_drives(fake_api(mask=bit("C"), volume_info=boom), timeout_s=5)
    assert only.status is DriveStatus.UNAVAILABLE and "driver bug" in only.detail


def test_without_an_api_non_windows_lists_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(drives, "sys", types.SimpleNamespace(platform="linux"))
    assert list_drives() == []


def test_without_an_api_windows_uses_the_system_api(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(drives, "sys", types.SimpleNamespace(platform="win32"))
    monkeypatch.setattr(drives, "system_api", lambda: fake_api(mask=bit("C")))
    assert [d.letter for d in list_drives(timeout_s=5)] == ["C"]


def test_system_api_is_built_without_calling_anything(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SYSTEMDRIVE", "C:")
    api = real_system_api()  # constructing it calls nothing
    assert api.system_drive() == "C:"
    # Every real call goes through the module's _sys_* functions, which the suite makes
    # fail: a test cannot reach the machine's drives even through an api built this way.
    for call in (
        api.logical_drives,
        lambda: api.drive_type("C:\\"),
        lambda: api.volume_info("C:\\"),
        lambda: api.disk_free("C:\\"),
        lambda: api.dos_device("C:"),
        lambda: api.media("C:\\"),
    ):
        with pytest.raises(AssertionError, match="fake DriveApi"):
            call()
    if sys.platform == "win32":
        from storage_advisor.platform import _win32

        with pytest.raises(AssertionError, match="fake DriveApi"):
            _win32.GetLogicalDrives()
    monkeypatch.setenv("SYSTEMDRIVE", " ")
    assert api.system_drive() is None


# --- session.drives ---------------------------------------------------------------------------


def test_drive_texts() -> None:
    c = DriveInfo("C:\\", "C", DriveStatus.OK, label="Windows")
    d = DriveInfo("D:\\", "D", DriveStatus.OK)
    assert drive_name(c, "en") == "Windows (C:)"
    assert drive_name(d, "ko") == "로컬 디스크 (D:)"
    g = DriveInfo("G:\\", "G", DriveStatus.UNSUPPORTED_FS, fs_name="FAT32")
    assert "FAT32" in status_text(g, "en")
    i = DriveInfo("I:\\", "I", DriveStatus.UNAVAILABLE, detail="locked")
    assert "locked" in status_text(i, "ko")
    assert status_text(d, "en") == "Can be scanned"
    t = DriveInfo("T:\\", "T", DriveStatus.TIMEOUT)
    assert "in time" in status_text(t, "en")


def test_drive_choices_with_last_scans(tmp_path: Path) -> None:
    db = tmp_path / "scan.db"
    b = TreeBuilder("C:\\")
    b.f("x.bin")
    row = write_tree(db, b.build(), make_ctx(r"C:\Users\alice", scan_root="C:\\"), [])
    choices = drive_choices("en", api=fake_api(), timeout_s=5, db_path=db)
    assert [c.name for c in choices][:2] == ["Windows (C:)", "Local Disk (D:)"]
    assert choices[0].last_scan is not None and choices[0].last_scan.scan_uid == row.scan_uid
    assert choices[1].last_scan is None and choices[0].scannable
    assert not choices[2].scannable
    plain = drive_choices(
        "en", lister=lambda api, timeout_s: [DriveInfo("C:\\", "C", DriveStatus.OK)]
    )
    assert [c.status for c in plain] == ["Can be scanned"]
    assert current_drive_scans(tmp_path / "missing" / "scan.db", ["C:\\"]) == {}


def test_current_drive_scans_survives_a_broken_database(tmp_path: Path) -> None:
    bad = tmp_path / "scan.db"
    bad.write_bytes(b"not a database")
    assert current_drive_scans(bad, ["C:\\"]) == {}
