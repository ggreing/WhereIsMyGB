r"""Whole-drive scans (ADR-0011): preflight, router, scanner and judge for a drive root.

No real drive root is ever scanned. A drive root is either a fabricated path (``Q:\``,
``C:\`` as a string: preflight with every probe faked, routing, in-memory judging) or a
small ``tmp_path`` tree laid out like a drive (the walker and ``run_scan``).
"""

from __future__ import annotations

import os
import sys
import types
from pathlib import Path

import pytest

from fixtures.system import NOW_NS, make_ctx
from fixtures.trees import DAY_NS, TreeBuilder
from storage_advisor.core import paths
from storage_advisor.core.appdirs import HOME_ENV, ensure_dirs, resolve_dirs
from storage_advisor.core.errors import ExitCode
from storage_advisor.core.models import (
    DirFlags,
    DriveType,
    FsType,
    Media,
    Preflight,
    ScanStatus,
    VolumeInfo,
)
from storage_advisor.platform import fileid, media, volume, win_env
from storage_advisor.rules.engine import judge
from storage_advisor.rules.loader import load_builtin_rules
from storage_advisor.rules.matchers import compile_rules
from storage_advisor.scan import preflight as pre_mod
from storage_advisor.scan import router
from storage_advisor.scan.service import run_scan
from storage_advisor.session.scan import exit_code_for
from storage_advisor.store import queries
from storage_advisor.store.schema import SCAN_DB_NAME, open_scan_db

windows = pytest.mark.skipif(sys.platform != "win32", reason="drive letters")
PROFILE = r"C:\Users\alice"
GIB = 1 << 30
CATALOG = [r for r in load_builtin_rules() if "windows" in r.platforms]


# --- preflight of a drive root (every probe faked) --------------------------------------------


@windows
def test_preflight_accepts_a_drive_root(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def entry_stat(path: str) -> object:
        seen.append(path)
        return types.SimpleNamespace(st_file_attributes=0x16, st_reparse_tag=0)

    monkeypatch.setattr(fileid, "entry_stat", entry_stat)
    monkeypatch.setattr(paths, "canonical", lambda p: "Q:\\")
    monkeypatch.setattr(volume, "drive_type", lambda r: DriveType.FIXED)
    monkeypatch.setattr(volume, "volume_path_name", lambda p: "Q:\\")
    monkeypatch.setattr(volume, "volume_guid_for_root", lambda r: "\\\\?\\Volume{q}\\")
    monkeypatch.setattr(volume, "volume_info", lambda r: VolumeInfo("NTFS", FsType.NTFS, 7, 4096))
    monkeypatch.setattr(volume, "is_subst_drive", lambda d: False)
    monkeypatch.setattr(volume, "disk_free", lambda p: (1, 2))
    monkeypatch.setattr(media, "detect_media", lambda p: Media.HDD)
    monkeypatch.setattr(win_env, "is_elevated", lambda: False)
    pre = pre_mod.run_preflight("Q:\\")
    assert (pre.root, pre.root_key, pre.volume_root, pre.media) == (
        "Q:\\",
        "q:\\",
        "Q:\\",
        Media.HDD,
    )
    assert pre.warnings == () and not pre.root_sync and not pre.is_subst
    assert seen and all(s.casefold().startswith("\\\\?\\q:") for s in seen)


def drive_preflight(root: str) -> Preflight:
    return Preflight(
        root_input=root,
        root=root,
        root_key=paths.key_from_canonical(root),
        volume_root=root,
        volume_guid=None,
        fs_type=FsType.NTFS,
        fs_name="NTFS",
        drive_type=DriveType.FIXED,
        media=Media.SSD,
        cluster_size=4096,
        volume_serial=1,
        free_bytes=0,
        total_bytes=0,
        is_remote=False,
        is_subst=False,
        elevated=False,
    )


@windows
def test_routing_a_system_drive_excludes_own_dirs_sync_roots_and_other_profiles(
    tmp_path: Path,
) -> None:
    """``C:\\`` as a string: the plan keeps the scan and names exactly the folders it must
    not descend. Only tmp folders are listed (the profiles folder of the fake profile)."""
    if not str(tmp_path).upper().startswith("C:"):
        pytest.skip("tmp_path is not on C:")
    users = tmp_path / "Users"
    (users / "alice").mkdir(parents=True)
    (users / "bob").mkdir()
    home = tmp_path / "Users" / "alice" / "AppData" / "Local" / "stadv-home"
    env = {
        "USERPROFILE": str(users / "alice"),
        HOME_ENV: str(home),
        "OneDrive": str(users / "alice" / "OneDrive"),
    }
    dirs = resolve_dirs(env)
    plan = router.plan(drive_preflight("C:\\"), env=env, dirs=dirs)
    keys_ = set(plan.exclude_keys)
    for d in (dirs.data, dirs.cache, dirs.log):
        assert paths.path_key(d) in keys_
    assert paths.key_from_canonical(str(users / "alice" / "OneDrive")) in keys_
    assert paths.key_from_canonical(paths.join(paths.canonical(users), "bob")) in keys_
    assert {"$recycle.bin", "system volume information"} <= plan.exclude_names
    assert not plan.descend_sync_dirs


@windows
def test_a_drive_root_is_never_inside_a_sync_root() -> None:
    env = {"OneDrive": r"D:\OneDrive"}
    plan = router.plan(drive_preflight("D:\\"), env=env)
    assert "d:\\onedrive" in plan.exclude_keys


# --- the walker on a drive-like tmp tree --------------------------------------------------------


@pytest.fixture
def fake_drive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A tmp folder laid out like a drive, with stadv's data folder inside it (as on C:)."""
    root = tmp_path / "drive"
    for rel, size in (
        ("Windows/System32/k.dll", 3000),
        ("$Recycle.Bin/S-1-5-21/$R1.bin", 5000),
        ("System Volume Information/tracking.log", 5000),
        ("Games/Big/data.bin", 9000),
        ("Locked/secret.bin", 100),
        ("pagefile.sys", 8000),
    ):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x" * size)
    home = root / "Users" / "me" / "AppData" / "Local" / "stadv-home"
    monkeypatch.setenv(HOME_ENV, str(home))
    return root


def test_drive_like_scan_completes_with_denied_folders_as_errors(
    fake_drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_scandir = os.scandir

    def scandir(path: str) -> object:
        if str(path).rstrip("\\/").endswith("Locked"):
            raise PermissionError(13, "Access is denied")
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", scandir)
    dirs = ensure_dirs(resolve_dirs())
    outcome = run_scan(fake_drive, dirs=dirs, workers=1)
    assert outcome.scan.status is ScanStatus.COMPLETED
    assert outcome.stats.denied_dirs == 1 and outcome.stats.errors >= 1
    assert exit_code_for(outcome) is ExitCode.PARTIAL  # errors, not a failure
    conn = open_scan_db(dirs.cache / SCAN_DB_NAME, readonly=True)
    try:
        canon = paths.canonical(fake_drive)
        for name in ("$Recycle.Bin", "System Volume Information"):
            d = queries.find_dir(
                conn, outcome.scan.id, paths.key_from_canonical(paths.join(canon, name))
            )
            assert d is not None and d.flags & DirFlags.EXCLUDED and d.alloc == 0
        locked = queries.find_dir(
            conn, outcome.scan.id, paths.key_from_canonical(paths.join(canon, "Locked"))
        )
        assert locked is not None and locked.flags & DirFlags.DENIED
        own = queries.find_dir(conn, outcome.scan.id, paths.path_key(dirs.data))
        assert own is not None and own.flags & DirFlags.EXCLUDED
        assert queries.finding_count(conn, outcome.scan.id) > 0
    finally:
        conn.close()


# --- judging a drive root (in memory) -----------------------------------------------------------


@windows
def test_judging_a_system_drive_root() -> None:
    tool = rf"{PROFILE}\AppData\Local\stadv"
    ctx = make_ctx(PROFILE, tool=(tool,), scan_root="C:\\")
    b = TreeBuilder("C:\\")
    for sub in ("AppData/Local", "AppData/LocalLow", "AppData/Roaming", "Documents"):
        b.d(f"Users/alice/{sub}")
    b.f("Users/alice/AppData/Local/stadv/cache/scan.db", alloc=GIB)
    b.d("$Recycle.Bin", flags=int(DirFlags.EXCLUDED))
    b.d("System Volume Information", flags=int(DirFlags.EXCLUDED))
    b.f("ProgramData/Vendor/Cache/blob.bin", alloc=2 * GIB)
    b.d("ProgramData/Vendor/Cache/denied", flags=int(DirFlags.DENIED))
    b.f("ProgramData/Other/data.bin", alloc=2 * GIB)
    b.f("Program Files/App/app.exe", alloc=GIB)
    b.f("pagefile.sys", alloc=4 * GIB)
    b.f("Users/alice/dev/p/__pycache__/m.pyc", mtime_ns=NOW_NS - 200 * DAY_NS)
    tree = b.build()
    compiled, failures = compile_rules(CATALOG, ctx)
    j = judge(tree, compiled, ctx, failures=failures)
    by_path = {
        (
            tree.dirs[r.target_id].path
            if r.target_kind == "dir"
            else tree.file_path(tree.files[r.target_id])
        ): r
        for r in j.records
    }
    assert by_path["C:\\"].source == "structural"
    assert by_path[r"C:\Program Files"].selectable == 0
    assert by_path[r"C:\pagefile.sys"].block_reason == "protected:paging_file"
    assert by_path[r"C:\$Recycle.Bin"].source == "protected"
    tool_finding = by_path[rf"{PROFILE}\AppData\Local\stadv"]
    assert (tool_finding.source, tool_finding.block_reason) == ("protected", "protected:tool")
    # A residue holding an unlisted folder is never selectable; a clean one is.
    vendor = by_path[r"C:\ProgramData\Vendor\Cache"]
    assert (vendor.source, vendor.selectable, vendor.block_reason) == (
        "unmatched",
        0,
        "incomplete_listing",
    )
    other = by_path[r"C:\ProgramData\Other"]
    assert (other.source, other.selectable) == ("unmatched", 1)
    pyc = by_path[rf"{PROFILE}\dev\p\__pycache__"]
    assert pyc.selectable == 1 and pyc.default_selected == 1
    for r in j.records:
        if r.selectable:
            path = tree.dirs[r.target_id].path if r.target_kind == "dir" else ""
            assert path.count("\\") >= 2, path  # never a drive root child


@windows
def test_files_and_folders_at_a_drive_root_are_never_selectable() -> None:
    ctx = make_ctx(PROFILE, scan_root="D:\\")
    b = TreeBuilder("D:\\")
    b.f("Movies/a.mkv", alloc=2 * GIB)
    b.f("__pycache__/m.pyc", mtime_ns=NOW_NS - 200 * DAY_NS)
    tree = b.build()
    compiled, failures = compile_rules(CATALOG, ctx)
    j = judge(tree, compiled, ctx, failures=failures)
    blocked = {tree.dirs[r.target_id].name: r for r in j.records if r.target_kind == "dir"}
    assert blocked["movies"].block_reason == "drive_root_child"
    assert blocked["__pycache__"].selectable == 0
    assert blocked["__pycache__"].block_reason == "drive_root_child"
    # Files directly at a drive root are never rule targets: a pattern rooted at the drive
    # root is refused when the rules are compiled.
    from storage_advisor.rules.schema import validate_document

    rules, _ = validate_document(
        {
            "schema_version": 1,
            "rules": [
                {
                    "id": "me.iso",
                    "name": {"en": "ISO"},
                    "category": "downloads",
                    "platforms": ["windows"],
                    "risk": "review",
                    "target": "file",
                    "match": {"kind": "file_pattern", "in": ["${SYSTEMDRIVE}"], "names": ["*.iso"]},
                    "action": "trash",
                    "added_in": "0.0.1",
                    "verified_on": ["t"],
                }
            ],
        },
        origin="user:t.yaml",
    )
    compiled, failures = compile_rules(rules, make_ctx(PROFILE, scan_root="C:\\"))
    assert compiled == [] and [f.code for f in failures] == ["drive_root"]
