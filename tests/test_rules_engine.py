"""The judge over in-memory trees with the real catalog (DESIGN §6.1-§6.5). Pure: no I/O."""

from __future__ import annotations

import dataclasses
import json
import sys
from collections.abc import Sequence

import pytest

from fixtures.system import NOW_NS, make_ctx
from fixtures.trees import DAY_NS, TreeBuilder
from storage_advisor.core.models import DirFlags, FileFlags, FindingRecord
from storage_advisor.rules.context import JudgeContext
from storage_advisor.rules.engine import Judgement, judge
from storage_advisor.rules.loader import load_builtin_rules
from storage_advisor.rules.matchers import compile_rules
from storage_advisor.rules.model import Rule
from storage_advisor.rules.schema import validate_document
from storage_advisor.rules.tree import TreeView

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows paths and catalog")

PROFILE = r"C:\Users\alice"
MIB = 1024 * 1024
_CATALOG = [r for r in load_builtin_rules() if "windows" in r.platforms]


def catalog(**changes: dict[str, object]) -> list[Rule]:
    """The Windows catalog; ``changes`` maps rule ids (dots as ``__``) to field updates."""
    out: list[Rule] = []
    for r in _CATALOG:
        upd = changes.get(r.id.replace(".", "__"))
        out.append(dataclasses.replace(r, **upd) if upd else r)
    return out


def user_rules(doc: dict[str, object]) -> list[Rule]:
    rules, _ = validate_document({"schema_version": 1, **doc}, origin="user:test.yaml")
    return rules


def run(
    tree: TreeView,
    ctx: JudgeContext | None = None,
    rules: Sequence[Rule] | None = None,
    **kw: int,
) -> tuple[Judgement, dict[str, FindingRecord]]:
    ctx = ctx or make_ctx(PROFILE)
    compiled, failures = compile_rules(list(rules if rules is not None else _CATALOG), ctx)
    j = judge(tree, compiled, ctx, failures=failures, **kw)
    by_path: dict[str, FindingRecord] = {}
    for r in j.records:
        if r.target_kind == "dir":
            path = tree.dirs[r.target_id].path
        else:
            path = tree.file_path(tree.files[r.target_id])
        assert path not in by_path, f"two findings for {path}"
        by_path[path[len(tree.dirs[tree.root_id or 1].path) :].lstrip("\\") or "."] = r
    return j, by_path


def ids(r: FindingRecord) -> list[str]:
    return json.loads(r.rule_ids) if r.rule_ids else []


def profile_tree() -> TreeBuilder:
    """A scan of the profile root with the usual AppData skeleton."""
    b = TreeBuilder(PROFILE)
    for sub in ("AppData/Local", "AppData/LocalLow", "AppData/Roaming", "Downloads", "Documents"):
        b.d(sub)
    return b


# --- dev artifacts ------------------------------------------------------------------------------


def test_pycache_and_tool_caches_are_safe_default_selected() -> None:
    b = profile_tree()
    b.f("code/app/__pycache__/m.cpython-313.pyc", alloc=8192)
    b.f("code/app/__pycache__/inner/__pycache__/x.pyc")  # nested: subsumed by the outer one
    b.f("code/app/.mypy_cache/3.13/a.json")
    b.f("code/app/.ruff_cache/0.1/x")
    b.f("code/app/.pytest_cache/v/cache/nodeids")
    _, f = run(b.build())
    for name in ("__pycache__", ".mypy_cache", ".ruff_cache", ".pytest_cache"):
        r = f[rf"code\app\{name}"]
        assert (r.source, r.risk, r.selectable, r.default_selected, r.bulk_ok) == (
            "rule",
            "safe",
            1,
            1,
            1,
        )
    assert r"code\app\__pycache__\inner\__pycache__" not in f


def _node_project(b: TreeBuilder, rel: str, *, lock: bool = True, size_mb: int = 60) -> None:
    b.f(f"{rel}/package.json", mtime_ns=NOW_NS - 200 * DAY_NS)
    if lock:
        b.f(f"{rel}/package-lock.json", mtime_ns=NOW_NS - 200 * DAY_NS)
    b.d(f"{rel}/node_modules/left-pad", alloc=size_mb * MIB, mtime_ns=NOW_NS - 200 * DAY_NS)
    b.f(f"{rel}/src/index.js", mtime_ns=NOW_NS - 120 * DAY_NS)


def test_node_modules_needs_marker_size_and_idle_project() -> None:
    b = profile_tree()
    _node_project(b, "code/idle")
    _node_project(b, "code/nolock", lock=False)
    _node_project(b, "code/small", size_mb=10)
    _node_project(b, "code/busy")
    b.f("code/busy/src/today.js", mtime_ns=NOW_NS - DAY_NS)
    b.d("code/nomarker/node_modules/x", alloc=60 * MIB)
    _, f = run(b.build())
    idle = f[r"code\idle\node_modules"]
    assert (idle.risk, idle.selectable, idle.default_selected, idle.bulk_ok) == (
        "likely_safe",
        1,
        0,
        1,
    )
    assert f[r"code\nolock\node_modules"].risk == "review"  # no lock file: unconfirmed
    assert not f[r"code\nolock\node_modules"].bulk_ok
    for rel in (
        r"code\small\node_modules",
        r"code\busy\node_modules",
        r"code\nomarker\node_modules",
    ):
        assert rel not in f


def test_node_modules_inside_electron_resources_app_never_matches() -> None:
    b = profile_tree()
    _node_project(b, "AppData/Local/Programs/SomeApp/resources/app")
    _node_project(b, "AppData/Roaming/npm")
    _, f = run(b.build())
    assert not [k for k in f if k.endswith("node_modules")]


def test_venv_with_and_without_lock() -> None:
    b = profile_tree()
    b.f("code/locked/uv.lock")
    b.f("code/locked/.venv/pyvenv.cfg")
    b.d("code/locked/.venv/Lib/site-packages/mod", alloc=5 * MIB)
    b.f("code/loose/.venv/pyvenv.cfg")
    b.f("code/notvenv/.venv/readme.txt")
    _, f = run(b.build())
    assert f[r"code\locked\.venv"].risk == "likely_safe"
    assert f[r"code\loose\.venv"].risk == "review"
    assert r"code\notvenv\.venv" not in f


def test_cargo_target_with_tag_is_specific_and_generic_tag_is_a_fallback() -> None:
    b = profile_tree()
    b.f("code/rs/Cargo.toml")
    b.tag("code/rs/target")
    b.d("code/rs/target/debug", alloc=40 * MIB)
    b.d("code/plain/target", alloc=MIB)  # no tag: not matched
    b.f("code/plain/Cargo.toml")
    b.tag("other/somecache")
    _, f = run(b.build())
    rs = f[r"code\rs\target"]
    assert ids(rs) == ["dev.cargo_target"]
    assert rs.risk == "likely_safe"
    assert r"code\plain\target" not in f
    assert ids(f[r"other\somecache"]) == ["generic.cachedir_tag"]
    assert f[r"other\somecache"].risk == "likely_safe"


def test_hf_hub_is_split_per_model_and_generic_tag_yields() -> None:
    b = profile_tree()
    b.tag(".cache/huggingface/hub")
    b.d(".cache/huggingface/hub/models--org--big", alloc=900 * MIB)
    b.d(".cache/huggingface/hub/datasets--org--set", alloc=100 * MIB)
    _, f = run(b.build())
    hub = r".cache\huggingface\hub"
    assert hub not in f
    for child in ("models--org--big", "datasets--org--set"):
        r = f[rf"{hub}\{child}"]
        assert (ids(r), r.risk, r.selectable, r.default_selected, r.bulk_ok) == (
            ["ml.hf_hub"],
            "review",
            1,
            0,
            0,
        )


# --- templates ----------------------------------------------------------------------------------


def _temp_tree() -> TreeBuilder:
    b = profile_tree()
    b.f("AppData/Local/Temp/old.tmp", mtime_ns=NOW_NS - 3 * DAY_NS)
    b.f("AppData/Local/Temp/fresh.tmp", mtime_ns=NOW_NS - 3_600 * 1_000_000_000)
    b.f("AppData/Local/Temp/olddir/x.bin", mtime_ns=NOW_NS - 5 * DAY_NS)
    return b


def test_temp_contents_respects_the_48_hour_window() -> None:
    _, f = run(_temp_tree().build())
    temp = r"AppData\Local\Temp"
    assert temp not in f  # the TEMP folder itself is never a target
    assert f[rf"{temp}\old.tmp"].default_selected == 1
    assert f[rf"{temp}\olddir"].default_selected == 1
    assert rf"{temp}\fresh.tmp" not in f


@pytest.mark.parametrize(
    ("temp", "code"),
    [
        ("C:\\", "drive_root"),
        ("D:\\", "drive_root"),
        (PROFILE, "protected_location"),
        ("", "unset"),
        (None, "unset"),
        (r"C:\Temp", "too_shallow"),
        (r"relative\temp", "not_absolute"),
        (r"\\server\share\temp", "not_local"),
        (PROFILE + r"\AppData", "protected_location"),
    ],
)
def test_temp_misconfiguration_disables_the_rule(temp: str | None, code: str) -> None:
    j, f = run(_temp_tree().build(), make_ctx(PROFILE, temp=temp))
    assert not any(k.startswith(r"AppData\Local\Temp\\") for k in f)
    notice = [n for n in j.notices if "windows.user_temp" in n.message]
    assert notice and notice[0].code == f"rule_disabled:{code}"


def test_relocated_cache_is_capped_at_likely_safe() -> None:
    b = profile_tree()
    b.d("caches/pip/http", alloc=MIB)
    b.d("AppData/Local/pip/Cache/http", alloc=MIB)
    ctx = make_ctx(PROFILE, env={"PIP_CACHE_DIR": PROFILE + r"\caches\pip"})
    _, f = run(b.build(), ctx)
    r = f[r"caches\pip"]
    assert (r.risk, r.default_selected) == ("likely_safe", 0)
    assert r"AppData\Local\pip\Cache" not in f  # the default location is not used then
    _, f2 = run(b.build())
    assert f2[r"AppData\Local\pip\Cache"].default_selected == 1


def test_relocated_cache_without_its_marker_does_not_match() -> None:
    b = profile_tree()
    b.d("caches/pip/random", alloc=MIB)
    ctx = make_ctx(PROFILE, env={"PIP_CACHE_DIR": PROFILE + r"\caches\pip"})
    _, f = run(b.build(), ctx)
    assert r"caches\pip" not in f


def test_rule_root_at_a_known_folder_is_refused() -> None:
    rules = user_rules(
        {
            "rules": [
                {
                    "id": "mine.everything",
                    "name": {"en": "All local app data"},
                    "category": "app",
                    "platforms": ["windows"],
                    "risk": "safe",
                    "default_selected": True,
                    "target": "contents",
                    "match": {"kind": "path", "paths": ["${LOCALAPPDATA}"]},
                    "action": "trash",
                    "added_in": "0.1.0",
                    "verified_on": ["test"],
                }
            ]
        }
    )
    b = profile_tree()
    b.f("AppData/Local/SomeApp/data.db")
    j, f = run(b.build(), rules=[*_CATALOG, *rules])
    assert r"AppData\Local\SomeApp" not in f
    assert any("mine.everything" in n.message for n in j.notices)


# --- protection ---------------------------------------------------------------------------------


def test_structural_folders_are_protected_and_never_selectable() -> None:
    b = profile_tree()
    b.d("AppData/Local/Packages")
    b.d("AppData/Local/Programs")
    _, f = run(b.build())
    for rel in (
        "AppData",
        r"AppData\Local",
        r"AppData\LocalLow",
        r"AppData\Roaming",
        r"AppData\Local\Packages",
        r"AppData\Local\Programs",
        "Downloads",
        "Documents",
        ".",
    ):
        r = f[rel]
        assert (r.source, r.risk, r.action, r.selectable) == (
            "structural",
            "never",
            "explain_only",
            0,
        )


def test_npki_and_credentials_are_protected_with_their_subtrees() -> None:
    b = profile_tree()
    b.f("AppData/LocalLow/NPKI/yessign/USER/cert.der")
    b.f("Documents/backup/NPKI/signCert.der")  # protected by name anywhere
    b.f(".ssh/id_ed25519")
    b.f("AppData/Roaming/Microsoft/Protect/S-1-5/key")
    b.f("AppData/LocalLow/NPKI/__pycache__/x.pyc")  # a rule match inside: not emitted
    _, f = run(b.build())
    for rel in (
        r"AppData\LocalLow\NPKI",
        r"Documents\backup\NPKI",
        ".ssh",
        r"AppData\Roaming\Microsoft\Protect",
    ):
        r = f[rel]
        assert (r.source, r.risk, r.selectable) == ("protected", "never", 0)
    assert r"AppData\LocalLow\NPKI\__pycache__" not in f
    # Ancestors of protected folders are not selectable either (unmatched or rule).
    assert f[r"Documents\backup\NPKI"].block_reason == "protected:credentials"


def test_virtual_disk_protects_its_ancestors() -> None:
    b = profile_tree()
    b.f("code/vm/.venv/pyvenv.cfg")
    b.f("code/vm/uv.lock")
    b.f("code/vm/.venv/disk.vhdx", alloc=2 * MIB)
    b.f("mail/archive.pst")
    _, f = run(b.build())
    venv = f[r"code\vm\.venv"]
    assert (venv.selectable, venv.bulk_ok, venv.block_reason) == (0, 0, "contains_protected")
    assert f[r"code\vm\.venv\disk.vhdx"].source == "protected"
    assert f[r"mail\archive.pst"].block_reason == "protected:mail_data"


def test_windows_temp_inside_windir_is_shown_as_protected_guidance() -> None:
    b = TreeBuilder("C:\\")
    b.f("Windows/Temp/x.tmp", alloc=10 * MIB)
    b.f("Windows/System32/kernel32.dll")
    b.f("Program Files/App/__pycache__/m.pyc")
    b.f("pagefile.sys", alloc=50 * MIB)
    b.f("hiberfil.sys", alloc=40 * MIB)
    _, f = run(b.build(), make_ctx(PROFILE))
    assert f["Windows"].source == "structural"  # known folder: structural wins
    r = f[r"Windows\Temp"]
    assert (r.source, ids(r), r.block_reason) == (
        "protected",
        ["windows.windows_temp"],
        "protected:system",
    )
    assert f["Program Files"].source == "structural"
    assert r"Program Files\App\__pycache__" not in f
    assert f["pagefile.sys"].block_reason == "protected:paging_file"
    assert f["hiberfil.sys"].block_reason == "protected:hibernation_file"
    assert f["."].source == "structural"


def test_tool_folder_is_protected() -> None:
    b = profile_tree()
    b.f("AppData/Local/stadv/scan.db")
    ctx = make_ctx(PROFILE, tool=(PROFILE + r"\AppData\Local\stadv",))
    _, f = run(b.build(), ctx)
    assert f[r"AppData\Local\stadv"].block_reason == "protected:tool"


# --- sync roots, cloud, incomplete listings -----------------------------------------------------


def test_sync_root_items_are_demoted() -> None:
    b = profile_tree()
    b.d("Dropbox", flags=int(DirFlags.CLOUD_TAGGED))
    b.f("Dropbox/proj/__pycache__/m.pyc")
    b.f("Synced/.stfolder/x")
    b.f("Synced/proj/__pycache__/m.pyc")
    _, f = run(b.build())
    assert f["Dropbox"].source == "structural"
    assert f["Synced"].source == "structural"  # Syncthing marker
    for rel in (r"Dropbox\proj\__pycache__", r"Synced\proj\__pycache__"):
        r = f[rel]
        assert (r.risk, r.sync_root, r.default_selected, r.bulk_ok, r.selectable) == (
            "review",
            1,
            0,
            0,
            1,
        )


def test_context_sync_root_from_registry_is_structural() -> None:
    b = profile_tree()
    b.f("Cloud/proj/__pycache__/m.pyc")
    _, f = run(b.build(), make_ctx(PROFILE, sync=(PROFILE + r"\Cloud",)))
    assert f["Cloud"].source == "structural"
    assert f[r"Cloud\proj\__pycache__"].sync_root == 1


def test_cloud_placeholders_and_incomplete_listings_block_selection() -> None:
    b = profile_tree()
    b.f("code/a/.venv/pyvenv.cfg")
    b.f("code/a/uv.lock")
    b.f("code/a/.venv/online-only.bin", flags=int(FileFlags.CLOUD))
    b.f("code/b/.venv/pyvenv.cfg")
    b.f("code/b/uv.lock")
    b.d("code/b/.venv/locked", flags=int(DirFlags.DENIED))
    _, f = run(b.build())
    assert f[r"code\a\.venv"].block_reason == "cloud_placeholder"
    assert f[r"code\b\.venv"].block_reason == "incomplete_listing"
    assert not f[r"code\a\.venv"].selectable and not f[r"code\b\.venv"].selectable


def test_reparse_target_is_not_selectable() -> None:
    b = profile_tree()
    b.d("code/x/node_modules", flags=int(DirFlags.REPARSE))
    b.f("code/x/__pycache__/m.pyc")
    b.d("code/y/__pycache__", flags=int(DirFlags.REPARSE))
    _, f = run(b.build())
    assert f[r"code\y\__pycache__"].block_reason == "reparse_point"
    assert f[r"code\y\__pycache__"].selectable == 0


# --- merge, subsumption, actions ----------------------------------------------------------------


def test_strictest_rule_wins_and_never_blocks_descendants() -> None:
    never = user_rules(
        {
            "rules": [
                {
                    "id": "mine.keep_venvs",
                    "name": {"en": "Keep my venvs"},
                    "category": "dev",
                    "platforms": ["windows"],
                    "risk": "never",
                    "target": "dir",
                    "match": {"kind": "project_artifact", "dir_name": ".venv"},
                    "action": "explain_only",
                    "added_in": "0.1.0",
                    "verified_on": ["test"],
                }
            ]
        }
    )
    b = profile_tree()
    b.f("code/p/uv.lock")
    b.f("code/p/.venv/pyvenv.cfg")
    b.f("code/p/.venv/Lib/__pycache__/x.pyc")
    _, f = run(b.build(), rules=[*_CATALOG, *never])
    r = f[r"code\p\.venv"]
    assert (r.risk, r.action, r.selectable) == ("never", "explain_only", 0)
    assert ids(r)[0] == "mine.keep_venvs"
    assert r"code\p\.venv\Lib\__pycache__" not in f


def test_inner_review_item_makes_the_outer_target_review() -> None:
    b = profile_tree()
    b.f("code/p/uv.lock")
    b.f("code/p/.venv/pyvenv.cfg")
    b.f("code/p/.venv/proj/.venv/pyvenv.cfg")  # an inner venv without a lock: review
    _, f = run(b.build())
    r = f[r"code\p\.venv"]
    assert r.risk == "likely_safe"  # outermost_only: inner .venv never matches
    b2 = profile_tree()
    b2.f("code/q/__pycache__/x.pyc")
    b2.f("code/q/__pycache__/nested/.venv/pyvenv.cfg")
    _, f2 = run(b2.build())
    q = f2[r"code\q\__pycache__"]
    assert (q.risk, q.default_selected) == ("review", 0)
    assert ids(q) == ["dev.pycache", "dev.venv"]


def test_native_command_and_admin_rules_are_advisory() -> None:
    b = profile_tree()
    b.d("AppData/Local/pnpm/store/v3", alloc=30 * MIB)
    b.f("AppData/Local/pnpm/store/v3/proj/__pycache__/x.pyc")
    b.d("AppData/Local/Docker/wsl/data")
    b.f("AppData/Local/Docker/wsl/data/ext4.vhdx", alloc=100 * MIB)
    _, f = run(b.build())
    pnpm = f[r"AppData\Local\pnpm\store"]
    assert (pnpm.action, pnpm.selectable) == ("native_command", 0)
    # advisory targets do not swallow what is below them
    assert r"AppData\Local\pnpm\store\v3\proj\__pycache__" in f
    docker = f[r"AppData\Local\Docker\wsl"]
    assert (docker.action, docker.selectable, docker.block_reason) == (
        "native_command",
        0,
        "contains_protected",
    )


def test_scan_root_is_never_a_rule_target() -> None:
    b = TreeBuilder(PROFILE + r"\code\p\__pycache__")
    b.f("m.pyc")
    _, f = run(b.build())
    assert "." not in f or f["."].source != "rule"


def test_disabled_korea_rules_only_match_when_enabled() -> None:
    b = profile_tree()
    b.d("AppData/Local/Kakao/KakaoTalk/users/abc/chat_data", alloc=200 * MIB)
    _, f = run(b.build())
    path = r"AppData\Local\Kakao\KakaoTalk\users\abc\chat_data"
    assert path not in f or f[path].source == "unmatched"
    _, f2 = run(b.build(), rules=catalog(korea__kakaotalk_chat_data={"enabled": True}))
    r = f2[path]
    assert (ids(r), r.risk, r.default_selected, r.bulk_ok) == (
        ["korea.kakaotalk_chat_data"],
        "review",
        0,
        0,
    )


def test_downloads_installers_by_age() -> None:
    b = profile_tree()
    b.f("Downloads/old-setup.exe", mtime_ns=NOW_NS - 60 * DAY_NS)
    b.f("Downloads/new-setup.msi", mtime_ns=NOW_NS - 2 * DAY_NS)
    b.f("Downloads/photo.jpg", mtime_ns=NOW_NS - 60 * DAY_NS)
    _, f = run(b.build())
    assert f[r"Downloads\old-setup.exe"].risk == "review"
    assert r"Downloads\new-setup.msi" not in f
    assert r"Downloads\photo.jpg" not in f


# --- unmatched residual -------------------------------------------------------------------------


def test_large_unexplained_folders_are_reported_as_unmatched() -> None:
    b = profile_tree()
    b.d("games/BigGame/data", alloc=3 * 1024 * MIB)
    b.d("games/Small", alloc=10 * MIB)
    b.f("code/p/package.json")
    b.d("code/p/assets", alloc=2 * 1024 * MIB)
    b.f("code/p/__pycache__/x.pyc")
    _, f = run(b.build())
    r = f[r"games\BigGame\data"]
    assert (r.source, r.risk, r.selectable, r.default_selected, r.bulk_ok) == (
        "unmatched",
        "review",
        1,
        0,
        0,
    )
    assert "games" not in f and r"games\BigGame" not in f  # only the deepest folder
    assert f[r"code\p\assets"].source == "unmatched"
    assert r"code\p" not in f  # holds a rule target: not residue as a whole
    _, f2 = run(b.build(), unmatched_min_alloc=4 * 1024 * MIB)
    assert r"games\BigGame\data" not in f2


def test_totals_count_trash_findings_per_risk() -> None:
    b = profile_tree()
    b.f("code/a/__pycache__/x.pyc", alloc=8192)
    b.f("code/b/__pycache__/x.pyc", alloc=4096)
    j, _ = run(b.build())
    assert j.totals["safe"].count == 2
    assert j.totals["safe"].reclaim == 12288
    assert j.totals["safe"].default_selected_reclaim == 12288
    assert j.structural > 0


# --- snapshot of the selectable / default-selected sets -----------------------------------------

_SNAPSHOT = {
    r"AppData\Local\Temp\old.tmp": ("safe", 1, 1),
    r"AppData\Local\pip\Cache": ("safe", 1, 1),
    r"AppData\Local\Google\Chrome\User Data\Default\Cache\Cache_Data": ("safe", 1, 1),
    r"AppData\Local\Google\Chrome\User Data\Profile 1\GPUCache": ("safe", 1, 1),
    r"AppData\Local\uv\cache": ("likely_safe", 1, 0),
    r"AppData\Local\CrashDumps\app.dmp": ("safe", 1, 0),  # not default-selected (review)
    r"code\web\node_modules": ("likely_safe", 1, 0),
    r"code\py\.venv": ("review", 1, 0),
    r"code\py\__pycache__": ("safe", 1, 1),
    r"code\rs\target": ("likely_safe", 1, 0),
    r".cache\huggingface\hub\models--a--b": ("review", 1, 0),
    r".gradle\caches": ("likely_safe", 1, 0),
    r"Downloads\setup.exe": ("review", 1, 0),
}


def test_snapshot_of_selectable_and_default_selected_sets() -> None:
    """Rule changes must update this snapshot on purpose (DESIGN §12)."""
    b = profile_tree()
    old = NOW_NS - 200 * DAY_NS
    b.f("AppData/Local/Temp/old.tmp", mtime_ns=old)
    b.d("AppData/Local/pip/Cache/http", alloc=MIB)
    b.d("AppData/Local/Google/Chrome/User Data/Default/Cache/Cache_Data", alloc=MIB)
    b.d("AppData/Local/Google/Chrome/User Data/Profile 1/GPUCache", alloc=MIB)
    b.f("AppData/Local/uv/cache/CACHEDIR.TAG", size=43)
    b.tree.cachedir_tags.add(b.d("AppData/Local/uv/cache").id)
    b.f("AppData/Local/CrashDumps/app.dmp", mtime_ns=old)
    _node_project(b, "code/web")
    b.f("code/py/.venv/pyvenv.cfg")
    b.f("code/py/__pycache__/m.pyc")
    b.f("code/rs/Cargo.toml")
    b.tag("code/rs/target")
    b.d(".cache/huggingface/hub/models--a--b", alloc=MIB)
    b.d(".gradle/caches/modules-2", alloc=MIB)
    b.f("Downloads/setup.exe", mtime_ns=old)
    b.f("AppData/LocalLow/NPKI/cert.der")
    _, f = run(b.build())
    got = {
        k: (r.risk, r.selectable, r.default_selected) for k, r in f.items() if r.source == "rule"
    }
    assert got == _SNAPSHOT
