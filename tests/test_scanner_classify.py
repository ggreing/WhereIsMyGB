"""Scanner classification paths driven by fake attributes (DESIGN §4.2, §4.4).

Real cloud placeholders, WOF files and sync roots cannot be created in a test, so the
tree is made of ordinary files and directories under ``tmp_path`` and the scanner's
attribute extractor (``scanner.entry_attrs``) is swapped for one that returns fake
``(attrs, reparse_tag)`` pairs by entry name. ``platform.fileid.compressed_size`` is
replaced by a spy, so no real platform call is made for the fake entries.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from pathlib import Path

import pytest

from storage_advisor.core import paths
from storage_advisor.core.attrs import (
    FILE_ATTRIBUTE_ARCHIVE,
    FILE_ATTRIBUTE_COMPRESSED,
    FILE_ATTRIBUTE_DIRECTORY,
    FILE_ATTRIBUTE_OFFLINE,
    FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS,
    FILE_ATTRIBUTE_RECALL_ON_OPEN,
    FILE_ATTRIBUTE_REPARSE_POINT,
    FILE_ATTRIBUTE_SPARSE_FILE,
    FILE_ATTRIBUTE_UNPINNED,
    IO_REPARSE_TAG_APPEXECLINK,
    IO_REPARSE_TAG_CLOUD,
    IO_REPARSE_TAG_DEDUP,
    IO_REPARSE_TAG_MOUNT_POINT,
    IO_REPARSE_TAG_PROJFS,
    IO_REPARSE_TAG_SYMLINK,
    IO_REPARSE_TAG_WOF,
)
from storage_advisor.core.models import (
    DirFlags,
    DirRecord,
    FileFlags,
    FileRecord,
    FsType,
    ScanContext,
    ScanError,
    ScanPlan,
    ScanStats,
    ScanStrategy,
)
from storage_advisor.core.sizes import estimate_alloc
from storage_advisor.platform import fileid
from storage_advisor.scan import scanner as scanner_mod
from storage_advisor.scan.scanner import ScandirScanner

CLUSTER = 4096
BASE_ID = 1

DIR = FILE_ATTRIBUTE_DIRECTORY
REPARSE = FILE_ATTRIBUTE_REPARSE_POINT
ONEDRIVE_TAG = 0x9000701A  # measured on the OneDrive root (Cloud Files family)

AttrMap = dict[str, tuple[int, int]]


class Sink:
    def __init__(self) -> None:
        self.cancel_event = threading.Event()
        self.dirs: list[DirRecord] = []
        self.files: list[FileRecord] = []
        self.errors: list[ScanError] = []

    def put_dirs(self, records: list[DirRecord]) -> None:
        self.dirs.extend(records)

    def put_files(self, records: list[FileRecord]) -> None:
        self.files.extend(records)

    def put_errors(self, errors: list[ScanError]) -> None:
        self.errors.extend(errors)

    def dir_named(self, name: str) -> DirRecord:
        matches = [d for d in self.dirs if os.path.basename(d.path) == name]  # noqa: PTH119
        assert len(matches) == 1, [d.path for d in self.dirs]
        return matches[0]

    def file_named(self, name: str) -> FileRecord:
        matches = [f for f in self.files if f.name == name]
        assert len(matches) == 1, [f.name for f in self.files]
        return matches[0]


def _write(path: Path, size: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"z" * size)


@pytest.fixture
def spy_exact(monkeypatch: pytest.MonkeyPatch) -> Callable[[dict[str, int | None]], list[str]]:
    """Replace ``fileid.compressed_size`` by a name-keyed fake; returns the call log."""

    def install(values: dict[str, int | None]) -> list[str]:
        calls: list[str] = []

        def fake(path: str) -> int | None:
            name = os.path.basename(path)  # noqa: PTH119
            calls.append(name)
            return values.get(name)

        monkeypatch.setattr(fileid, "compressed_size", fake)
        return calls

    return install


def _scan(
    root: Path,
    fake: AttrMap,
    monkeypatch: pytest.MonkeyPatch,
    *,
    fs_type: FsType = FsType.NTFS,
    workers: int = 1,
    descend_sync_dirs: bool = False,
) -> tuple[Sink, ScanStats]:
    """Scan ``root`` with fake attributes for the names in ``fake`` (others are real)."""
    real = scanner_mod.entry_attrs

    def attrs_of(st: os.stat_result, name: str) -> tuple[int, int]:
        if name in fake:
            return fake[name]
        return real(st, name)

    monkeypatch.setattr(scanner_mod, "entry_attrs", attrs_of)
    canon = paths.canonical(root)
    ctx = ScanContext(
        scan_id=1,
        scan_uid="f" * 32,
        root=canon,
        root_key=paths.key_from_canonical(canon),
        dir_id_base=BASE_ID,
        started_at=0,
    )
    strategy = ScanStrategy.SCANDIR_PARALLEL if workers > 1 else ScanStrategy.SCANDIR_SEQUENTIAL
    sink = Sink()
    stats = ScandirScanner(cluster_size=CLUSTER, fs_type=fs_type).scan(
        ctx,
        ScanPlan(strategy=strategy, workers=workers, descend_sync_dirs=descend_sync_dirs),
        sink,
        threading.Event(),
    )
    return sink, stats


# --- cloud placeholders ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "recall",
    [FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS, FILE_ATTRIBUTE_RECALL_ON_OPEN, FILE_ATTRIBUTE_OFFLINE],
)
def test_cloud_file_is_sized_but_not_allocated(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    spy_exact: Callable[[dict[str, int | None]], list[str]],
    recall: int,
) -> None:
    root = tmp_path / "r"
    _write(root / "cloud.docx", 9000)
    _write(root / "local.txt", 9000)
    calls = spy_exact({})
    attrs = FILE_ATTRIBUTE_ARCHIVE | REPARSE | FILE_ATTRIBUTE_UNPINNED | recall
    sink, stats = _scan(root, {"cloud.docx": (attrs, IO_REPARSE_TAG_CLOUD)}, monkeypatch)

    cloud = sink.file_named("cloud.docx")
    assert cloud.size == 9000
    assert cloud.alloc_est == 0
    assert cloud.flags & FileFlags.CLOUD
    assert not cloud.flags & FileFlags.REPARSE
    assert cloud.attrs == attrs
    assert calls == [], "placeholders are never handed to platform probes"
    assert stats.cloud_bytes == 9000
    assert stats.logical_bytes == 18_000
    assert stats.alloc_bytes == sink.file_named("local.txt").alloc_est
    assert stats.reparse_skipped == 0


def test_cloud_dir_is_a_leaf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "r"
    _write(root / "online" / "inside.bin", 100)
    attrs = DIR | REPARSE | FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
    sink, stats = _scan(root, {"online": (attrs, IO_REPARSE_TAG_CLOUD)}, monkeypatch)

    rec = sink.dir_named("online")
    assert rec.flags & DirFlags.CLOUD
    assert not rec.flags & DirFlags.REPARSE
    assert rec.parent_id == BASE_ID
    assert sink.files == [], "a cloud-only folder is never listed"
    assert stats.dirs == 2
    assert stats.reparse_skipped == 0


# --- sync roots (Cloud Files tag without recall bits) ---------------------------------------------


_SYNC_FAKE: AttrMap = {
    "OneDrive": (DIR | REPARSE | FILE_ATTRIBUTE_ARCHIVE | 0x1, ONEDRIVE_TAG),
    "synced.bin": (FILE_ATTRIBUTE_ARCHIVE | REPARSE, IO_REPARSE_TAG_CLOUD),
}


def test_sync_dir_is_an_excluded_leaf_by_default(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    spy_exact: Callable[[dict[str, int | None]], list[str]],
) -> None:
    root = tmp_path / "r"
    _write(root / "OneDrive" / "doc.txt", 5000)
    _write(root / "OneDrive" / "sub" / "synced.bin", 5000)
    calls = spy_exact({})
    listed: list[str] = []
    real_scandir = os.scandir

    def spy_scandir(path: str) -> object:
        listed.append(os.path.basename(path.rstrip("\\/")))  # noqa: PTH119
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", spy_scandir)
    sink, stats = _scan(root, _SYNC_FAKE, monkeypatch)
    od = sink.dir_named("OneDrive")
    assert od.flags & DirFlags.CLOUD_TAGGED
    assert od.flags & DirFlags.EXCLUDED
    assert not od.flags & (DirFlags.REPARSE | DirFlags.CLOUD)
    assert sink.files == [], "nothing below a sync folder is listed"
    assert not any(d.parent_id == od.id for d in sink.dirs)
    assert "OneDrive" not in listed and "sub" not in listed
    assert calls == []
    assert stats.excluded_dirs == 1
    assert stats.dirs == 2


def test_sync_dir_is_descended_and_tagged_when_opted_in(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    spy_exact: Callable[[dict[str, int | None]], list[str]],
) -> None:
    root = tmp_path / "r"
    _write(root / "OneDrive" / "doc.txt", 5000)
    _write(root / "OneDrive" / "synced.bin", 5000)
    calls = spy_exact({})
    sink, stats = _scan(root, _SYNC_FAKE, monkeypatch, descend_sync_dirs=True)
    od = sink.dir_named("OneDrive")
    assert od.flags & DirFlags.CLOUD_TAGGED
    assert not od.flags & (DirFlags.REPARSE | DirFlags.CLOUD)
    synced = sink.file_named("synced.bin")
    assert synced.dir_id == od.id
    assert synced.flags & FileFlags.CLOUD_TAGGED
    assert synced.alloc_est == estimate_alloc(5000, CLUSTER, FsType.NTFS)
    assert sink.file_named("doc.txt").dir_id == od.id
    assert calls == [], "sync-tagged entries are sized by rounding, never probed"
    assert stats.cloud_bytes == 0 and stats.reparse_skipped == 0
    assert not od.flags & DirFlags.EXCLUDED
    assert stats.excluded_dirs == 0


def test_sync_tagged_root_is_a_leaf_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "OneDriveRoot"
    _write(root / "a.txt", 1000)
    sink, stats = _scan(root, {"OneDriveRoot": (DIR | REPARSE, ONEDRIVE_TAG)}, monkeypatch)
    rec = sink.dir_named("OneDriveRoot")
    assert rec.id == BASE_ID
    assert rec.flags & DirFlags.SCAN_ROOT
    assert rec.flags & DirFlags.CLOUD_TAGGED and rec.flags & DirFlags.EXCLUDED
    assert stats.files == 0 and len(sink.dirs) == 1


def test_sync_tagged_root_is_descended_when_opted_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "OneDriveRoot"
    _write(root / "a.txt", 1000)
    sink, stats = _scan(
        root,
        {"OneDriveRoot": (DIR | REPARSE, ONEDRIVE_TAG)},
        monkeypatch,
        descend_sync_dirs=True,
    )
    rec = sink.dir_named("OneDriveRoot")
    assert rec.flags & DirFlags.SCAN_ROOT
    assert rec.flags & DirFlags.CLOUD_TAGGED
    assert not rec.flags & DirFlags.EXCLUDED
    assert stats.files == 1


def test_cloud_placeholder_root_is_not_listed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "Placeholder"
    _write(root / "a.txt", 1000)
    attrs = DIR | REPARSE | FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
    sink, stats = _scan(root, {"Placeholder": (attrs, IO_REPARSE_TAG_CLOUD)}, monkeypatch)
    assert len(sink.dirs) == 1
    assert sink.dirs[0].flags & DirFlags.SCAN_ROOT
    assert sink.dirs[0].flags & DirFlags.CLOUD
    assert stats.files == 0


# --- links --------------------------------------------------------------------------------------


@pytest.mark.parametrize("tag", [IO_REPARSE_TAG_MOUNT_POINT, IO_REPARSE_TAG_SYMLINK, 0x8000_0099])
def test_any_reparse_dir_is_a_leaf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tag: int
) -> None:
    root = tmp_path / "r"
    _write(root / "lnk" / "inside.bin", 100)
    sink, stats = _scan(root, {"lnk": (DIR | REPARSE, tag)}, monkeypatch)
    rec = sink.dir_named("lnk")
    assert rec.flags & DirFlags.REPARSE
    assert sink.files == []
    assert stats.reparse_skipped == 1


@pytest.mark.parametrize("tag", [IO_REPARSE_TAG_SYMLINK, IO_REPARSE_TAG_APPEXECLINK])
def test_link_files_are_zero_size(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    spy_exact: Callable[[dict[str, int | None]], list[str]],
    tag: int,
) -> None:
    root = tmp_path / "r"
    _write(root / "python.exe", 12_345)
    calls = spy_exact({})
    sink, stats = _scan(root, {"python.exe": (REPARSE | FILE_ATTRIBUTE_ARCHIVE, tag)}, monkeypatch)
    rec = sink.file_named("python.exe")
    assert rec.size == 0 and rec.alloc_est == 0
    assert rec.flags & FileFlags.REPARSE
    assert calls == []
    assert stats.reparse_skipped == 1
    assert stats.logical_bytes == 0


# --- exact allocation (WOF, dedup, compressed, sparse) --------------------------------------------


@pytest.mark.parametrize("tag", [IO_REPARSE_TAG_WOF, IO_REPARSE_TAG_DEDUP])
def test_non_link_reparse_file_uses_compressed_size(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    spy_exact: Callable[[dict[str, int | None]], list[str]],
    tag: int,
) -> None:
    root = tmp_path / "r"
    _write(root / "app.dll", 100_000)
    calls = spy_exact({"app.dll": 40_960})
    sink, stats = _scan(root, {"app.dll": (REPARSE | FILE_ATTRIBUTE_ARCHIVE, tag)}, monkeypatch)
    rec = sink.file_named("app.dll")
    assert rec.size == 100_000
    assert rec.alloc_est == 40_960
    assert rec.flags & FileFlags.REPARSE_NONLINK
    assert rec.flags & FileFlags.ALLOC_EXACT
    assert not rec.flags & FileFlags.REPARSE
    assert calls == ["app.dll"]
    assert stats.reparse_skipped == 0
    assert stats.alloc_bytes == 40_960


@pytest.mark.parametrize(
    "tag",
    [
        IO_REPARSE_TAG_PROJFS,  # ProjFS placeholder: opening it hydrates through the provider
        0xC0000004,  # HSM
        0x80000006,  # HSM2
        0x80000021,  # legacy OneDrive
        0x80000015,  # legacy OneDrive / file placeholder
        0x8000_0099,  # an unknown vendor filter
    ],
)
def test_other_reparse_tags_are_never_probed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    spy_exact: Callable[[dict[str, int | None]], list[str]],
    tag: int,
) -> None:
    root = tmp_path / "r"
    _write(root / "tiered.dat", 100_000)
    calls = spy_exact({"tiered.dat": 4096})
    sink, _ = _scan(root, {"tiered.dat": (REPARSE | FILE_ATTRIBUTE_ARCHIVE, tag)}, monkeypatch)
    rec = sink.file_named("tiered.dat")
    assert calls == [], "only WOF / Data Dedup files may be opened by GetCompressedFileSizeW"
    assert rec.flags & FileFlags.REPARSE_NONLINK
    assert not rec.flags & FileFlags.ALLOC_EXACT
    assert rec.alloc_est == estimate_alloc(100_000, CLUSTER, FsType.NTFS)


def test_compressed_size_failure_falls_back_to_estimate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    spy_exact: Callable[[dict[str, int | None]], list[str]],
) -> None:
    root = tmp_path / "r"
    _write(root / "app.dll", 100_000)
    spy_exact({"app.dll": None})
    sink, _ = _scan(root, {"app.dll": (REPARSE, IO_REPARSE_TAG_WOF)}, monkeypatch)
    rec = sink.file_named("app.dll")
    assert rec.alloc_est == estimate_alloc(100_000, CLUSTER, FsType.NTFS)
    assert not rec.flags & FileFlags.ALLOC_EXACT


def test_compressed_size_exception_falls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "r"
    _write(root / "c.bin", 50_000)

    def boom(path: str) -> int | None:
        raise OSError(5, "denied")

    monkeypatch.setattr(fileid, "compressed_size", boom)
    sink, stats = _scan(root, {"c.bin": (FILE_ATTRIBUTE_COMPRESSED, 0)}, monkeypatch)
    rec = sink.file_named("c.bin")
    assert rec.alloc_est == estimate_alloc(50_000, CLUSTER, FsType.NTFS)
    assert rec.flags & FileFlags.COMPRESSED
    assert stats.errors == 0


@pytest.mark.parametrize(
    ("attr", "flag"),
    [
        (FILE_ATTRIBUTE_COMPRESSED, FileFlags.COMPRESSED),
        (FILE_ATTRIBUTE_SPARSE_FILE, FileFlags.SPARSE),
    ],
)
def test_compressed_and_sparse_use_compressed_size(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    spy_exact: Callable[[dict[str, int | None]], list[str]],
    attr: int,
    flag: FileFlags,
) -> None:
    root = tmp_path / "r"
    _write(root / "f.vhdx", 70_000)
    _write(root / "plain.bin", 70_000)
    calls = spy_exact({"f.vhdx": 8192})
    sink, _ = _scan(root, {"f.vhdx": (attr | FILE_ATTRIBUTE_ARCHIVE, 0)}, monkeypatch)
    rec = sink.file_named("f.vhdx")
    assert rec.alloc_est == 8192
    assert rec.flags & flag and rec.flags & FileFlags.ALLOC_EXACT
    assert calls == ["f.vhdx"], "plain files take the fast path without a probe"
    assert sink.file_named("plain.bin").flags == 0


# --- size estimation per file system --------------------------------------------------------------


@pytest.mark.parametrize("fs_type", [FsType.NTFS, FsType.REFS, FsType.EXFAT])
def test_estimates_follow_fs_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fs_type: FsType
) -> None:
    root = tmp_path / "r"
    for size in (0, 1, 512, 513, 4096, 4097):
        _write(root / f"s{size}.bin", size)
    sink, _ = _scan(root, {}, monkeypatch, fs_type=fs_type)
    for rec in sink.files:
        assert rec.alloc_est == estimate_alloc(rec.size, CLUSTER, fs_type), rec.name
    assert sink.file_named("s0.bin").ext == "bin"


@pytest.mark.parametrize("workers", [1, 4])
def test_mixed_kinds_parallel_and_sequential_agree(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    spy_exact: Callable[[dict[str, int | None]], list[str]],
    workers: int,
) -> None:
    root = tmp_path / "r"
    for i in range(6):
        _write(root / f"d{i}" / "cloud.bin", 1000)
        _write(root / f"d{i}" / "wof.bin", 1000)
        _write(root / f"d{i}" / "plain.bin", 1000)
    spy_exact({"wof.bin": 0})
    sink, stats = _scan(
        root,
        {
            "cloud.bin": (FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS, 0),
            "wof.bin": (REPARSE, IO_REPARSE_TAG_WOF),
        },
        monkeypatch,
        workers=workers,
    )
    assert stats.files == 18
    assert stats.cloud_bytes == 6000
    assert stats.logical_bytes == 18_000
    assert stats.alloc_bytes == 6 * estimate_alloc(1000, CLUSTER, FsType.NTFS)
