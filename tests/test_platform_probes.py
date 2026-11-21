r"""``platform.volume``, ``platform.media`` and ``platform.fileid``.

Windows tests touch only pytest's ``tmp_path`` on the C: volume (and the C: volume / its
physical disk for the media probe); they skip if %TEMP% is anywhere else. Non-Windows
fallbacks are exercised off Windows only.
"""

from __future__ import annotations

import os
import shutil
import struct
import sys
from pathlib import Path

import pytest

from whereismygb.core import paths
from whereismygb.core.attrs import (
    FILE_ATTRIBUTE_RECALL_ON_OPEN,
    IO_REPARSE_TAG_DEDUP,
    IO_REPARSE_TAG_PROJFS,
    IO_REPARSE_TAG_WOF,
    may_measure_alloc,
    merge_probe_attrs,
)
from whereismygb.core.models import DriveType, FsType, Media
from whereismygb.platform import fileid, media, volume

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows probe")
non_windows_only = pytest.mark.skipif(sys.platform == "win32", reason="non-Windows fallback")


@pytest.fixture
def base(tmp_path: Path) -> Path:
    """``tmp_path`` in canonical form; on Windows guaranteed to be on the C: volume."""
    if sys.platform == "win32" and not str(tmp_path).upper().startswith("C:\\"):
        pytest.skip("tmp_path is not on the C: volume")
    return Path(paths.canonical(tmp_path))


# --- volume ------------------------------------------------------------------------------------


@windows_only
def test_volume_probes_on_tmp_volume(base: Path) -> None:
    root = volume.volume_path_name(str(base))
    assert root == "C:\\"
    assert volume.volume_path_name(str(base).lower()) == "C:\\"
    guid = volume.volume_guid_for_root(root)
    assert guid is not None
    assert guid.startswith("\\\\?\\Volume{")
    assert guid.endswith("}\\")
    assert volume.volume_guid_for_root("C:") == guid
    info = volume.volume_info(root)
    assert info.fs_name
    assert info.fs_type is FsType.from_name(info.fs_name)
    assert info.cluster_size > 0
    assert info.cluster_size & (info.cluster_size - 1) == 0  # power of two
    assert info.serial is not None
    assert volume.drive_type(root) is DriveType.FIXED
    assert volume.drive_type("C:") is DriveType.FIXED
    dos = volume.query_dos_device("c:\\")
    assert dos is not None
    assert dos.startswith("\\Device\\")
    assert not volume.is_subst_drive("C:")
    free, total = volume.disk_free(str(base))
    assert 0 <= free <= total
    assert total > 0


@windows_only
def test_volume_path_name_long_path(base: Path) -> None:
    deep = str(base)
    while len(deep) <= 300:
        deep = paths.join(deep, "segment_abcdefghijklmnopqrstuvwxyz")
    os.makedirs(paths.to_extended(deep))  # noqa: PTH103
    assert volume.volume_path_name(deep) == "C:\\"


def test_non_drive_input() -> None:
    assert volume.query_dos_device("not a drive") is None
    assert volume.query_dos_device("") is None
    assert not volume.is_subst_drive("\\\\server\\share")


@windows_only
def test_drive_type_never_raises() -> None:
    assert isinstance(volume.drive_type("not a root"), DriveType)
    assert volume.volume_guid_for_root("not a root") is None


@windows_only
def test_volume_info_raises_oserror_for_bad_root() -> None:
    with pytest.raises(OSError):
        volume.volume_info("C:\\definitely-not-a-volume-root\\")


@non_windows_only
def test_volume_posix_fallbacks(base: Path) -> None:
    root = volume.volume_path_name(str(base))
    assert root.endswith("/")
    assert paths.is_same_or_ancestor(root.rstrip("/") or "/", str(base))
    assert volume.volume_guid_for_root(root) is None
    assert volume.volume_info(root).cluster_size > 0
    assert volume.drive_type(root) in (DriveType.FIXED, DriveType.REMOTE)
    assert volume.query_dos_device("C:") is None
    free, total = volume.disk_free(str(base))
    assert 0 <= free <= total


# --- media -------------------------------------------------------------------------------------


def test_detect_media_on_tmp_volume(base: Path) -> None:
    result = media.detect_media(str(base))
    assert isinstance(result, Media)
    assert result is not Media.REMOTE


@windows_only
def test_detect_media_unc_is_remote_without_io() -> None:
    # UNC input is classified before any I/O, so no network access happens here.
    assert media.detect_media("\\\\server.invalid\\share\\x") is Media.REMOTE
    assert media.detect_media("\\\\?\\UNC\\server.invalid\\share") is Media.REMOTE


def test_detect_media_never_raises(base: Path) -> None:
    assert isinstance(media.detect_media(str(base / "missing" / "deeper")), Media)


# --- fileid ------------------------------------------------------------------------------------


def test_hardlinks_share_identity_and_copies_do_not(base: Path) -> None:
    original = base / "original.bin"
    original.write_bytes(b"x" * 5000)
    link = base / "hardlink.bin"
    os.link(original, link)
    copy = base / "copy.bin"
    shutil.copyfile(original, copy)

    id_original = fileid.file_id(str(original))
    assert id_original is not None
    assert fileid.file_id(str(link)) == id_original
    assert fileid.file_id(str(copy)) not in (None, id_original)
    assert fileid.nlink(str(original)) == 2
    assert fileid.nlink(str(link)) == 2
    assert fileid.nlink(str(copy)) == 1

    identity = fileid.file_identity(str(original))
    assert identity == fileid.FileIdentity(id_original, 2)
    serial, sep, index = id_original.partition(":")
    assert sep == ":"
    assert len(serial) == 16
    assert len(index) == 32
    int(serial, 16)
    int(index, 16)


def test_identity_of_directory_and_missing(base: Path) -> None:
    d = base / "dir"
    d.mkdir()
    assert fileid.file_id(str(d)) is not None
    assert fileid.file_identity(str(base / "missing")) is None
    assert fileid.nlink(str(base / "missing")) is None
    assert fileid.compressed_size(str(base / "missing")) is None


@windows_only
def test_junction_has_own_identity(base: Path) -> None:
    import _winapi

    target = base / "Target"
    target.mkdir()
    junction = base / "Junction"
    _winapi.CreateJunction(str(target), str(junction))
    try:
        id_junction = fileid.file_id(str(junction))
        id_target = fileid.file_id(str(target))
        assert id_junction is not None
        assert id_target is not None
        assert id_junction != id_target
        # GetCompressedFileSizeW would follow the junction: refused.
        assert fileid.compressed_size(str(junction)) is None
    finally:
        os.rmdir(junction)  # noqa: PTH106
    assert target.is_dir()


@windows_only
def test_compressed_size_of_plain_file(base: Path) -> None:
    f = base / "plain.bin"
    f.write_bytes(b"y" * 10_000)
    assert fileid.compressed_size(str(f)) == 10_000
    long_dir = str(base)
    while len(long_dir) <= 300:
        long_dir = paths.join(long_dir, "segment_abcdefghijklmnopqrstuvwxyz")
    os.makedirs(paths.to_extended(long_dir))  # noqa: PTH103
    leaf = paths.join(long_dir, "leaf.bin")
    with open(paths.to_extended(leaf), "wb") as fh:  # noqa: PTH123
        fh.write(b"z" * 123)
    assert fileid.compressed_size(leaf) == 123
    assert fileid.file_id(leaf) is not None


@non_windows_only
def test_compressed_size_posix(base: Path) -> None:
    f = base / "plain.bin"
    f.write_bytes(b"y" * 10_000)
    size = fileid.compressed_size(str(f))
    assert size is None or size >= 0


# --- IOCTL buffer parsing (pure, every OS) ------------------------------------------------------


def _extents(*disks: int, count: int | None = None) -> bytes:
    n = len(disks) if count is None else count
    out = struct.pack("<I4x", n)
    for d in disks:
        out += struct.pack("<I4xqq", d, 1 << 20, 1 << 30)
    return out


def test_parse_disk_extents_layout() -> None:
    assert struct.calcsize("<I4xqq") == 24  # DISK_EXTENT with its alignment padding
    one = _extents(0)
    assert media._parse_disk_extents(one, len(one)) == [0]
    two = _extents(3, 1)
    assert media._parse_disk_extents(two, len(two)) == [3, 1]
    padded = two + b"\0" * 64  # the allocated buffer is larger than what was returned
    assert media._parse_disk_extents(padded, len(two)) == [3, 1]


def test_parse_disk_extents_rejects_truncated_buffers() -> None:
    claim_two = _extents(5, count=2) + b"\0" * 24  # zero bytes where extent #2 should be
    assert media._parse_disk_extents(claim_two, len(_extents(5, count=2))) is None
    assert media._parse_disk_extents(b"\x01\0\0", 3) is None
    assert media._parse_disk_extents(_extents(0), 2) is None
    assert media._parse_disk_extents(_extents(), 8) == []


def test_parse_seek_penalty() -> None:
    desc = struct.pack("<IIB3x", 12, 12, 1)
    assert media._parse_seek_penalty(desc, 12) is True
    assert media._parse_seek_penalty(struct.pack("<IIB3x", 12, 12, 0), 12) is False
    assert media._parse_seek_penalty(desc, 8) is None
    assert media._parse_seek_penalty(desc[:8], 12) is None


@windows_only
def test_c_volume_disk_extents_and_media(base: Path) -> None:
    # Only the C: volume and its physical disk are probed (machine-safety rule).
    disks = media._disk_numbers("\\\\.\\C:")
    assert disks, "IOCTL_VOLUME_GET_VOLUME_DISK_EXTENTS returned no extents for C:"
    expected = {Media.SSD, Media.HDD}
    if os.environ.get("GITHUB_ACTIONS") == "true":
        # Hosted runner VM disks answer neither seek-penalty query: UNKNOWN is correct there.
        expected.add(Media.UNKNOWN)
    assert media.detect_media(str(base)) in expected


# --- attribute merge (pure) ---------------------------------------------------------------------


def test_merge_probe_attrs_masks_ea_from_the_direct_query() -> None:
    ea = FILE_ATTRIBUTE_RECALL_ON_OPEN  # FILE_ATTRIBUTE_EA outside enumeration results
    assert merge_probe_attrs(0x10, 0x10 | ea) == 0x10
    assert merge_probe_attrs(None, 0x20 | ea) == 0x20
    assert merge_probe_attrs(0x10 | ea, 0x10) == 0x10 | ea  # trusted from the listing
    assert merge_probe_attrs(0x431, 0x31) == 0x431  # OneDrive root: reparse bit from listing
    assert merge_probe_attrs(None, None) is None


@pytest.mark.parametrize(
    ("attrs", "tag", "allowed"),
    [
        (0x20, 0, True),
        (0x820, 0, True),  # compressed
        (0x420, IO_REPARSE_TAG_WOF, True),
        (0x420, IO_REPARSE_TAG_DEDUP, True),
        (0x420, IO_REPARSE_TAG_PROJFS, False),
        (0x420, 0xC0000004, False),  # HSM
        (0x420, 0x80000021, False),  # legacy OneDrive
        (0x420, 0x9000701A, False),  # Cloud Files
        (0x420, 0xA000000C, False),  # symlink
        (0x420, 0, False),
        (0x400020, 0, False),  # placeholder
    ],
)
def test_may_measure_alloc(attrs: int, tag: int, allowed: bool) -> None:
    assert may_measure_alloc(attrs, tag) is allowed


# --- fileid never opens filter-owned entries (Windows, monkeypatched probes) -------------------


@windows_only
@pytest.mark.parametrize("tag", [IO_REPARSE_TAG_PROJFS, 0xC0000004, 0x80000006, 0x80000021])
def test_compressed_size_never_calls_the_api_for_other_tags(
    monkeypatch: pytest.MonkeyPatch, tag: int
) -> None:
    from whereismygb.platform import _win32 as w

    calls: list[str] = []
    monkeypatch.setattr(w, "probe_attributes", lambda _p: (0x420, tag))
    monkeypatch.setattr(
        w,
        "GetCompressedFileSizeW",
        lambda p, _h: calls.append(p) or 0,  # type: ignore[func-returns-value]
    )
    assert fileid.compressed_size("C:\\tiered.dat") is None
    assert calls == []


@windows_only
def test_compressed_size_measures_wof(monkeypatch: pytest.MonkeyPatch) -> None:
    from whereismygb.platform import _win32 as w

    calls: list[str] = []
    monkeypatch.setattr(w, "probe_attributes", lambda _p: (0x420, IO_REPARSE_TAG_WOF))
    monkeypatch.setattr(
        w,
        "GetCompressedFileSizeW",
        lambda p, _h: calls.append(p) or 8192,  # type: ignore[func-returns-value]
    )
    assert fileid.compressed_size("C:\\app.dll") == 8192
    assert len(calls) == 1


@windows_only
def test_identity_never_opens_sync_entries(monkeypatch: pytest.MonkeyPatch) -> None:
    from whereismygb.platform import _win32 as w

    opened: list[str] = []
    monkeypatch.setattr(w, "probe_attributes", lambda _p: (0x431, 0x9000701A))
    monkeypatch.setattr(w, "open_meta", lambda p: opened.append(p) or 0)  # type: ignore[func-returns-value]
    assert fileid.file_identity("C:\\Users\\someone\\OneDrive") is None
    assert opened == []


@windows_only
def test_probe_skips_direct_query_for_listed_placeholders(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from whereismygb.platform import _win32 as w

    direct: list[str] = []
    monkeypatch.setattr(w, "find_entry", lambda _p: ("x", 0x400420, 0x9000001A))
    monkeypatch.setattr(w, "file_attributes", lambda p: direct.append(p) or 0x20)  # type: ignore[func-returns-value]
    assert w.probe_attributes("C:\\placeholder") == (0x400420, 0x9000001A)
    assert direct == []
    monkeypatch.setattr(w, "find_entry", lambda _p: ("x", 0x10, 0))
    monkeypatch.setattr(w, "file_attributes", lambda _p: 0x10 | FILE_ATTRIBUTE_RECALL_ON_OPEN)
    assert w.probe_attributes("C:\\dir_with_ea") == (0x10, 0)


@windows_only
def test_entry_stat_reads_the_listing(base: Path) -> None:
    d = base / "plain"
    d.mkdir()
    st = fileid.entry_stat(paths.to_extended(str(d)))
    assert st.st_file_attributes & 0x10
    assert st.st_mtime_ns is not None
    assert abs(st.st_mtime_ns - d.stat().st_mtime_ns) < 10_000_000
    drive = fileid.entry_stat("C:\\")  # no listing entry: GetFileAttributesW + os.stat
    assert drive.st_file_attributes & 0x10
    with pytest.raises(FileNotFoundError):
        fileid.entry_stat(str(base / "missing"))
