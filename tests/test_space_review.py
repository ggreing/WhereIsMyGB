r"""Space view: sub-categories, the game display exception, the 100 MiB listing floor,
bounded queries and overlapping scans (ADR-0011 review fixes). Fabricated scans only."""

from __future__ import annotations

import sys
import time
from collections import Counter
from pathlib import Path

import pytest

from fixtures.drive_db import write_tree
from fixtures.system import make_ctx
from fixtures.trees import TreeBuilder
from storage_advisor.core import paths
from storage_advisor.session.explain import Grade, kind_label
from storage_advisor.session.space import (
    LIST_MIN_BYTES,
    SpaceItem,
    SpaceView,
    load_inside,
    load_space,
)
from storage_advisor.store import queries
from storage_advisor.store.schema import BIG_FILE_MIN, open_scan_db
from test_space import CATALOG, GIB, MIB, OLD, PROFILE, RULES, c_drive, write_drives

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows paths and catalog")


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "scan.db"


def by_path(view: SpaceView) -> dict[str, SpaceItem]:
    return {i.path: i for i in view.items}


def load(db: Path, *uids: str, **kw: object) -> SpaceView:
    return load_space(db, uids, rules=RULES, lang="en", processes=Counter, **kw)  # type: ignore[arg-type]


def test_listing_floor_is_one_constant() -> None:
    assert LIST_MIN_BYTES == BIG_FILE_MIN == 100 * MIB


def test_subcategories_are_rule_first(db: Path) -> None:
    c, d = write_drives(db)
    items = by_path(load(db, c.scan_uid, d.scan_uid))
    expected = {
        rf"{PROFILE}\dev\web-shop\node_modules": ("dev_build", "rule"),
        rf"{PROFILE}\AppData\Local\Docker\wsl": ("container", "rule"),
        r"C:\Windows": ("windows", "protected"),
        r"C:\Program Files": ("program_files", "protected"),
        r"C:\ProgramData": ("program_data", "protected"),
        r"C:\pagefile.sys": ("system_file", "protected"),
        r"C:\Windows\SoftwareDistribution\Download": ("windows_cache", "rule"),
        r"C:\Games\Big": ("unknown", "none"),
        rf"{PROFILE}\Documents\movie.mkv": ("unknown", "none"),
        r"D:\SteamLibrary\steamapps\common\Elden Ring": ("game", "rule"),
    }
    for path, (key, source) in expected.items():
        it = items[path]
        assert (it.subcategory, it.subcategory_source) == (key, source), path
        assert it.advisory_label is None
    assert items[r"C:\Windows"].subcategory_label == "Windows"
    assert kind_label("game", "ko", "Steam") == "게임 (Steam)"
    assert kind_label("nonsense", "en") == "Unknown"


def test_only_launcher_games_are_remapped(db: Path) -> None:
    c, d = write_drives(db)
    for it in load(db, c.scan_uid, d.scan_uid).items:
        if it.subcategory == "game":
            assert it.grade is Grade.CHECK and not it.movable and not it.preselected, it.path
        elif it.source in ("protected", "structural"):
            assert it.grade is Grade.DANGER, it.path


def test_unexplained_folders_above_the_floor_are_listed(db: Path) -> None:
    b = TreeBuilder("D:\\")
    b.f("Media/Photos/2024/a.jpg", alloc=300 * MIB)
    b.f("Media/Photos/2023/b.jpg", alloc=150 * MIB)
    b.f("Media/Photos/2023/small/c.jpg", alloc=10 * MIB)
    b.f("Media/clips.bin", alloc=50 * MIB)
    b.f("Tiny/t.bin", alloc=50 * MIB)  # below the floor
    b.f("Work/proj/package.json", mtime_ns=OLD)
    b.f("Work/proj/package-lock.json", mtime_ns=OLD)
    b.f("Work/proj/node_modules/x/big.js", alloc=200 * MIB, mtime_ns=OLD)
    b.f("Work/proj/assets/big.psd", alloc=400 * MIB)
    row = write_tree(db, b.build(), make_ctx(PROFILE, scan_root="D:\\"), CATALOG)
    view = load(db, row.scan_uid)
    items = by_path(view)
    folders = {i.path for i in view.items if i.source == "folder"}
    # The deepest unexplained folders: not Media (its Photos children are listed), not
    # Work or proj (a finding below them), not Tiny (below the floor).
    assert folders == {r"D:\Media\Photos\2024", r"D:\Media\Photos\2023", r"D:\Work\proj\assets"}
    for path in folders:
        it = items[path]
        assert (it.grade, it.movable, it.preselected, it.subcategory) == (
            Grade.CHECK,
            False,
            False,
            "unknown",
        )
        assert it.subcategory_source == "none" and it.confirmed() is None
        assert it.description == "Folder no rule explains"
    psd = items[r"D:\Work\proj\assets\big.psd"]
    assert psd.parent_id == items[r"D:\Work\proj\assets"].id
    assert items[r"D:\Work\proj\assets"].own_size == 0
    drive = view.drives[0]
    assert sum(drive.by_grade.values()) + drive.other_bytes == drive.scanned_bytes
    assert drive.unlisted_folders == 0 and not view.notices


def test_caps_are_reported_not_silent(db: Path) -> None:
    b = TreeBuilder("D:\\")
    for i in range(5):
        b.f(f"Data/d{i}/blob.bin", alloc=(110 + i) * MIB)
    for i in range(4):
        b.f(f"Videos/v{i}.mkv", alloc=(120 + i) * MIB)
    row = write_tree(db, b.build(), make_ctx(PROFILE, scan_root="D:\\"), CATALOG)
    view = load(db, row.scan_uid, max_folders=2, max_files=1)
    drive = view.drives[0]
    assert len([i for i in view.items if i.source == "folder"]) == 2
    assert len([i for i in view.items if i.source == "file"]) == 1
    assert drive.unlisted_folders > 0 and drive.unlisted_files > 0
    (notice,) = view.notices
    n = drive.unlisted_folders + drive.unlisted_files
    assert (notice.code, notice.message) == ("not_listed", f"{n} more items not listed")


def test_covered_big_files_never_crowd_out_loose_ones(db: Path) -> None:
    """More than a page of covered big files (a game's archives) ahead of the first
    uncovered one: the cap applies after filtering."""
    b = TreeBuilder("D:\\")
    for i in range(600):
        b.f(f"SteamLibrary/steamapps/common/Big/pak{i:03}.pak", alloc=(500 + i) * MIB)
    b.f("Videos/home.mkv", alloc=200 * MIB)
    row = write_tree(db, b.build(), make_ctx(PROFILE, scan_root="D:\\"), CATALOG)
    view = load(db, row.scan_uid, max_files=5)
    assert [i.path for i in view.items if i.source == "file"] == [r"D:\Videos\home.mkv"]
    assert view.drives[0].unlisted_files == 0


def test_nested_scans_are_counted_once(db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A drive scan and a scan of a folder inside it (retention normally removes one of
    them; it is switched off here so both stay)."""
    monkeypatch.setattr(queries, "retention", lambda *_a, **_k: 0)
    c = write_tree(db, c_drive().build(), make_ctx(PROFILE, scan_root="C:\\"), CATALOG)
    inner = TreeBuilder(rf"{PROFILE}\Documents")
    inner.f("movie.mkv", alloc=4 * GIB)
    docs = write_tree(db, inner.build(), make_ctx(PROFILE), CATALOG)
    view = load(db, docs.scan_uid, c.scan_uid)
    assert [d.scan.scan_uid for d in view.drives] == [c.scan_uid]
    (notice,) = view.notices
    assert (notice.scan_uid, notice.code) == (docs.scan_uid, "nested_scan")
    assert "C:\\" in notice.message
    assert len([i for i in view.items if i.path.endswith("movie.mkv")]) == 1


def test_big_file_queries_use_the_partial_index(db: Path) -> None:
    c, _ = write_drives(db)
    conn = open_scan_db(db, readonly=True)
    try:
        source, where = queries._big_clause(BIG_FILE_MIN)
        plan = conn.execute(
            f"EXPLAIN QUERY PLAN SELECT f.id FROM {source} WHERE {where} AND d.scan_id = ? "  # noqa: S608
            "ORDER BY f.alloc_est DESC",
            (BIG_FILE_MIN, c.id),
        ).fetchall()
        assert any("file_big" in str(tuple(r)) for r in plan), [tuple(r) for r in plan]
        assert len(queries.large_files(conn, c.id, min_alloc=MIB, limit=3)) == 3  # no index
        under = queries.large_files_under(conn, c.id, "c:\\users", min_alloc=BIG_FILE_MIN)
        assert {Path(f.path).name for f in under} >= {"movie.mkv", "ext4.vhdx"}
        root = queries.large_files_under(conn, c.id, "c:\\", min_alloc=BIG_FILE_MIN, limit=1)
        assert len(root) == 1
    finally:
        conn.close()


def test_rough_timing_on_a_synthetic_drive(db: Path) -> None:
    """About 10k folders and 50k files written to a tmp scan.db (no drive is touched):
    building the space view and drilling into a big folder stay well under budget."""
    b = TreeBuilder("D:\\")
    for top in range(10):
        for mid in range(50):
            folder = f"Data{top}/set{mid}"
            for leaf in range(20):
                b.f(f"{folder}/l{leaf}/f.bin", alloc=4096)
            for k in range(80):
                b.f(f"{folder}/x{k}.dat", alloc=8192)
            if mid % 10 == 0:
                b.f(f"{folder}/big.iso", alloc=150 * MIB)
    tree = b.build()
    assert len(tree.dirs) > 10_000 and len(tree.files) > 50_000
    row = write_tree(db, tree, make_ctx(PROFILE, scan_root="D:\\"), CATALOG)
    start = time.perf_counter()
    view = load(db, row.scan_uid)
    built = time.perf_counter() - start
    assert view.items
    start = time.perf_counter()
    got = load_inside(db, row.scan_uid, "D:\\Data0", view=view)
    drilled = time.perf_counter() - start
    assert got is not None and got.files[0].name.endswith("big.iso")
    print(f"space view {built:.2f}s, drill-down {drilled:.3f}s")
    assert built < 10 and drilled < 1, (built, drilled)
    key = paths.key_from_canonical("D:\\Data0\\set0")
    assert any(i.path_key == key for i in view.items)


def test_a_group_row_takes_the_strictest_grade_of_its_members() -> None:
    import dataclasses

    from storage_advisor.session.explain import Explanation

    base = SpaceItem(
        id="u:1",
        scan_uid="u",
        drive="C:",
        path=r"C:\x\a",
        path_key=r"c:\x\a",
        target_kind="file",
        size=10,
        own_size=10,
        grade=Grade.SAFE,
        source="rule",
        risk="safe",
        rule_ids=("windows.user_temp",),
        finding_id=1,
        movable=True,
        preselected=True,
        block_code=None,
        explanation=Explanation("Temp", "", "", "", ""),
        group="g",
        group_title="Temp",
    )
    review = dataclasses.replace(base, id="u:2", grade=Grade.CHECK, size=5, own_size=5)
    (row,) = SpaceView((base, review), ()).rows()
    assert (row.grade, row.size, len(row.items)) == (Grade.CHECK, 15, 2)
