r"""The space view over fabricated whole-drive scans (ADR-0011, DESIGN §10.6).

The C: and D: scans below are trees of path strings written to a tmp ``scan.db`` and
judged by the real engine (``fixtures.drive_db``): no drive is listed or opened.
"""

from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

import pytest

from fixtures.drive_db import write_tree
from fixtures.system import NOW_NS, make_ctx
from fixtures.trees import DAY_NS, TreeBuilder
from storage_advisor.core import paths
from storage_advisor.core.models import FileFlags, ScanRow
from storage_advisor.rules.loader import load_builtin_rules
from storage_advisor.rules.model import Rule
from storage_advisor.session.explain import Grade
from storage_advisor.session.space import (
    SpaceItem,
    SpaceView,
    build_space,
    inside,
    load_inside,
    load_space,
)
from storage_advisor.store import queries
from storage_advisor.store.schema import open_scan_db
from storage_advisor.trash.service import CleanRequest, build_plan

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows paths and catalog")

PROFILE = r"C:\Users\alice"
GIB = 1 << 30
MIB = 1 << 20
CATALOG = [r for r in load_builtin_rules() if "windows" in r.platforms]
RULES: dict[str, Rule] = {r.id: r for r in CATALOG}
OLD = NOW_NS - 200 * DAY_NS


def c_drive() -> TreeBuilder:
    b = TreeBuilder("C:\\")
    b.f("Windows/System32/big.dll", alloc=20 * GIB)
    b.f("Windows/SoftwareDistribution/Download/upd.cab", alloc=3 * GIB)
    b.f("Program Files (x86)/Steam/steamapps/common/Cyberpunk 2077/game.pak", alloc=60 * GIB)
    b.f("Program Files/App/app.exe", alloc=GIB)
    b.f("ProgramData/dump.iso", alloc=GIB)
    b.f("ProgramData/small.dat", alloc=MIB)
    b.f("pagefile.sys", alloc=8 * GIB)
    b.f("hiberfil.sys", alloc=6 * GIB)
    for sub in ("AppData/Local", "AppData/LocalLow", "AppData/Roaming", "Downloads", "Documents"):
        b.d(f"Users/alice/{sub}")
    b.f("Users/alice/AppData/Local/Temp/old1.tmp", alloc=10 * MIB, mtime_ns=OLD)
    b.f("Users/alice/AppData/Local/Temp/old2.tmp", alloc=10 * MIB, mtime_ns=OLD)
    web = "Users/alice/dev/web-shop"
    b.f(f"{web}/package.json", mtime_ns=OLD)
    b.f(f"{web}/package-lock.json", mtime_ns=OLD)
    b.f(f"{web}/node_modules/x/big.js", alloc=500 * MIB, mtime_ns=OLD)
    b.f("Users/alice/AppData/Local/Docker/wsl/data/ext4.vhdx", alloc=40 * GIB)
    b.f("Users/alice/Documents/movie.mkv", alloc=4 * GIB)
    b.f("Users/alice/Documents/small.txt", alloc=MIB)
    b.f("Users/alice/Documents/linked.iso", alloc=2 * GIB, flags=int(FileFlags.HARDLINKED))
    b.f("Games/Big/data.bin", alloc=30 * GIB)
    b.f("Movies/m1.mkv", alloc=3 * GIB)
    return b


def d_drive() -> TreeBuilder:
    b = TreeBuilder("D:\\")
    b.f("SteamLibrary/steamapps/common/Elden Ring/data.bdt", alloc=50 * GIB)
    b.f("SteamLibrary/steamapps/libraryfolder.vdf")
    b.f("Epic/Fortnite/.egstore/manifest.manifest")
    b.f("Epic/Fortnite/pak.ucas", alloc=20 * GIB)
    b.f("Program Files/Tool/tool.exe", alloc=GIB)
    b.f("backup/archive.zip", alloc=50 * MIB)
    return b


def write_drives(db: Path) -> tuple[ScanRow, ScanRow]:
    c = write_tree(db, c_drive().build(), make_ctx(PROFILE, scan_root="C:\\"), CATALOG)
    d = write_tree(db, d_drive().build(), make_ctx(PROFILE, scan_root="D:\\"), CATALOG)
    return c, d


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "scan.db"


@pytest.fixture
def view(db: Path) -> SpaceView:
    c, d = write_drives(db)
    return load_space(db, [c.scan_uid, d.scan_uid], rules=RULES, lang="en", processes=Counter)


def by_path(view: SpaceView) -> dict[str, SpaceItem]:
    out: dict[str, SpaceItem] = {}
    for i in view.items:
        assert i.path not in out
        out[i.path] = i
    return out


def test_items_are_ranked_by_size_and_ids_are_stable(view: SpaceView) -> None:
    sizes = [i.size for i in view.items]
    assert sizes == sorted(sizes, reverse=True)
    assert len({i.id for i in view.items}) == len(view.items)
    for i in view.items:
        assert view.item(i.id) is i
    assert view.item("nope") is None


def test_containers_are_not_items(view: SpaceView) -> None:
    paths_ = set(by_path(view))
    for container in ("C:\\", "C:\\Users", PROFILE, rf"{PROFILE}\Documents", rf"{PROFILE}\AppData"):
        assert container not in paths_


def test_system_areas_are_danger_with_guidance(view: SpaceView) -> None:
    items = by_path(view)
    win = items["C:\\Windows"]
    assert (win.grade, win.source, win.movable) == (Grade.DANGER, "structural", False)
    assert win.title == "Windows system folder"
    assert win.explanation.guidance is not None
    assert win.explanation.guidance.id == "disk_cleanup"
    upd = items[r"C:\Windows\SoftwareDistribution\Download"]
    assert upd.grade is Grade.DANGER and upd.parent_id == win.id
    assert upd.title == "Windows Update download cache"
    assert "protected system folder" in upd.explanation.why
    assert win.own_size == win.size - upd.size
    hib = items[r"C:\hiberfil.sys"]
    assert hib.title == "Hibernation file" and hib.grade is Grade.DANGER
    assert hib.explanation.guidance is not None
    assert hib.explanation.guidance.command == "powercfg /h off"
    assert "administrator" in hib.explanation.how
    page = items[r"C:\pagefile.sys"]
    assert page.title == "Virtual memory file" and page.explanation.guidance is None
    assert items[r"C:\Program Files"].title == "Installed programs"
    assert items[r"D:\Program Files"].title == "Installed programs"
    assert items[r"D:\Program Files"].grade is Grade.DANGER


def test_games_are_explained_and_never_movable(view: SpaceView) -> None:
    items = by_path(view)
    cp = items[r"C:\Program Files (x86)\Steam\steamapps\common\Cyberpunk 2077"]
    assert (cp.title, cp.description) == ("Cyberpunk 2077", "Steam game")
    # Display exception: a launcher game is CHECK even inside Program Files (x86), where
    # the engine verdict is protected / never; it is never movable or pre-selected.
    assert (cp.source, cp.risk) == ("protected", "never")
    assert (cp.grade, cp.movable, cp.preselected, cp.confirmed()) == (
        Grade.CHECK,
        False,
        False,
        None,
    )
    assert (cp.subcategory, cp.subcategory_source) == ("game", "rule")
    assert cp.subcategory_label == "Game (Steam)"
    assert "Uninstall it in Steam" in cp.explanation.how
    pf86 = items[r"C:\Program Files (x86)"]
    assert cp.parent_id == pf86.id and pf86.grade is Grade.DANGER
    assert pf86.own_size == pf86.size - cp.size  # nested: counted once, under the game
    er = items[r"D:\SteamLibrary\steamapps\common\Elden Ring"]
    assert (er.title, er.description, er.grade) == ("Elden Ring", "Steam game", Grade.CHECK)
    assert not er.movable and er.block_code is None and er.confirmed() is None
    assert er.explanation.why.startswith("It is managed by its own program")
    fn = items[r"D:\Epic\Fortnite"]
    assert fn.rule_ids == ("game.epic",) and fn.grade is Grade.CHECK and not fn.movable
    assert fn.subcategory_label == "Game (Epic Games)"


def test_movable_and_preselected_follow_the_plan(db: Path, view: SpaceView) -> None:
    items = by_path(view)
    nm = items[rf"{PROFILE}\dev\web-shop\node_modules"]
    assert nm.title == "Node.js dependencies (node_modules) · web-shop"
    assert (nm.grade, nm.movable, nm.preselected) == (Grade.SAFE, True, False)
    assert "Check it to move it" in nm.explanation.how
    temp = [i for i in view.items if i.rule_ids == ("windows.user_temp",)]
    assert len(temp) == 2 and all(i.preselected and i.grade is Grade.SAFE for i in temp)
    big = items[r"C:\Games\Big"]
    assert (big.grade, big.source, big.movable, big.preselected) == (
        Grade.CHECK,
        "unmatched",
        True,
        False,
    )
    conf = big.confirmed()
    assert conf is not None and conf.path_key == paths.key_from_canonical(big.path)
    # Exactly the plan: nothing movable that the unfiltered build_plan does not pool.
    conn = open_scan_db(db, readonly=True)
    try:
        for drive in view.drives:
            plan = build_plan(
                conn, CleanRequest(max_scan_age_s=10**9), rules=RULES, scan=drive.scan
            )
            pool = {p.choice.finding_id for g in plan.groups for p in g.items}
            mine = [i for i in view.items if i.scan_uid == drive.scan.scan_uid]
            assert {i.finding_id for i in mine if i.movable} == pool
            assert {i.finding_id for i in mine if i.preselected} == set(plan.initial)
            # bulk_ok and the pool item are the plan's own (GUI bulk selection, sizes)
            choices = {p.choice.finding_id: p for g in plan.groups for p in g.items}
            for i in mine:
                if i.movable:
                    pooled = choices[i.finding_id]  # type: ignore[index]
                    assert i.bulk_ok is pooled.choice.bulk_ok
                    assert i.pool_item is not None and i.pool_item.handle == pooled.item.handle
                else:
                    assert not i.bulk_ok and i.pool_item is None
    finally:
        conn.close()
    assert nm.bulk_ok and not big.bulk_ok  # likely safe vs. review: never bulk


def test_drive_root_children_are_not_movable(view: SpaceView) -> None:
    movies = by_path(view)[r"C:\Movies"]
    assert movies.source == "unmatched" and not movies.movable
    assert movies.block_code == "drive_root_child"
    assert "top of a drive" in movies.explanation.how


def test_loose_files_only_where_no_finding_covers_them(view: SpaceView) -> None:
    items = by_path(view)
    movie = items[rf"{PROFILE}\Documents\movie.mkv"]
    assert (movie.source, movie.grade, movie.movable, movie.description) == (
        "file",
        Grade.CHECK,
        False,
        "Video file",
    )
    assert movie.confirmed() is None and movie.parent_id is None
    dump = items[r"C:\ProgramData\dump.iso"]
    assert dump.parent_id == items[r"C:\ProgramData"].id
    assert dump.description == "Disk image"
    for covered in (
        r"C:\Windows\System32\big.dll",
        r"C:\Games\Big\data.bin",
        r"C:\Movies\m1.mkv",
        rf"{PROFILE}\dev\web-shop\node_modules\x\big.js",
        r"D:\Epic\Fortnite\pak.ucas",
        rf"{PROFILE}\Documents\small.txt",  # below the floor
        rf"{PROFILE}\Documents\linked.iso",  # hard-linked: frees nothing
        r"D:\backup\archive.zip",  # below the floor
    ):
        assert covered not in items, covered


def test_nested_items_are_counted_once(view: SpaceView) -> None:
    items = by_path(view)
    docker = items[rf"{PROFILE}\AppData\Local\Docker\wsl"]
    vhdx = items[rf"{PROFILE}\AppData\Local\Docker\wsl\data\ext4.vhdx"]
    assert docker.grade is Grade.CHECK and vhdx.grade is Grade.DANGER
    assert vhdx.parent_id == docker.id and docker.own_size == 0
    assert docker.explanation.guidance is not None
    assert vhdx.title == "Virtual disk"
    for drive in view.drives:
        listed = [i for i in view.items if i.scan_uid == drive.scan.scan_uid]
        assert sum(drive.by_grade.values()) == sum(i.own_size for i in listed)
        assert sum(drive.by_grade.values()) + drive.other_bytes == drive.scanned_bytes
        outer = sum(i.size for i in listed if i.parent_id is None)
        assert sum(i.own_size for i in listed) == outer
        assert drive.movable_bytes == sum(i.size for i in listed if i.movable)
        assert drive.preselected_bytes == sum(i.size for i in listed if i.preselected)
    for i in view.items:
        if i.movable:
            assert i.own_size == i.size
    total = view.by_grade
    assert sum(total.values()) == sum(sum(d.by_grade.values()) for d in view.drives)
    assert view.movable_bytes == sum(d.movable_bytes for d in view.drives)
    assert view.preselected_bytes == sum(i.size for i in view.preselected())


def test_drive_summaries(view: SpaceView) -> None:
    c, d = view.drives
    assert (c.drive, c.is_drive_root, d.drive) == ("C:", True, "D:")
    assert c.by_grade[Grade.DANGER] > 0 and c.by_grade[Grade.SAFE] > 0
    assert d.by_grade[Grade.SAFE] == 0
    assert c.scanned_bytes > d.scanned_bytes > 0


def test_rows_group_contents_children(view: SpaceView) -> None:
    rows = view.rows()
    assert [r.size for r in rows] == sorted((r.size for r in rows), reverse=True)
    temp = [r for r in rows if r.title == "Your temporary files (%TEMP%)"]
    assert len(temp) == 1 and len(temp[0].items) == 2
    assert temp[0].size == 20 * MIB
    assert temp[0].movable == temp[0].items and temp[0].preselected == temp[0].items
    assert sum(len(r.items) for r in rows) == len(view.items)


def test_small_rule_items_share_a_row(db: Path) -> None:
    b = TreeBuilder(r"C:\Users\alice")
    for sub in ("AppData/Local", "AppData/LocalLow", "AppData/Roaming"):
        b.d(sub)
    for name in ("a", "b", "c"):
        b.f(f"code/{name}/__pycache__/m.pyc", alloc=4096, mtime_ns=OLD)
    b.f("code/single/__pycache__/m.pyc", alloc=4096, mtime_ns=OLD)
    row = write_tree(db, b.build(), make_ctx(PROFILE), CATALOG)
    view = load_space(db, [row.scan_uid], rules=RULES, lang="ko", processes=Counter)
    rows = view.rows()
    pyc = [r for r in rows if len(r.items) > 1]
    assert len(pyc) == 1 and len(pyc[0].items) == 4
    assert all(i.preselected for i in pyc[0].items)
    assert view.drives[0].is_drive_root is False
    assert view.items[0].explanation.how.startswith("체크하면")


def test_lone_group_member_is_its_own_row(db: Path) -> None:
    b = TreeBuilder(r"C:\Users\alice")
    b.f("code/one/__pycache__/m.pyc", alloc=4096, mtime_ns=OLD)
    row = write_tree(db, b.build(), make_ctx(PROFILE), CATALOG)
    view = load_space(db, [row.scan_uid], rules=RULES, lang="en", processes=Counter)
    (only,) = view.rows()
    assert only.key == view.items[0].id and only.items == (view.items[0],)


def test_unusable_scans_become_notices(db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    c, _d = write_drives(db)
    import sqlite3

    conn = sqlite3.connect(db)
    try:
        conn.execute("UPDATE scan SET status = 'aborted' WHERE scan_uid != ?", (c.scan_uid,))
        conn.commit()
    finally:
        conn.close()
    view = load_space(db, [c.scan_uid, c.scan_uid, "f" * 32, _d.scan_uid], rules=RULES, lang="en")
    assert [n.code for n in view.notices] == ["scan_not_found", "not_completed"]
    assert len(view.drives) == 1
    # A scan that is not current any more (another completed scan of the same root).
    from storage_advisor.trash import service

    def refuse(*_a: object, **_k: object) -> None:
        raise service.CleanRefusedError("not current", code="scan_not_current")

    monkeypatch.setattr("storage_advisor.session.space.build_plan", refuse)
    view = load_space(db, [c.scan_uid], rules=RULES, lang="en")
    assert [n.code for n in view.notices] == ["scan_not_current"] and not view.items


def test_app_running_items_say_why(db: Path) -> None:
    b = TreeBuilder(r"C:\Users\alice")
    for sub in ("AppData/Local", "AppData/LocalLow", "AppData/Roaming"):
        b.d(sub)
    b.f("AppData/Roaming/discord/Cache/Cache_Data/f_0001", alloc=MIB, mtime_ns=OLD)
    row = write_tree(db, b.build(), make_ctx(PROFILE), CATALOG)
    view = load_space(
        db,
        [row.scan_uid],
        rules=RULES,
        lang="en",
        processes=lambda: Counter({"discord.exe": 2}),
    )
    (item,) = view.items
    assert not item.movable and item.block_code == "app_running"
    assert "application running" in item.explanation.how


def test_inside_lists_children_and_files(db: Path, view: SpaceView) -> None:
    c = view.drives[0].scan
    got = load_inside(db, c.scan_uid, rf"{PROFILE}\Documents", view=view)
    assert got is not None
    names = [e.name for e in got.files]
    assert names[0] == "movie.mkv"
    assert got.files[0].item_id == by_path(view)[rf"{PROFILE}\Documents\movie.mkv"].id
    linked = next(e for e in got.files if e.name == "linked.iso")
    assert linked.size == 0
    root = load_inside(db, c.scan_uid, "C:\\", view=view, limit=3)
    assert root is not None and len(root.folders) == 3
    assert root.folders[0].name == "Program Files (x86)" and root.folders[0].is_dir
    assert root.folders[0].item_id == by_path(view)[r"C:\Program Files (x86)"].id
    sub = load_inside(db, c.scan_uid, rf"{PROFILE}\dev")
    assert sub is not None and sub.folders[0].name == "web-shop"
    assert sub.files[0].name == r"web-shop\node_modules\x\big.js"
    assert load_inside(db, c.scan_uid, r"C:\nowhere") is None
    assert load_inside(db, "0" * 32, "C:\\") is None


def test_build_space_without_root_rows(db: Path) -> None:
    c, _ = write_drives(db)
    conn = open_scan_db(db, readonly=True)
    try:
        plan = build_plan(conn, CleanRequest(max_scan_age_s=10**9), rules=RULES, scan=c)
        empty = build_space(conn, [], rules=RULES, lang="en")
        assert empty.items == () and empty.by_grade == dict.fromkeys(Grade, 0)
        view = build_space(conn, [(c, plan)], rules=RULES, lang="en", list_min_bytes=10 * GIB)
        assert all(i.size >= 10 * GIB or i.movable or i.finding_id for i in view.items)
        assert inside(conn, c, r"C:\Games", view=None) is not None
        assert queries.root_dir(conn, c.id).path == "C:\\"
    finally:
        conn.close()
