"""``scan.preflight.run_preflight`` (DESIGN §4.1). Only tmp_path roots are probed."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from storage_advisor.core import paths
from storage_advisor.core.attrs import (
    FILE_ATTRIBUTE_DIRECTORY,
    FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS,
    FILE_ATTRIBUTE_REPARSE_POINT,
    IO_REPARSE_TAG_CLOUD,
    IO_REPARSE_TAG_MOUNT_POINT,
)
from storage_advisor.core.errors import ExitCode, PreflightError, ScanRefusedError
from storage_advisor.core.models import DriveType, FsType, Media, Preflight, VolumeInfo
from storage_advisor.platform import fileid, media, volume, win_env
from storage_advisor.scan import preflight as pre_mod
from storage_advisor.scan.preflight import FALLBACK_CLUSTER_SIZE, run_preflight

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows-only behaviour")

DIR = FILE_ATTRIBUTE_DIRECTORY
REPARSE = FILE_ATTRIBUTE_REPARSE_POINT


def _codes(p: Preflight) -> set[str]:
    return {n.code for n in p.warnings}


@pytest.fixture
def root(tmp_path: Path) -> Path:
    d = tmp_path / "Scan Root 한글"
    d.mkdir()
    (d / "f.txt").write_bytes(b"x")
    return d


def test_real_tmp_root(root: Path) -> None:
    p = run_preflight(root)
    assert p.root_input == str(root)
    assert p.root == paths.canonical(root)
    assert p.root_key == paths.key_from_canonical(p.root)
    assert p.cluster_size > 0
    assert not p.is_remote
    assert p.media is not Media.REMOTE
    assert p.total_bytes >= p.free_bytes >= 0
    if sys.platform == "win32":
        assert p.volume_root is not None
        assert p.drive_type is DriveType.FIXED
        assert p.fs_type in (FsType.NTFS, FsType.REFS)
        assert p.volume_serial is not None
        assert p.elevated in (True, False)


def test_accepts_str_and_relative_style_input(root: Path) -> None:
    assert run_preflight(str(root)).root == run_preflight(root).root


def test_missing_root(tmp_path: Path) -> None:
    with pytest.raises(PreflightError) as ei:
        run_preflight(tmp_path / "nope")
    assert ei.value.code == "not_found"
    assert ei.value.exit_code is ExitCode.ERROR


def test_file_root(root: Path) -> None:
    with pytest.raises(PreflightError) as ei:
        run_preflight(root / "f.txt")
    assert ei.value.code == "not_a_directory"


@windows_only
def test_junction_root_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "jn"
    try:
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    except (ImportError, AttributeError, OSError) as exc:
        pytest.skip(f"cannot create a junction here: {exc}")
    try:
        with pytest.raises(PreflightError) as ei:
            run_preflight(link)
        assert ei.value.code == "root_is_reparse"
    finally:
        link.rmdir()


@pytest.mark.parametrize(
    ("attrs", "tag", "code"),
    [
        (DIR | REPARSE, IO_REPARSE_TAG_MOUNT_POINT, "root_is_reparse"),
        (DIR | REPARSE, 0x9000701A, None),
        (DIR | REPARSE | FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS, IO_REPARSE_TAG_CLOUD, None),
    ],
)
def test_root_classification(
    root: Path, monkeypatch: pytest.MonkeyPatch, attrs: int, tag: int, code: str | None
) -> None:
    monkeypatch.setattr(pre_mod, "_lstat_attrs", lambda _path: (attrs, tag))
    if code is not None:
        with pytest.raises(PreflightError) as ei:
            run_preflight(root)
        assert ei.value.code == code
        return
    p = run_preflight(root)
    expected = "root_cloud_tagged" if tag == 0x9000701A else "root_cloud_placeholder"
    assert expected in _codes(p)
    assert p.root_sync is (tag == 0x9000701A)


def test_probe_failures_become_warnings(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_a: object) -> object:
        raise OSError(31, "probe failed")

    monkeypatch.setattr(volume, "volume_path_name", fail)
    monkeypatch.setattr(volume, "volume_info", fail)
    monkeypatch.setattr(volume, "disk_free", fail)
    monkeypatch.setattr(win_env, "is_elevated", fail)
    monkeypatch.setattr(media, "detect_media", lambda _p: Media.UNKNOWN)
    p = run_preflight(root)
    assert p.volume_root is None and p.volume_guid is None
    assert p.fs_type is FsType.UNKNOWN
    assert p.cluster_size == FALLBACK_CLUSTER_SIZE
    assert p.free_bytes == p.total_bytes == 0
    assert p.elevated is None
    assert p.media is Media.UNKNOWN
    assert {
        "volume_path_failed",
        "volume_info_failed",
        "disk_free_failed",
        "elevation_unknown",
        "media_unknown",
    } <= _codes(p)


def test_zero_cluster_size_falls_back(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    info = VolumeInfo(fs_name="NTFS", fs_type=FsType.NTFS, serial=1, cluster_size=0)
    monkeypatch.setattr(volume, "volume_info", lambda _r: info)
    p = run_preflight(root)
    assert p.cluster_size == FALLBACK_CLUSTER_SIZE
    assert p.fs_type is FsType.NTFS
    assert "cluster_size_unknown" in _codes(p)


def test_remote_volume_type_marks_remote(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The volume reports DRIVE_REMOTE although the up-front input check let the root pass
    # (e.g. POSIX network mounts): preflight reports it and router.plan refuses it.
    monkeypatch.setattr(volume, "drive_type", lambda _r: DriveType.REMOTE)
    monkeypatch.setattr(pre_mod, "_refuse_remote_or_device", lambda *_a: None)
    p = run_preflight(root)
    assert p.is_remote
    assert p.media is Media.REMOTE


def _forbid_io(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Make every file system probe fail loudly; returns the GetDriveTypeW call log."""

    def boom(*args: object, **_kw: object) -> object:
        raise AssertionError(f"file system touched: {args!r}")

    for mod, name in (
        (paths, "canonical"),
        (paths, "expand_long_name"),
        (fileid, "entry_stat"),
        (os, "stat"),
        (volume, "volume_path_name"),
        (volume, "volume_info"),
        (volume, "disk_free"),
        (media, "detect_media"),
    ):
        monkeypatch.setattr(mod, name, boom)
    drive_calls: list[str] = []

    def drive_type(r: str) -> DriveType:
        drive_calls.append(r)
        return DriveType.REMOTE if r.casefold().startswith("z:") else DriveType.FIXED

    monkeypatch.setattr(volume, "drive_type", drive_type)
    return drive_calls


@windows_only
@pytest.mark.parametrize(
    "root_input",
    [
        "\\\\server.invalid\\share",
        "//server.invalid/share/dir",
        "\\\\?\\UNC\\server.invalid\\share",
        "\\\\.\\UNC\\server.invalid\\share",
        "\\\\wsl$\\Ubuntu\\home",
        "\\\\wsl.localhost\\Ubuntu",
    ],
)
def test_unc_root_is_refused_before_any_io(
    monkeypatch: pytest.MonkeyPatch, root_input: str
) -> None:
    drive_calls = _forbid_io(monkeypatch)
    with pytest.raises(ScanRefusedError) as ei:
        run_preflight(root_input)
    assert ei.value.code == "remote"
    assert ei.value.exit_code is ExitCode.REFUSED
    assert drive_calls == []


@windows_only
def test_mapped_network_drive_is_refused_before_any_io(monkeypatch: pytest.MonkeyPatch) -> None:
    drive_calls = _forbid_io(monkeypatch)
    with pytest.raises(ScanRefusedError) as ei:
        run_preflight("Z:\\data")
    assert ei.value.code == "remote"
    assert drive_calls == ["Z:\\"]


@windows_only
@pytest.mark.parametrize(
    "root_input", ["\\\\.\\C:", "\\\\?\\GLOBALROOT\\Device\\HarddiskVolume1\\x"]
)
def test_device_namespace_is_refused_before_any_io(
    monkeypatch: pytest.MonkeyPatch, root_input: str
) -> None:
    _forbid_io(monkeypatch)
    with pytest.raises(ScanRefusedError) as ei:
        run_preflight(root_input)
    assert ei.value.code == "device_path"


@windows_only
def test_root_resolving_to_unc_is_refused(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(paths, "canonical", lambda _p: "\\\\server.invalid\\share\\x")
    monkeypatch.setattr(volume, "volume_info", lambda _r: pytest.fail("volume probed"))
    with pytest.raises(ScanRefusedError) as ei:
        run_preflight(root)
    assert ei.value.code == "remote"


@windows_only
def test_cloud_placeholder_root_is_never_opened(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from storage_advisor.platform import _win32 as w

    placeholder = DIR | REPARSE | FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
    root_key = str(root).casefold()
    real_info = w.find_entry_info
    real_stat = os.stat
    opened: list[str] = []

    def is_root(p: object) -> bool:
        text = str(p).removeprefix("\\\\?\\").rstrip("\\")
        return text.casefold() == root_key

    def fake_info(p: str) -> tuple[str, int, int, int | None] | None:
        if is_root(p):
            return (root.name, placeholder, IO_REPARSE_TAG_CLOUD, 1_000_000_000)
        return real_info(p)

    def guard_stat(p: object, *a: object, **kw: object) -> os.stat_result:
        if is_root(p):
            opened.append(str(p))
            raise AssertionError("os.stat opened the placeholder root")
        return real_stat(p, *a, **kw)  # type: ignore[arg-type]

    def guard_open(p: str) -> int:
        if is_root(p):
            opened.append(p)
            raise AssertionError("CreateFileW opened the placeholder root")
        return real_open(p)

    real_open = w.open_meta
    monkeypatch.setattr(w, "find_entry_info", fake_info)
    monkeypatch.setattr(w, "open_meta", guard_open)
    monkeypatch.setattr(os, "stat", guard_stat)
    p = run_preflight(root)
    assert "root_cloud_placeholder" in _codes(p)
    assert not p.root_sync
    assert opened == []


@windows_only
def test_root_longer_than_max_path(tmp_path: Path) -> None:
    deep = paths.to_extended(str(tmp_path))
    for i in range(6):
        deep = paths.join(deep, f"{i}" + "d" * 50)
    Path(deep).mkdir(parents=True)
    display = paths.from_extended(deep)
    assert len(display) > 260
    try:
        p = run_preflight(display)
        assert p.root.casefold() == paths.canonical(display).casefold()
        assert len(p.root) > 260
    finally:
        import shutil

        shutil.rmtree(paths.to_extended(str(tmp_path / ("0" + "d" * 50))))


def test_bad_unicode_root_is_refused(tmp_path: Path) -> None:
    with pytest.raises(PreflightError) as ei:
        run_preflight(str(tmp_path / "bad\udc80name"))
    assert ei.value.code == "bad_name"


@windows_only
def test_subst_input_drive_is_reported(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def fake_subst(drive: str) -> bool:
        seen.append(drive)
        return True

    monkeypatch.setattr(volume, "is_subst_drive", fake_subst)
    p = run_preflight(root)
    assert p.is_subst
    assert seen == [str(root)[:2]]
    assert "subst_drive" in _codes(p)


def test_input_drive_parsing() -> None:
    assert pre_mod._input_drive("C:\\x") == "C:"
    assert pre_mod._input_drive("relative") is None
    assert pre_mod._input_drive("\\\\server\\share") is None
