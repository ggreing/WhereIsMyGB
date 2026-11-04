"""ScandirScanner against real trees under pytest's tmp_path (DESIGN §4.2).

Every file and directory these tests create lives under ``tmp_path`` (in %TEMP%).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from storage_advisor.core import paths
from storage_advisor.core.attrs import FILE_ATTRIBUTE_HIDDEN, FILE_ATTRIBUTE_SYSTEM
from storage_advisor.core.errors import WriterError
from storage_advisor.core.models import (
    DirFlags,
    DirRecord,
    FileFlags,
    FileRecord,
    FsType,
    ScanContext,
    ScanError,
    ScanPlan,
    ScanProgress,
    ScanStats,
    ScanStrategy,
)
from storage_advisor.core.sizes import estimate_alloc
from storage_advisor.scan import scanner as scanner_mod
from storage_advisor.scan.scanner import ScandirScanner

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows-only behaviour")

CLUSTER = 4096
BASE_ID = 100


class FakeSink:
    """Records everything the scanner sends, in order, and checks referential order."""

    def __init__(self) -> None:
        self.cancel_event = threading.Event()
        self.dirs: list[DirRecord] = []
        self.files: list[FileRecord] = []
        self.errors: list[ScanError] = []
        self.batches: list[tuple[str, int]] = []
        self.threads: set[int] = set()
        self.order_violations: list[str] = []
        self._seen: set[int] = set()

    def put_dirs(self, records: list[DirRecord]) -> None:
        self.threads.add(threading.get_ident())
        self.batches.append(("dirs", len(records)))
        for rec in records:
            if rec.parent_id is not None and rec.parent_id not in self._seen:
                self.order_violations.append(f"dir {rec.path} before parent {rec.parent_id}")
            if rec.parent_id is not None and rec.id <= rec.parent_id:
                self.order_violations.append(f"dir id {rec.id} <= parent {rec.parent_id}")
            self._seen.add(rec.id)
        self.dirs.extend(records)

    def put_files(self, records: list[FileRecord]) -> None:
        self.threads.add(threading.get_ident())
        self.batches.append(("files", len(records)))
        for rec in records:
            if rec.dir_id not in self._seen:
                self.order_violations.append(f"file {rec.name} before dir {rec.dir_id}")
        self.files.extend(records)

    def put_errors(self, errors: list[ScanError]) -> None:
        self.errors.extend(errors)

    # helpers
    def dir_by_path(self, path: str) -> DirRecord:
        matches = [d for d in self.dirs if d.path == path]
        assert len(matches) == 1, (path, [d.path for d in self.dirs])
        return matches[0]

    def files_in(self, dir_id: int) -> dict[str, FileRecord]:
        return {f.name: f for f in self.files if f.dir_id == dir_id}


def make_ctx(root: Path | str) -> ScanContext:
    canon = paths.canonical(root)
    return ScanContext(
        scan_id=7,
        scan_uid="0" * 32,
        root=canon,
        root_key=paths.key_from_canonical(canon),
        dir_id_base=BASE_ID,
        started_at=0,
    )


def make_plan(workers: int = 1, **kw: object) -> ScanPlan:
    strategy = ScanStrategy.SCANDIR_PARALLEL if workers > 1 else ScanStrategy.SCANDIR_SEQUENTIAL
    return ScanPlan(strategy=strategy, workers=workers, **kw)  # type: ignore[arg-type]


def run(
    root: Path | str,
    *,
    workers: int = 1,
    sink: FakeSink | None = None,
    cancel: threading.Event | None = None,
    progress: list[ScanProgress] | None = None,
    **plan_kw: object,
) -> tuple[FakeSink, ScanStats]:
    sink = sink or FakeSink()
    scanner = ScandirScanner(cluster_size=CLUSTER, fs_type=FsType.NTFS)
    cb = progress.append if progress is not None else None
    stats = scanner.scan(
        make_ctx(root), make_plan(workers, **plan_kw), sink, cancel or threading.Event(), cb
    )
    return sink, stats


def write(path: Path, size: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    root = tmp_path / "Root"
    write(root / "a.TXT", 10)
    write(root / "big.bin", 10_000)
    write(root / "sub" / "deep" / "x.tar.gz", 5000)
    write(root / "sub" / ".hidden", 1)
    write(root / "한글 폴더" / "사진.JPG", 3000)
    (root / "empty").mkdir()
    return root


# --- basic tree ---------------------------------------------------------------------------------


@pytest.mark.parametrize("workers", [1, 4])
def test_tree_records_and_totals(tree: Path, workers: int) -> None:
    sink, stats = run(tree, workers=workers)
    root = paths.canonical(tree)

    assert not stats.cancelled
    assert sink.order_violations == []
    # Root, sub, sub/deep, 한글 폴더, empty
    assert stats.dirs == len(sink.dirs) == 5
    assert stats.files == len(sink.files) == 5
    assert stats.errors == 0 and stats.denied_dirs == 0

    root_rec = sink.dir_by_path(root)
    assert root_rec.id == BASE_ID
    assert root_rec.parent_id is None
    assert root_rec.flags & DirFlags.SCAN_ROOT
    assert root_rec.path_key == paths.key_from_canonical(root)
    ids = sorted(d.id for d in sink.dirs)
    assert ids == list(range(BASE_ID, BASE_ID + 5))

    korean = sink.dir_by_path(paths.join(root, "한글 폴더"))
    assert korean.parent_id == BASE_ID
    assert korean.path_key == paths.key_from_canonical(korean.path)
    photo = sink.files_in(korean.id)["사진.JPG"]
    assert photo.ext == "jpg"
    assert photo.size == 3000
    assert photo.alloc_est == CLUSTER
    assert photo.mtime_ns is not None

    deep = sink.dir_by_path(paths.join(paths.join(root, "sub"), "deep"))
    assert deep.parent_id == sink.dir_by_path(paths.join(root, "sub")).id
    assert sink.files_in(deep.id)["x.tar.gz"].ext == "gz"

    top = sink.files_in(BASE_ID)
    assert top["a.TXT"].alloc_est == 0  # NTFS resident heuristic
    assert top["big.bin"].alloc_est == estimate_alloc(10_000, CLUSTER, FsType.NTFS)
    assert stats.logical_bytes == 10 + 10_000 + 5000 + 1 + 3000
    assert stats.alloc_bytes == sum(f.alloc_est for f in sink.files)
    assert all(f.file_id is None for f in sink.files)


def test_progress_called_on_calling_thread_only(tree: Path) -> None:
    progress: list[ScanProgress] = []
    seen: set[int] = set()

    def cb(p: ScanProgress) -> None:
        seen.add(threading.get_ident())
        progress.append(p)

    sink = FakeSink()
    scanner = ScandirScanner(cluster_size=CLUSTER, fs_type=FsType.NTFS)
    stats = scanner.scan(make_ctx(tree), make_plan(4), sink, threading.Event(), cb)
    assert seen == {threading.get_ident()}
    assert sink.threads == {threading.get_ident()}
    assert progress, "a final progress snapshot is always emitted"
    assert progress[-1].dirs == stats.dirs and progress[-1].files == stats.files


def test_batches_are_bounded(tmp_path: Path) -> None:
    root = tmp_path / "many"
    root.mkdir()
    for i in range(2500):
        (root / f"f{i:05d}.dat").write_bytes(b"")
    sink, stats = run(root)
    assert stats.files == 2500
    assert max(n for kind, n in sink.batches if kind == "files") <= scanner_mod.MAX_BATCH
    assert sink.order_violations == []


@pytest.mark.parametrize("workers", [1, 4])
def test_wide_and_deep_tree_order(tmp_path: Path, workers: int) -> None:
    root = tmp_path / "wide"
    for i in range(30):
        for j in range(5):
            write(root / f"d{i}" / f"e{j}" / "f.txt", 700)
    sink, stats = run(root, workers=workers)
    assert stats.dirs == 1 + 30 + 150
    assert stats.files == 150
    assert sink.order_violations == []
    assert len({d.id for d in sink.dirs}) == stats.dirs
    assert len({d.path_key for d in sink.dirs}) == stats.dirs


# --- excludes ------------------------------------------------------------------------------------


def test_excluded_names_and_keys_are_leaves(tmp_path: Path) -> None:
    root = tmp_path / "ex"
    write(root / "$Recycle.Bin" / "S-1" / "junk.bin", 100)
    write(root / "skipme" / "inner" / "junk.bin", 100)
    write(root / "keep" / "k.bin", 100)
    canon = paths.canonical(root)
    skip_key = paths.key_from_canonical(paths.join(canon, "skipme")) + os.sep
    sink, stats = run(
        root,
        exclude_names=frozenset({"$recycle.bin"}),
        # The root itself as an exclude key must be ignored.
        exclude_keys=(skip_key, paths.key_from_canonical(canon)),
    )
    recycle = sink.dir_by_path(paths.join(canon, "$Recycle.Bin"))
    skip = sink.dir_by_path(paths.join(canon, "skipme"))
    assert recycle.flags & DirFlags.EXCLUDED
    assert skip.flags & DirFlags.EXCLUDED
    assert stats.excluded_dirs == 2
    assert {f.name for f in sink.files} == {"k.bin"}
    assert not any(d.parent_id in (recycle.id, skip.id) for d in sink.dirs)


# --- cancellation and writer failure -------------------------------------------------------------


@pytest.mark.parametrize("workers", [1, 4])
def test_cancel_mid_scan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, workers: int) -> None:
    root = tmp_path / "c"
    for i in range(40):
        write(root / f"d{i}" / "f.txt", 1)
    monkeypatch.setattr(scanner_mod, "FLUSH_RECORDS", 1)
    cancel = threading.Event()

    class CancellingSink(FakeSink):
        def put_dirs(self, records: list[DirRecord]) -> None:
            super().put_dirs(records)
            cancel.set()

    sink, stats = run(root, workers=workers, sink=CancellingSink(), cancel=cancel)
    assert stats.cancelled
    assert stats.dirs < 41


def test_precancelled_scan_sends_nothing(tree: Path) -> None:
    cancel = threading.Event()
    cancel.set()
    sink, stats = run(tree, cancel=cancel)
    assert stats.cancelled
    assert sink.dirs == [] and sink.files == []


def test_sink_cancel_event_stops_scan(tree: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scanner_mod, "FLUSH_RECORDS", 1)

    class FailingSink(FakeSink):
        def put_dirs(self, records: list[DirRecord]) -> None:
            super().put_dirs(records)
            self.cancel_event.set()

    _, stats = run(tree, sink=FailingSink())
    assert stats.cancelled


@pytest.mark.parametrize("workers", [1, 4])
def test_writer_error_cancels(tree: Path, monkeypatch: pytest.MonkeyPatch, workers: int) -> None:
    monkeypatch.setattr(scanner_mod, "FLUSH_RECORDS", 1)

    class BrokenSink(FakeSink):
        def put_files(self, records: list[FileRecord]) -> None:
            self.cancel_event.set()
            raise WriterError("disk full", code="sqlite_full")

    _, stats = run(tree, sink=BrokenSink(), workers=workers)
    assert stats.cancelled


# --- Windows specifics ---------------------------------------------------------------------------


def _create_junction(link: Path, target: Path) -> None:
    try:
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    except (ImportError, AttributeError, OSError) as exc:
        pytest.skip(f"cannot create a junction here: {exc}")


@windows_only
@pytest.mark.parametrize("workers", [1, 4])
def test_junction_loop_is_a_leaf(tmp_path: Path, workers: int) -> None:
    root = tmp_path / "loop"
    write(root / "a" / "f.txt", 600)
    link = root / "a" / "back"
    _create_junction(link, root)
    try:
        sink, stats = run(root, workers=workers)
        canon = paths.canonical(root)
        rec = sink.dir_by_path(paths.join(paths.join(canon, "a"), "back"))
        assert rec.flags & DirFlags.REPARSE
        assert not any(d.parent_id == rec.id for d in sink.dirs)
        assert not any(f.dir_id == rec.id for f in sink.files)
        assert stats.reparse_skipped == 1
        assert stats.dirs == 3 and stats.files == 1
    finally:
        link.rmdir()  # removes the junction itself, never the target


def test_file_symlink_is_zero_size(tmp_path: Path) -> None:
    root = tmp_path / "links"
    write(root / "target.bin", 50_000)
    try:
        (root / "link.bin").symlink_to(root / "target.bin")
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"symlink privilege missing: {exc}")
    sink, stats = run(root)
    files = sink.files_in(BASE_ID)
    assert files["link.bin"].size == 0
    assert files["link.bin"].alloc_est == 0
    assert files["link.bin"].flags & FileFlags.REPARSE
    assert files["target.bin"].size == 50_000
    assert stats.reparse_skipped == 1


@windows_only
def test_long_paths(tmp_path: Path) -> None:
    root = tmp_path / "long"
    segment = "s" * 50
    deep = paths.to_extended(str(root))
    for _ in range(7):
        deep = paths.join(deep, segment)
    Path(deep).mkdir(parents=True)
    Path(paths.join(deep, "file.txt")).write_bytes(b"y" * 1000)
    try:
        sink, stats = run(root)
        assert stats.errors == 0
        longest = max(sink.dirs, key=lambda d: len(d.path))
        assert len(longest.path) > 300
        assert not longest.path.startswith("\\\\?\\")
        assert sink.files_in(longest.id)["file.txt"].size == 1000
    finally:
        shutil.rmtree(paths.to_extended(str(root)))


@windows_only
def test_hidden_and_system_attrs(tmp_path: Path) -> None:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    set_attrs = kernel32.SetFileAttributesW
    set_attrs.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
    set_attrs.restype = wintypes.BOOL
    root = tmp_path / "attrs"
    write(root / "h.txt", 1000)
    write(root / "s.txt", 1000)
    (root / "hd").mkdir()
    for name, attr in (("h.txt", 0x2), ("s.txt", 0x4), ("hd", 0x2)):
        assert set_attrs(str(root / name), attr), ctypes.get_last_error()
    sink, _ = run(root)
    files = sink.files_in(BASE_ID)
    assert files["h.txt"].flags & FileFlags.HIDDEN
    assert files["h.txt"].attrs & FILE_ATTRIBUTE_HIDDEN
    assert files["s.txt"].flags & FileFlags.SYSTEM
    assert files["s.txt"].attrs & FILE_ATTRIBUTE_SYSTEM
    assert files["s.txt"].alloc_est == CLUSTER
    hd = sink.dir_by_path(paths.join(paths.canonical(root), "hd"))
    assert hd.flags & DirFlags.HIDDEN


@windows_only
def test_permission_denied_dir(tmp_path: Path) -> None:
    icacls = shutil.which("icacls")
    if icacls is None:
        pytest.skip("icacls not available")
    root = tmp_path / "deny"
    locked = root / "locked"
    write(locked / "secret.txt", 10)
    write(root / "ok.txt", 10)
    everyone = "*S-1-1-0"
    deny = subprocess.run(  # noqa: S603 - fixed arguments on a tmp_path directory only
        [icacls, str(locked), "/deny", f"{everyone}:(RD)"],
        capture_output=True,
        check=False,
    )
    if deny.returncode != 0:
        pytest.skip(f"icacls /deny failed: {deny.stderr!r}")
    try:
        sink, stats = run(root)
    finally:
        restored = subprocess.run(  # noqa: S603 - restores the ACL changed above
            [icacls, str(locked), "/remove:d", everyone],
            capture_output=True,
            check=False,
        )
        if restored.returncode != 0:
            pytest.fail(
                f"icacls could not remove the deny ACE from {locked} "
                f"(rc={restored.returncode}, {restored.stderr!r}); run: "
                f'icacls "{locked}" /remove:d *S-1-1-0'
            )
    rec = sink.dir_by_path(paths.join(paths.canonical(root), "locked"))
    assert rec.flags & DirFlags.DENIED
    assert stats.denied_dirs == 1
    assert stats.errors >= 1
    assert any(e.op == "scandir" and e.winerror == 5 for e in sink.errors)
    assert "ok.txt" in sink.files_in(BASE_ID)
