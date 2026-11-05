"""Regression tests for the M2 safety review (probes turned into tests). Pure unless noted.

Each test names the review finding it guards. Trees are in memory; contexts are fakes.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Sequence
from pathlib import Path

import pytest

from fixtures.system import NOW_NS, fake_known_folders, make_ctx
from fixtures.trees import DAY_NS, TreeBuilder
from storage_advisor.core import paths
from storage_advisor.core.models import FindingRecord
from storage_advisor.rules import context, keys
from storage_advisor.rules.context import JudgeContext, gather_context
from storage_advisor.rules.engine import Judgement, judge
from storage_advisor.rules.loader import load_builtin_rules
from storage_advisor.rules.matchers import compile_rules
from storage_advisor.rules.model import Rule
from storage_advisor.rules.schema import validate_document
from storage_advisor.rules.tree import TreeView
from test_store_writer import preflight

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows paths and catalog")

PROFILE = r"C:\Users\alice"
MIB = 1 << 20
GIB = 1 << 30
CAT = [r for r in load_builtin_rules() if "windows" in r.platforms]


def run(
    tree: TreeView, ctx: JudgeContext | None = None, rules: Sequence[Rule] | None = None
) -> tuple[Judgement, dict[str, FindingRecord]]:
    ctx = ctx or make_ctx(PROFILE)
    compiled, failures = compile_rules(list(rules if rules is not None else CAT), ctx)
    j = judge(tree, compiled, ctx, failures=failures)
    root = tree.dirs[tree.root_id or 1].path
    out: dict[str, FindingRecord] = {}
    for r in j.records:
        p = (
            tree.dirs[r.target_id].path
            if r.target_kind == "dir"
            else tree.file_path(tree.files[r.target_id])
        )
        out[p[len(root) :].lstrip("\\") or "."] = r
    return j, out


def user(rules: list[dict[str, object]]) -> list[Rule]:
    parsed, _ = validate_document({"schema_version": 1, "rules": rules}, origin="user:x.yaml")
    return parsed


def user_rule(rule_id: str, risk: str, match: dict[str, object], **kw: object) -> dict[str, object]:
    base: dict[str, object] = {
        "id": rule_id,
        "name": {"en": "x"},
        "category": "app",
        "platforms": ["windows"],
        "risk": risk,
        "target": "dir",
        "action": "trash" if risk != "never" else "explain_only",
        "added_in": "0.1.0",
        "verified_on": ["me"],
        "match": match,
    }
    if risk == "safe":
        base["default_selected"] = True
    base.update(kw)
    return base


def profile_tree(root: str = PROFILE) -> TreeBuilder:
    b = TreeBuilder(root)
    for s in ("AppData/Local", "AppData/Roaming", "AppData/LocalLow", "Documents", "Downloads"):
        b.d(s)
    return b


# --- 1. INetCache Office folders ----------------------------------------------------------------


def test_inetcache_outlook_word_mso_are_protected_and_ie_cache_needs_age() -> None:
    b = profile_tree()
    inet = "AppData/Local/Microsoft/Windows/INetCache"
    b.f(f"{inet}/Content.Outlook/AB12CD34/Contract_edited.docx", alloc=2 * MIB)
    b.f(f"{inet}/Content.Word/~WRL0001.tmp", alloc=MIB)
    b.f(f"{inet}/Content.MSO/x.tmp")
    b.f(f"{inet}/IE/OLD12345/page.htm", mtime_ns=NOW_NS - 30 * DAY_NS)
    b.f(f"{inet}/IE/NEW12345/page.htm", mtime_ns=NOW_NS - DAY_NS)
    _, out = run(b.build())
    w = inet.replace("/", "\\")
    for sub in ("Content.Outlook", "Content.Word", "Content.MSO"):
        r = out[rf"{w}\{sub}"]
        assert (r.source, r.selectable, r.block_reason) == ("protected", 0, "protected:office_data")
    assert out[rf"{w}\IE\OLD12345"].risk == "likely_safe"
    assert rf"{w}\IE\NEW12345" not in out


# --- 2. junctioned profile ----------------------------------------------------------------------


def _junction_tree() -> TreeView:
    b = TreeBuilder(r"D:\Users\alice")
    b.f(".ssh/id_ed25519")
    b.f("AppData/Roaming/Microsoft/Protect/S-1-5-21/key")
    b.f("AppData/Roaming/big.bin", alloc=2 * GIB)
    b.d("AppData/Local")
    b.f("Documents/thesis/data.bin", alloc=3 * GIB)
    return b.build()


def _assert_profile_protected(out: dict[str, FindingRecord]) -> None:
    assert out[".ssh"].source == "protected"
    assert out[r"AppData\Roaming\Microsoft\Protect"].source == "protected"
    for rel in (".", "AppData", r"AppData\Roaming", r"AppData\Local"):
        assert out[rel].source == "structural", rel
    assert not any(r.selectable for k, r in out.items() if k.startswith("AppData"))


def test_junctioned_profile_is_canonicalized(monkeypatch: pytest.MonkeyPatch) -> None:
    """C:\\Users is a junction to D:\\Users: configured paths are remapped to the tree's
    canonical keys, so every layer still applies (and Documents stays structural)."""
    monkeypatch.setattr(context, "known_folders_provider", lambda: fake_known_folders(PROFILE))
    monkeypatch.setattr(
        context,
        "canonical_provider",
        lambda p: "D:" + p[2:] if p.casefold().startswith(r"c:\users") else p,
    )
    ctx = gather_context(env={"USERPROFILE": PROFILE}, now_ns=NOW_NS)
    assert ctx.reconciled
    assert ctx.profile_key == r"d:\users\alice"
    assert ctx.known_key("LocalAppData") == r"d:\users\alice\appdata\local"
    assert ctx.known_key("Windows") == r"c:\windows"
    _, out = run(_junction_tree(), ctx)
    _assert_profile_protected(out)
    assert out["Documents"].source == "structural"


def test_profile_layout_is_recognised_without_the_context() -> None:
    """Defence in depth: even with an unaligned context, a folder holding AppData\\Roaming
    is treated as a profile root."""
    _, out = run(_junction_tree(), make_ctx(PROFILE, scan_root=r"D:\Users\alice"))
    _assert_profile_protected(out)


def test_scan_inside_appdata_of_an_unknown_profile() -> None:
    b = TreeBuilder(r"D:\Users\alice\AppData\Roaming")
    b.f("Microsoft/Protect/S-1-5/key")
    b.f("Microsoft/Crypto/RSA/k")
    _, out = run(b.build(), make_ctx(PROFILE))
    assert out[r"Microsoft\Protect"].source == "protected"
    assert out["."].source == "structural"


def test_unreconciled_profile_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(context, "known_folders_provider", lambda: fake_known_folders(PROFILE))
    monkeypatch.setattr(context, "canonical_provider", lambda p: None)
    ctx = gather_context(env={"USERPROFILE": PROFILE}, now_ns=NOW_NS)
    assert not ctx.reconciled
    b = profile_tree()
    b.f("code/__pycache__/x.pyc")
    b.d("games/big", alloc=3 * GIB)
    j, out = run(b.build(), ctx)
    assert {r.source for r in out.values()} <= {"structural", "protected"}
    assert any(n.code == "profile_unreconciled" for n in j.notices)


# --- 3. sync markers above the scan root --------------------------------------------------------


def test_sync_marker_above_the_scan_root(monkeypatch: pytest.MonkeyPatch) -> None:
    probed: list[str] = []

    def exists(p: str) -> bool:
        probed.append(p)
        return p.casefold() == r"c:\sync\.stfolder"

    monkeypatch.setattr(context, "entry_exists_provider", exists)
    ctx = gather_context(preflight=preflight(r"C:\Sync\proj"), now_ns=NOW_NS)
    assert r"c:\sync" in ctx.sync_root_keys
    assert all(p.casefold().startswith(r"c:\sync") or len(p) < 30 for p in probed)
    b = TreeBuilder(r"C:\Sync\proj")
    b.f("pkg/__pycache__/m.cpython-313.pyc", alloc=MIB)
    _, out = run(b.build(), ctx)
    r = out[r"pkg\__pycache__"]
    assert (r.sync_root, r.default_selected, r.bulk_ok, r.risk) == (1, 0, 0, "review")


def test_ancestor_probe_stops_at_known_sync_roots(monkeypatch: pytest.MonkeyPatch) -> None:
    probed: list[str] = []
    monkeypatch.setattr(context, "entry_exists_provider", lambda p: probed.append(p) or False)
    monkeypatch.setattr(context, "sync_roots_provider", lambda: [r"C:\Cloud"])
    gather_context(preflight=preflight(r"C:\Cloud\a\b"), now_ns=NOW_NS)
    assert all(not p.casefold().startswith(r"c:\cloud\.") for p in probed)
    assert all(not p.casefold().startswith("c:\\.") for p in probed)  # stopped at the root


def test_real_entry_probe(tmp_path: Path) -> None:
    (tmp_path / ".stfolder").mkdir()
    assert context._entry_exists(paths.join(str(tmp_path), ".stfolder"))
    assert not context._entry_exists(paths.join(str(tmp_path), ".dropbox"))


@pytest.mark.parametrize("marker", [".dropbox", ".dropbox.cache", ".tmp.drivedownload"])
def test_more_sync_markers_in_the_tree(marker: str) -> None:
    b = profile_tree()
    b.f(f"Box/{marker}/x")
    b.f("Box/p/__pycache__/m.pyc")
    _, out = run(b.build())
    assert out["Box"].source == "structural"
    assert out[r"Box\p\__pycache__"].sync_root == 1


# --- 4. user rules cannot loosen built-ins -----------------------------------------------------


def test_user_rule_does_not_make_the_generic_tag_rule_yield() -> None:
    b = profile_tree()
    b.tag("AppData/Local/sometool/cache")
    b.f("AppData/Local/sometool/cache/x.bin", alloc=10 * MIB)
    rules = CAT + user(
        [
            user_rule(
                "me.tool", "safe", {"kind": "path", "paths": ["${LOCALAPPDATA}/sometool/cache"]}
            )
        ]
    )
    _, out = run(b.build(), rules=rules)
    r = out[r"AppData\Local\sometool\cache"]
    assert (r.risk, r.default_selected, r.bulk_ok) == ("likely_safe", 0, 0)


def test_user_rule_cannot_swallow_a_builtin_advisory_target() -> None:
    b = profile_tree()
    b.d(".ollama/models/manifests")
    b.f(".ollama/models/blobs/sha256-aaa", alloc=4 * GIB)
    rules = CAT + user(
        [user_rule("me.ollama", "safe", {"kind": "path", "paths": ["${USERPROFILE}/.ollama"]})]
    )
    _, out = run(b.build(), rules=rules)
    r = out[".ollama"]
    assert (r.risk, r.default_selected, r.bulk_ok) == ("review", 0, 0)
    assert "ml.ollama_models" in r.rule_ids


def test_generic_tag_matches_are_never_bulk() -> None:
    b = profile_tree()
    b.tag("other/somecache")
    _, out = run(b.build())
    r = out[r"other\somecache"]
    assert (r.risk, r.selectable, r.bulk_ok) == ("likely_safe", 1, 0)


# --- 5. never rules above the scan root ---------------------------------------------------------


def test_never_rule_above_the_scan_root_covers_everything() -> None:
    never = user(
        [user_rule("me.keep", "never", {"kind": "path", "paths": ["${DOCUMENTS}/Precious"]})]
    )
    for root in (PROFILE + r"\Documents\Precious\proj", PROFILE + r"\Documents\Precious"):
        b = TreeBuilder(root)
        b.f("pkg/__pycache__/m.cpython-313.pyc", alloc=MIB)
        b.f("bigdata/blob.bin", alloc=2 * GIB)
        _, out = run(b.build(), make_ctx(PROFILE, scan_root=root), CAT + never)
        assert not [k for k, r in out.items() if r.source in ("rule", "unmatched")], root
    b2 = TreeBuilder(PROFILE + r"\Documents")
    b2.f("Precious/proj/pkg/__pycache__/m.cpython-313.pyc", alloc=MIB)
    b2.f("Precious/proj/bigdata/blob.bin", alloc=2 * GIB)
    _, out2 = run(b2.build(), make_ctx(PROFILE), CAT + never)
    assert not any(k.startswith("Precious\\") for k in out2)


def test_never_artifact_rule_above_the_scan_root() -> None:
    never = user(
        [user_rule("me.keep_venvs", "never", {"kind": "project_artifact", "dir_name": ".venv"})]
    )
    root = PROFILE + r"\code\p\.venv\Lib"
    b = TreeBuilder(root)
    b.f("site-packages/__pycache__/x.pyc")
    _, out = run(b.build(), make_ctx(PROFILE), CAT + never)
    assert not [k for k, r in out.items() if r.source == "rule"]


# --- 6. TEMP relocation -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("temp", "code"),
    [
        (PROFILE + r"\Documents\Work", "user_folder"),
        (PROFILE + r"\Desktop\tmp", "user_folder"),
        (PROFILE + r"\Projects\Temp", "user_folder"),
        (r"C:\Users\ALICE~1\AppData\Local\Temp", "short_name"),
    ],
)
def test_temp_in_user_folders_or_short_names_is_refused(temp: str, code: str) -> None:
    b = profile_tree()
    b.f("Documents/Work/ClientA/report.docx", alloc=5 * MIB)
    j, out = run(b.build(), make_ctx(PROFILE, temp=temp))
    assert not [k for k, r in out.items() if r.source == "rule"]
    assert any(n.code == f"rule_disabled:{code}" for n in j.notices)


def test_relocated_temp_outside_the_profile_is_review_only() -> None:
    b = TreeBuilder(r"C:\Scratch")
    b.f("Temp/old/a.bin", mtime_ns=NOW_NS - 5 * DAY_NS)
    _, out = run(b.build(), make_ctx(PROFILE, temp=r"C:\Scratch\Temp"))
    r = out[r"Temp\old"]
    assert (r.risk, r.default_selected, r.bulk_ok, r.selectable) == ("review", 0, 0, 1)


def test_short_name_temp_is_never_expanded(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(p: object) -> str:
        raise AssertionError("GetLongPathNameW must not be called")

    monkeypatch.setattr(paths, "expand_long_name", boom)
    monkeypatch.setattr(context, "user_env_provider", lambda n: r"C:\Users\USER~1\Temp")
    ctx = gather_context(now_ns=NOW_NS)
    assert ctx.templates.user_env["TEMP"] == r"C:\Users\USER~1\Temp"


# --- 7. the install folder is protected ---------------------------------------------------------


def test_install_folders_are_tool_folders() -> None:
    ctx = gather_context(now_ns=NOW_NS)
    for p in (sys.prefix, sys.base_prefix):
        assert keys.string_key(p) in ctx.tool_dir_keys
    import storage_advisor

    pkg = keys.string_key(os.path.dirname(storage_advisor.__file__))  # noqa: PTH120
    assert pkg in ctx.tool_dir_keys


def test_frozen_exe_folder_is_a_tool_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # PyInstaller onedir: stadv.exe sits one level above sys.prefix (<app>\_internal).
    app = tmp_path / "stadv"
    (app / "_internal").mkdir(parents=True)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(app / "stadv.exe"))
    ctx = gather_context(now_ns=NOW_NS)
    canon = paths.canonical(str(app))
    assert keys.string_key(canon) in ctx.tool_dir_keys


def test_scan_of_dev_does_not_offer_the_running_venv() -> None:
    b = TreeBuilder(r"C:\dev")
    b.f("computer_tracker/uv.lock")
    b.f("computer_tracker/.venv/pyvenv.cfg")
    b.d("computer_tracker/.venv/Lib/site-packages", alloc=100 * MIB)
    b.f("other/uv.lock")
    b.f("other/.venv/pyvenv.cfg")
    ctx = make_ctx(PROFILE, tool=(r"C:\dev\computer_tracker\.venv",))
    _, out = run(b.build(), ctx)
    venv = out[r"computer_tracker\.venv"]
    assert (venv.source, venv.selectable, venv.block_reason) == ("protected", 0, "protected:tool")
    assert out[r"other\.venv"].selectable == 1


# --- 8. editor extensions -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "base",
    [
        ".vscode/extensions",
        ".vscode-insiders/extensions",
        ".vscode-server/extensions",
        ".cursor/extensions",
    ],
)
def test_editor_extension_node_modules_never_match(base: str) -> None:
    b = profile_tree()
    old = NOW_NS - 200 * DAY_NS
    b.f(f"{base}/pub.ext-1.2.3/package.json", mtime_ns=old)
    b.f(f"{base}/pub.ext-1.2.3/package-lock.json", mtime_ns=old)
    b.f(f"{base}/pub.ext-1.2.3/node_modules/dep/index.js", alloc=80 * MIB, mtime_ns=old)
    _, out = run(b.build())
    assert not [k for k in out if k.endswith("node_modules")]


# --- extra review items -------------------------------------------------------------------------


def test_crash_dumps_need_a_week_and_are_not_default_selected() -> None:
    b = profile_tree()
    b.f("AppData/Local/CrashDumps/old.dmp", mtime_ns=NOW_NS - 10 * DAY_NS)
    b.f("AppData/Local/CrashDumps/new.dmp", mtime_ns=NOW_NS - 2 * DAY_NS)
    _, out = run(b.build())
    r = out[r"AppData\Local\CrashDumps\old.dmp"]
    assert (r.risk, r.default_selected, r.selectable) == ("safe", 0, 1)
    assert r"AppData\Local\CrashDumps\new.dmp" not in out


@pytest.mark.parametrize(
    "rel",
    [
        "code/vm/disk.avhd",
        "code/vm/disk.qcow2",
        "code/keys/server.pem",
        "code/keys/server.key",
        "code/keys/putty.ppk",
        "Documents/pw.psafe3",
        "Documents/vault.enpassdb",
    ],
)
def test_new_protected_files_block_their_folders(rel: str) -> None:
    b = profile_tree()
    head = rel.rsplit("/", 1)[0]
    b.f(f"{head}/__pycache__/x.pyc")
    b.f(rel)
    b.d(head, alloc=2 * GIB)
    _, out = run(b.build())
    assert out[rel.replace("/", "\\")].source == "protected"
    unmatched = out.get(head.replace("/", "\\"))
    assert unmatched is None or not unmatched.selectable


@pytest.mark.parametrize(
    "rel", ["Documents/GPKI/cert", "Documents/EPKI/cert", "Documents/x.opvault/data"]
)
def test_new_protected_folders(rel: str) -> None:
    b = profile_tree()
    b.f(rel)
    _, out = run(b.build())
    folder = rel.rsplit("/", 1)[0].replace("/", "\\")
    assert out[folder].block_reason == "protected:credentials"


def test_contents_child_is_counted_once() -> None:
    b = profile_tree()
    b.f("AppData/Local/Temp/old/a.bin", alloc=10 * MIB, mtime_ns=NOW_NS - 5 * DAY_NS)
    b.f("AppData/Local/Temp/old/__pycache__/x.pyc", alloc=MIB, mtime_ns=NOW_NS - 5 * DAY_NS)
    j, out = run(b.build())
    assert r"AppData\Local\Temp\old\__pycache__" not in out
    assert j.totals["safe"].count == 1
    assert j.totals["safe"].reclaim == 11 * MIB


def test_protected_items_are_not_grouped_under_a_cache_rule() -> None:
    from storage_advisor.cli.findings_view import group_findings
    from storage_advisor.store.queries import FindingRow

    by_id = {r.id: r for r in CAT}

    def row(fid: int, rule: str) -> FindingRow:
        return FindingRow(
            fid,
            "dir",
            fid,
            rf"C:\x\{fid}",
            "protected",
            (rule,),
            "never",
            "explain_only",
            False,
            False,
            False,
            False,
            1,
            0,
            "protected:tool",
        )

    groups = group_findings([row(1, "dev.venv"), row(2, "windows.windows_temp")], by_id, "en")
    assert sorted(g.key for g in groups) == ["protected", "windows.windows_temp"]


# --- key files inside package trees (coordinator decision, DESIGN §6.6) ---------------------


def _node_project(b: TreeBuilder, rel: str) -> None:
    old = NOW_NS - 200 * DAY_NS
    b.f(f"{rel}/package.json", mtime_ns=old)
    b.f(f"{rel}/package-lock.json", mtime_ns=old)
    b.d(f"{rel}/node_modules/pkg/lib", alloc=60 * MIB, mtime_ns=old)


def test_key_file_in_node_modules_does_not_block_the_artifact() -> None:
    b = profile_tree()
    _node_project(b, "code/web")
    b.f("code/web/node_modules/pkg/test/fixtures/server.key", mtime_ns=NOW_NS - 200 * DAY_NS)
    _, out = run(b.build())
    nm = out[r"code\web\node_modules"]
    assert (nm.risk, nm.selectable, nm.block_reason) == ("likely_safe", 1, None)
    key = out[r"code\web\node_modules\pkg\test\fixtures\server.key"]
    assert (key.source, key.selectable, key.block_reason) == (
        "protected",
        0,
        "protected:credentials",
    )


@pytest.mark.parametrize(("name", "rel"), [("proj", "proj"), ("certs", r"proj\certs")])
def test_key_file_outside_package_trees_blocks_its_ancestors(name: str, rel: str) -> None:
    r"""C:\proj\certs\server.key: neither C:\proj nor C:\proj\certs is selectable (each is
    made a rule target on its own: an outer target would absorb the inner one)."""
    rules = CAT + user(
        [user_rule(f"me.{name}", "likely_safe", {"kind": "project_artifact", "dir_name": name})]
    )
    b = TreeBuilder("C:\\")
    b.f("proj/certs/server.key")
    b.f("proj/readme.txt")
    _, out = run(b.build(), rules=rules)
    r = out[rel]
    assert (r.selectable, r.bulk_ok, r.block_reason) == (0, 0, "contains_protected")
    assert out[r"proj\certs\server.key"].source == "protected"


@pytest.mark.parametrize(
    "rel",
    [
        "code/py/.venv/Lib/site-packages/certifi/tests/x.pem",
        "code/py/.venv/certs/x.pem",  # venv root found by pyvenv.cfg
        "code/go/vendor/mod/x.key",  # vendor with go.mod
        ".cargo/registry/src/crate/tests/x.key",
        "go/pkg/mod/github.com/x/y.ppk",
        ".m2/repository/org/x/test.pem",
        ".gradle/caches/modules-2/x.pem",
    ],
)
def test_soft_key_locations(rel: str) -> None:
    b = profile_tree()
    b.f("code/py/uv.lock")
    b.f("code/py/.venv/pyvenv.cfg")
    b.f("code/go/go.mod")
    b.f(rel)
    j, out = run(b.build())
    assert out[rel.replace("/", "\\")].source == "protected"
    if rel.startswith("code/py/"):
        assert out[r"code\py\.venv"].selectable == 1


def test_strict_cases_inside_package_trees() -> None:
    b = profile_tree()
    _node_project(b, "code/web")
    b.f("code/web/node_modules/pkg/vault.kdbx")
    _node_project(b, "code/web2")
    b.f("code/web2/node_modules/pkg/NPKI/cert.der")
    b.f("code/php/vendor/lib/x.key")  # vendor without go.mod/composer.json: strict
    b.d("code/php/vendor/lib", alloc=MIB)
    _, out = run(b.build())
    assert out[r"code\web\node_modules"].block_reason == "contains_protected"
    assert out[r"code\web2\node_modules"].block_reason == "contains_protected"
    assert out[r"code\php\vendor\lib\x.key"].source == "protected"
    # the strict key makes its folders "dirty": never offered as unmatched residue either
    assert r"code\php\vendor" not in out
