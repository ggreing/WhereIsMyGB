r"""``trash.guard``: identity, protection, bounded re-walk and rule re-checks (DESIGN §7.1
steps 2-4) on an in-memory file system. Nothing touches the real disk."""

from __future__ import annotations

import dataclasses
import sys

import pytest

from fixtures.system import make_ctx
from fixtures.trash import NOW_S, OLD_NS, FakeFs, item
from storage_advisor.core.attrs import (
    FILE_ATTRIBUTE_DIRECTORY,
    FILE_ATTRIBUTE_OFFLINE,
    FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS,
    FILE_ATTRIBUTE_REPARSE_POINT,
    IO_REPARSE_TAG_MOUNT_POINT,
    IO_REPARSE_TAG_WOF,
)
from storage_advisor.rules.loader import load_builtin_rules
from storage_advisor.rules.model import Conditions, Rule, Unit
from storage_advisor.trash.guard import Guard, Verdict, path_lexists
from storage_advisor.trash.model import Budget, Reason

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows paths")

PROFILE = r"C:\Users\alice"
PROJ = PROFILE + r"\proj"
PYC = PROJ + r"\pkg\__pycache__"
HOUR_NS = 3600 * 10**9
DAY_NS = 24 * HOUR_NS
RULES = {r.id: r for r in load_builtin_rules()}


def rule(rid: str, **cond: int) -> Rule:
    return dataclasses.replace(RULES[rid], conditions=Conditions(**cond))


def guard(fs: FakeFs, *, rules: dict[str, Rule] | None = None, **kw: object) -> Guard:
    ctx = make_ctx(PROFILE, **kw)  # type: ignore[arg-type]
    return Guard(ctx, RULES if rules is None else rules, fs.probe(), Budget(1000, 10.0))


def pyc_fs(**file_kw: object) -> FakeFs:
    fs = FakeFs()
    fs.add(PYC, is_dir=True, file_id="id-1")
    fs.add(PYC + r"\a.pyc", size=10, **file_kw)  # type: ignore[arg-type]
    return fs


def check(fs: FakeFs, it: object = None, **kw: object) -> Verdict:
    target = it if it is not None else item(PYC)
    return guard(fs, **kw).check(target)  # type: ignore[arg-type]


# --- happy path and change detection ----------------------------------------------------------


def test_unchanged_dir_is_ready() -> None:
    v = check(pyc_fs())
    assert v.ok and v.reason is None and not v.changed
    assert v.stats is not None
    assert (v.stats.files, v.stats.logical, v.stats.entries) == (1, 10, 1)
    assert v.stats.longest_path == len(PYC + r"\a.pyc")


def test_changed_counts_or_new_mtime_need_reconfirmation() -> None:
    assert check(pyc_fs(), item(PYC, files=2)).changed
    assert check(pyc_fs(), item(PYC, logical=11)).changed
    recent = (NOW_S - 60) * 10**9  # after scan.started_at
    v = check(pyc_fs(mtime=recent))
    assert v.changed and not v.ok and v.reason is None


def test_empty_dir_without_mtime() -> None:
    fs = FakeFs()
    fs.add(PYC, is_dir=True, file_id="id-1", mtime=OLD_NS)
    fs.entries[PYC.casefold()] = dataclasses.replace(fs.entries[PYC.casefold()], mtime_ns=None)  # type: ignore[arg-type]
    v = check(fs, item(PYC, files=0, logical=0))
    assert v.ok and v.stats is not None and v.stats.newest_mtime_ns is None


def test_file_target_changes() -> None:
    path = PROJ + r"\x.log"
    fs = FakeFs()
    fs.add(path, size=5, file_id="id-1")
    it = item(path, kind="file", logical=5, source="unmatched", rule_ids=())
    assert check(fs, it).ok
    assert check(
        fs, dataclasses.replace(it, target=dataclasses.replace(it.target, agg_logical=6))
    ).changed
    assert check(
        fs, dataclasses.replace(it, target=dataclasses.replace(it.target, mtime_ns=1))
    ).changed


# --- step 2: identity -------------------------------------------------------------------------


def test_identity_refusals() -> None:
    assert check(FakeFs()).reason is Reason.MISSING
    fs = pyc_fs()
    fs.entries[PYC.casefold()] = dataclasses.replace(
        fs.entries[PYC.casefold()], attrs=FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_OFFLINE
    )
    assert check(fs).reason is Reason.CLOUD
    fs = pyc_fs()
    fs.add(
        PYC,
        attrs=FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_REPARSE_POINT,
        tag=IO_REPARSE_TAG_MOUNT_POINT,
    )
    assert check(fs).reason is Reason.REPARSE
    assert check(pyc_fs(), item(PYC, kind="file")).reason is Reason.KIND_CHANGED
    fs = pyc_fs()
    fs.canon_error.add(PYC.casefold())
    assert check(fs).reason is Reason.MISSING
    fs = pyc_fs()
    fs.canon[PYC.casefold()] = r"D:\elsewhere\__pycache__"
    v = check(fs)
    assert v.reason is Reason.PATH_CHANGED and "elsewhere" in v.detail


def test_ancestor_refusals() -> None:
    fs = pyc_fs()
    fs.entries.pop((PROJ + r"\pkg").casefold())
    assert check(fs).reason is Reason.MISSING
    fs = pyc_fs()
    fs.add(
        PROJ,
        attrs=FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_REPARSE_POINT,
        tag=IO_REPARSE_TAG_MOUNT_POINT,
    )
    assert check(fs).reason is Reason.ANCESTOR_REPARSE
    fs = pyc_fs()
    fs.add(PROJ, attrs=FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS)
    assert check(fs).reason is Reason.ANCESTOR_REPARSE


def test_file_id_must_match() -> None:
    assert check(pyc_fs(), item(PYC, file_id=None)).reason is Reason.IDENTITY_UNKNOWN
    assert check(pyc_fs(), item(PYC, file_id="other")).reason is Reason.IDENTITY_CHANGED


# --- step 3: protection -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "reason"),
    [
        (r"C:\Users", Reason.DRIVE_ROOT),
        (r"C:\Users\bob", Reason.STRUCTURAL),  # a profile root (child of the profiles folder)
        (PROFILE + r"\Documents", Reason.STRUCTURAL),  # known folder
        (PROFILE + r"\AppData\Local", Reason.STRUCTURAL),
        (r"C:\Windows\Temp\x", Reason.PROTECTED),
        (PROFILE + r"\.ssh\cache", Reason.PROTECTED),
        (r"D:\data\NPKI\x", Reason.PROTECTED),
        (r"D:\mnt\Users\carol\AppData\Roaming", Reason.STRUCTURAL),  # layout-discovered profile
        (r"D:\mnt\Users\carol\AppData", Reason.STRUCTURAL),
    ],
)
def test_protection_refusals(path: str, reason: Reason) -> None:
    fs = FakeFs()
    fs.add(path, is_dir=True, file_id="id-1")
    v = check(fs, item(path, files=0, logical=0))
    assert v.reason is reason, v


def test_profile_from_layout_gets_protected_entries() -> None:
    path = r"D:\mnt\Users\carol\AppData\Roaming\Microsoft\Protect\cache"
    fs = FakeFs()
    fs.add(path, is_dir=True, file_id="id-1")
    assert check(fs, item(path, files=0, logical=0)).reason is Reason.PROTECTED


def test_protected_file_targets() -> None:
    for name, reason in (("key.pem", Reason.PROTECTED), ("x.txt", None)):
        path = PROJ + "\\" + name
        fs = FakeFs()
        fs.add(path, size=1, file_id="id-1")
        it = item(path, kind="file", logical=1, source="unmatched", rule_ids=())
        assert check(fs, it).reason is reason
    root_file = r"C:\pagefile.sys"
    fs = FakeFs()
    fs.add(root_file, size=1, file_id="id-1")
    it = item(root_file, kind="file", logical=1, source="unmatched", rule_ids=())
    assert check(fs, it).reason is Reason.DRIVE_ROOT


def test_protected_descendant_probe() -> None:
    target = PROFILE + r"\proj"
    fs = FakeFs()
    fs.add(target, is_dir=True, file_id="id-1")
    fs.extra.add(r"C:\users\alice\proj\stadv-tool")
    it = item(target, files=0, logical=0, source="unmatched", rule_ids=())
    g = Guard(make_ctx(PROFILE, tool=(r"C:\Users\alice\proj\stadv-tool",)), RULES, fs.probe())
    v = g.check(it)
    assert v.reason is Reason.CONTAINS_PROTECTED and v.detail == "protected:tool"
    fs.extra.clear()
    assert g.check(it).ok


def test_sync_roots() -> None:
    fs = pyc_fs()
    assert check(fs, sync=(PROJ,)).reason is Reason.SYNC_ROOT_CHANGED
    assert check(fs, item(PYC, sync_root=True), sync=(PROJ,)).ok
    fs.extra.add(PROJ + r"\.stfolder")
    g = guard(fs)
    assert g.check(item(PYC)).reason is Reason.SYNC_ROOT_CHANGED
    assert g.check(item(PYC)).reason is Reason.SYNC_ROOT_CHANGED  # cached marker probe
    assert g.check(item(PYC, sync_root=True)).ok


# --- step 4: re-walk --------------------------------------------------------------------------


def test_rule_lookup() -> None:
    assert check(pyc_fs(), item(PYC, rule_ids=("gone.rule",))).reason is Reason.RULE_UNKNOWN
    assert check(pyc_fs(), item(PYC, rule_ids=())).reason is Reason.RULE_UNKNOWN
    assert check(pyc_fs(), item(PYC, source="unmatched", rule_ids=())).ok


@pytest.mark.parametrize(
    ("setup", "reason"),
    [
        (
            lambda fs: fs.add(PYC + r"\cloud.pyc", attrs=FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS),
            Reason.PLACEHOLDER_INSIDE,
        ),
        (
            lambda fs: fs.add(
                PYC + r"\j",
                attrs=FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_REPARSE_POINT,
                tag=IO_REPARSE_TAG_MOUNT_POINT,
            ),
            Reason.LINK_INSIDE,
        ),
        (
            lambda fs: fs.add(
                PYC + r"\w.pyc", attrs=0x20 | FILE_ATTRIBUTE_REPARSE_POINT, tag=IO_REPARSE_TAG_WOF
            ),
            Reason.LINK_INSIDE,
        ),
        (lambda fs: fs.add(PYC + r"\sub\.git", is_dir=True), Reason.GIT_INSIDE),
        (lambda fs: fs.add(PYC + r"\.dropbox", size=1), Reason.SYNC_ROOT_CHANGED),
        (lambda fs: fs.add(PYC + r"\NPKI", is_dir=True), Reason.CONTAINS_PROTECTED),
        (lambda fs: fs.add(PYC + r"\disk.vhdx", size=1), Reason.CONTAINS_PROTECTED),
        (lambda fs: fs.add(PYC + r"\id.pem", size=1), Reason.CONTAINS_PROTECTED),
        (lambda fs: fs.add(PYC + "\\" + "x" * 230, size=1), Reason.PATH_TOO_LONG),
        (lambda fs: fs.unreadable.add(PYC.casefold()), Reason.UNREADABLE),
    ],
)
def test_walk_refusals(setup: object, reason: Reason) -> None:
    fs = pyc_fs()
    setup(fs)  # type: ignore[operator]
    assert check(fs).reason is reason


def test_long_target_path() -> None:
    path = PROJ + "\\" + "d" * 250 + r"\__pycache__"
    fs = FakeFs()
    fs.add(path, is_dir=True, file_id="id-1")
    assert check(fs, item(path)).reason is Reason.PATH_TOO_LONG


def test_key_files_inside_package_trees_are_allowed() -> None:
    nm = PROJ + r"\node_modules"
    fs = FakeFs()
    fs.add(nm, is_dir=True, file_id="id-1")
    fs.add(nm + r"\pkg\test\cert.pem", size=1)
    idle = {"dev.node_modules": rule("dev.node_modules")}
    it = item(nm, rule_ids=("dev.node_modules",), logical=1)
    assert guard(fs, rules=idle).check(it).ok
    # a venv marker or a vendor folder next to go.mod also makes a package tree
    venv = PROJ + r"\env"
    fs = FakeFs()
    fs.add(venv, is_dir=True, file_id="id-1")
    fs.add(venv + r"\pyvenv.cfg", size=1)
    fs.add(venv + r"\lib\x\cert.pem", size=1)
    it = item(venv, files=2, logical=2, source="unmatched", rule_ids=())
    assert check(fs, it).ok
    vend = PROJ + r"\vendor"
    for marker, expected in (("go.mod", None), ("README", Reason.CONTAINS_PROTECTED)):
        fs = FakeFs()
        fs.add(PROJ + "\\" + marker, size=1)
        fs.add(vend, is_dir=True, file_id="id-1")
        fs.add(vend + r"\m\k.key", size=1)
        it = item(vend, files=1, logical=1, source="unmatched", rule_ids=())
        assert check(fs, it).reason is expected
    # a vendor folder inside the target whose parent holds composer.json
    fs = FakeFs()
    fs.add(PROJ + r"\app", is_dir=True, file_id="id-1")
    fs.add(PROJ + r"\app\composer.json", size=1)
    fs.add(PROJ + r"\app\vendor\lib\k.ppk", size=1)
    fs.add(PROJ + r"\app\other\k.ppk", size=1)
    it = item(PROJ + r"\app", files=3, logical=3, source="unmatched", rule_ids=())
    assert check(fs, it).reason is Reason.CONTAINS_PROTECTED  # other\k.ppk is not packaged
    fs.remove(PROJ + r"\app\other")
    it = item(PROJ + r"\app", files=2, logical=2, source="unmatched", rule_ids=())
    assert check(fs, it).ok
    # cargo registry pair in the path
    reg = PROFILE + r"\.cargo\registry\cache"
    fs = FakeFs()
    fs.add(reg, is_dir=True, file_id="id-1")
    fs.add(reg + r"\c\t.key", size=1)
    assert check(fs, item(reg, source="unmatched", rule_ids=(), logical=1)).ok


def test_budget() -> None:
    fs = pyc_fs()
    for i in range(5):
        fs.add(PYC + rf"\f{i}.pyc", size=1)
    it = item(PYC, files=6, logical=15)
    tight = Guard(make_ctx(PROFILE), RULES, fs.probe(), Budget(max_entries=3))
    v = tight.check(it)
    assert v.reason is Reason.BUDGET_EXCEEDED and "entries" in v.detail
    fs.tick_step = 5.0
    slow = Guard(make_ctx(PROFILE), RULES, fs.probe(), Budget(max_seconds=8.0))
    v = slow.check(it)
    assert v.reason is Reason.BUDGET_EXCEEDED and " s" in v.detail


# --- rule conditions --------------------------------------------------------------------------


def test_min_age() -> None:
    rules = {"dev.pycache": rule("dev.pycache", min_age_hours=48)}
    assert guard(pyc_fs(), rules=rules).check(item(PYC)).ok
    young = (NOW_S - 3 * 3600) * 10**9
    fs = pyc_fs(mtime=young)
    assert guard(fs, rules=rules).check(item(PYC)).reason is Reason.TOO_RECENT
    fs = FakeFs()
    fs.add(PYC, is_dir=True, file_id="id-1")
    fs.entries[PYC.casefold()] = dataclasses.replace(fs.entries[PYC.casefold()], mtime_ns=None)  # type: ignore[arg-type]
    v = guard(fs, rules=rules).check(item(PYC, files=0, logical=0))
    assert v.reason is Reason.TOO_RECENT


def test_contents_targets_skip_locked_files() -> None:
    temp = PROFILE + r"\AppData\Local\Temp"
    f = temp + r"\old.tmp"
    fs = FakeFs()
    fs.add(f, size=3, file_id="id-1")
    it = item(f, kind="file", logical=3, rule_ids=("windows.user_temp",))
    assert check(fs, it).ok
    fs.locked.add(f.casefold())
    assert check(fs, it).reason is Reason.LOCKED
    d = temp + r"\dir"
    fs = FakeFs()
    fs.add(d, is_dir=True, file_id="id-1")
    fs.add(d + r"\in-use.log", size=3)
    it = item(d, logical=3, rule_ids=("windows.user_temp",))
    assert check(fs, it).ok
    fs.locked.add((d + r"\in-use.log").casefold())
    assert check(fs, it).reason is Reason.LOCKED
    # locks are only probed for contents rules
    assert check(
        fs,
        dataclasses.replace(
            it,
            target=dataclasses.replace(
                it.target,
                finding=dataclasses.replace(it.target.finding, source="unmatched", rule_ids=()),
            ),
        ),
    ).ok


def test_project_idle_days() -> None:
    nm = PROJ + r"\node_modules"
    rules = {"dev.node_modules": rule("dev.node_modules", project_idle_days=90)}
    it = item(nm, rule_ids=("dev.node_modules",), files=0, logical=0)

    def fs_with(sibling_mtime: int) -> FakeFs:
        fs = FakeFs()
        fs.add(nm, is_dir=True, file_id="id-1", mtime=(NOW_S - 5) * 10**9)  # the branch itself
        fs.add(PROJ + r"\package.json", size=1, mtime=sibling_mtime)
        return fs

    assert guard(fs_with(OLD_NS), rules=rules).check(it).changed  # nm mtime after scan start
    assert guard(fs_with(OLD_NS), rules=rules).check(it).reason is None
    recent = (NOW_S - 2 * 86_400) * 10**9
    assert guard(fs_with(recent), rules=rules).check(it).reason is Reason.PROJECT_ACTIVE
    fs = fs_with(OLD_NS)
    fs.unreadable.add(PROJ.casefold())
    assert guard(fs, rules=rules).check(it).reason is Reason.UNREADABLE


def test_project_idle_days_of_a_child_dirs_item_measures_the_project() -> None:
    """``unit: child_dirs`` (ADR-0011): the target is ``<proj>\\lib\\big``; the project is
    ``<proj>`` (as the engine measured it), not the matched ``lib`` folder."""
    lib_rule = dataclasses.replace(
        RULES["dev.node_modules"],
        id="t.lib",
        unit=Unit.CHILD_DIRS,
        conditions=Conditions(project_idle_days=30),
        match=dataclasses.replace(RULES["dev.node_modules"].match, dir_name=(("lib",),)),
    )
    target = PROJ + r"\lib\big"
    it = item(target, rule_ids=("t.lib",), files=0, logical=0)
    recent = (NOW_S - 2 * 86_400) * 10**9

    def fs_with(readme: int, sibling: int) -> FakeFs:
        fs = FakeFs()
        fs.add(target, is_dir=True, file_id="id-1")
        fs.add(PROJ + r"\readme.md", size=1, mtime=readme)
        fs.add(PROJ + r"\lib\other", is_dir=True, mtime=sibling)
        return fs

    rules = {"t.lib": lib_rule}
    assert guard(fs_with(OLD_NS, OLD_NS), rules=rules).check(it).ok
    # The project was edited after the scan: the item is refused.
    assert guard(fs_with(recent, OLD_NS), rules=rules).check(it).reason is Reason.PROJECT_ACTIVE
    # A sibling inside the matched folder is the branch itself, as at scan time.
    assert guard(fs_with(OLD_NS, recent), rules=rules).check(it).ok


def test_project_idle_unknown_and_two_segment_names() -> None:
    cache = PROJ + r"\.yarn\cache"
    yarn = dataclasses.replace(
        RULES["dev.node_modules"],
        id="t.yarn",
        conditions=Conditions(project_idle_days=30),
        match=dataclasses.replace(
            RULES["dev.node_modules"].match, dir_name=((".yarn", "cache"), ("x",))
        ),
    )
    fs = FakeFs()
    fs.add(cache, is_dir=True, file_id="id-1")
    fs.add(PROJ + r"\.yarn\recent.txt", size=1, mtime=(NOW_S - 86_400) * 10**9)  # inside the branch
    it = item(cache, rule_ids=("t.yarn",), files=0, logical=0)
    g = guard(fs, rules={"t.yarn": yarn})
    assert g.check(it).ok  # the project is C:\Users\alice\proj; .yarn is the branch
    # nothing known about the project: not idle (fail closed)
    fs.entries[PROJ.casefold()] = dataclasses.replace(fs.entries[PROJ.casefold()], mtime_ns=None)  # type: ignore[arg-type]
    fs.kids[PROJ.casefold()] = [(PROJ + r"\.yarn").casefold()]
    assert g.check(it).reason is Reason.PROJECT_ACTIVE
    # the project folder vanished from its parent listing
    fs.entries.pop(PROJ.casefold())
    assert guard(fs, rules={"t.yarn": yarn}).check(it).reason is Reason.MISSING


def test_path_lexists_real(tmp_path: object) -> None:
    from pathlib import Path

    p = Path(str(tmp_path)) / "x"
    assert not path_lexists(str(p))
    p.write_text("1")
    assert path_lexists(str(p))
