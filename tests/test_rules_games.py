"""Game launcher and cache rules, ``unit: child_dirs`` for ``project_artifact`` and the
``marker_dir`` match (ADR-0011). Pure: in-memory trees only."""

from __future__ import annotations

import copy
import json
import sys
from typing import Any

import pytest

from fixtures.system import NOW_NS, make_ctx
from fixtures.trees import DAY_NS, TreeBuilder
from storage_advisor.core.models import FindingAction, FindingRecord, Risk
from storage_advisor.rules.engine import judge
from storage_advisor.rules.loader import load_builtin_rules
from storage_advisor.rules.matchers import compile_rules
from storage_advisor.rules.model import Category, MatchKind, Rule, Unit
from storage_advisor.rules.schema import RuleSchemaError, validate_document
from storage_advisor.rules.tree import TreeView

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows paths and catalog")

PROFILE = r"C:\Users\alice"
GIB = 1 << 30
CATALOG = [r for r in load_builtin_rules() if "windows" in r.platforms]
BY_ID = {r.id: r for r in CATALOG}


def run(
    tree: TreeView, rules: list[Rule] | None = None, root: str = "D:\\"
) -> dict[str, FindingRecord]:
    ctx = make_ctx(PROFILE, scan_root=root)
    compiled, failures = compile_rules(rules if rules is not None else CATALOG, ctx)
    j = judge(tree, compiled, ctx, failures=failures)
    out: dict[str, FindingRecord] = {}
    for r in j.records:
        path = (
            tree.dirs[r.target_id].path
            if r.target_kind == "dir"
            else tree.file_path(tree.files[r.target_id])
        )
        out[path] = r
    return out


def ids(r: FindingRecord) -> list[str]:
    return json.loads(r.rule_ids) if r.rule_ids else []


BASE: dict[str, Any] = {
    "id": "me.games",
    "name": {"en": "Games"},
    "category": "game",
    "platforms": ["windows"],
    "risk": "review",
    "target": "dir",
    "match": {"kind": "marker_dir", "contains_any": [".egstore"]},
    "action": "explain_only",
    "added_in": "0.0.1",
    "verified_on": ["test"],
}


def user(**changes: Any) -> list[Rule]:
    rule = copy.deepcopy(BASE)
    for k, v in changes.items():
        rule[k] = v
    rules, _ = validate_document({"schema_version": 1, "rules": [rule]}, origin="user:t.yaml")
    return rules


# --- schema -----------------------------------------------------------------------------------


def test_marker_dir_rule_is_valid() -> None:
    (r,) = user()
    assert r.match.kind is MatchKind.MARKER_DIR and r.match.contains_any == (".egstore",)
    assert r.category is Category.GAME


@pytest.mark.parametrize(
    ("changes", "fragment"),
    [
        ({"action": "trash"}, "marker_dir match needs action"),
        ({"risk": "never"}, "marker_dir match needs action"),
        ({"match": {"kind": "marker_dir"}}, "needs 'contains_any'"),
        ({"match": {"kind": "marker_dir", "contains_any": []}}, "must not be empty"),
        ({"match": {"kind": "marker_dir", "contains_any": ["*.info"]}}, "literal names"),
        ({"match": {"kind": "marker_dir", "contains_any": ["x"], "dir_name": "y"}}, "unknown"),
        ({"target": "contents"}, "needs target: dir"),
        ({"unit": "child_dirs"}, "path or project_artifact"),
    ],
)
def test_invalid_marker_and_unit_rules(changes: dict[str, Any], fragment: str) -> None:
    with pytest.raises(RuleSchemaError, match=fragment):
        user(**changes)


def test_child_dirs_project_artifact_is_valid() -> None:
    (r,) = user(
        unit="child_dirs",
        match={"kind": "project_artifact", "dir_name": "steamapps/common"},
    )
    assert r.unit is Unit.CHILD_DIRS and r.match.dir_name == (("steamapps", "common"),)


# --- catalog ----------------------------------------------------------------------------------


def test_game_rules_are_explain_only_and_caches_ship_disabled() -> None:
    games = [r for r in CATALOG if r.id.startswith("game.") or r.id.startswith("cache.")]
    assert {r.id for r in games} == {
        "game.steam",
        "game.epic",
        "game.battlenet",
        "game.riot",
        "game.ea",
        "game.ubisoft",
        "game.gog",
        "game.xbox",
        "game.steam_shadercache",
        "game.steam_downloading",
        "cache.nvidia_dx",
        "cache.amd_dx",
    }
    for r in games:
        assert r.risk is Risk.REVIEW and not r.default_selected, r.id
        if r.action is FindingAction.TRASH:
            assert not r.enabled, r.id  # unverified paths (catalog README)
        else:
            assert r.action is FindingAction.EXPLAIN_ONLY and r.enabled, r.id
            assert r.references, r.id


# --- matching ---------------------------------------------------------------------------------


def launcher_drive() -> TreeBuilder:
    b = TreeBuilder("D:\\")
    b.f("SteamLibrary/steamapps/common/Elden Ring/data.bdt", alloc=50 * GIB)
    b.f("SteamLibrary/steamapps/common/Hades/x.pak", alloc=GIB)
    b.f("SteamLibrary/steamapps/appmanifest_1.acf")
    b.f("Epic Games/Fortnite/.egstore/m.manifest")
    b.f("Epic Games/Fortnite/pak.ucas", alloc=20 * GIB)
    b.f("Epic Games/Launcher/launcher.exe", alloc=GIB)
    b.f("Blizzard/Diablo IV/.build.info")
    b.f("Blizzard/Diablo IV/data.idx", alloc=GIB)
    b.f("Riot Games/VALORANT/live/game.pak", alloc=GIB)
    b.f("Riot Games/Riot Client/client.exe")
    b.f("EA/Apex/__Installer/installerdata.xml")
    b.f("EA/Apex/apex.vpk", alloc=GIB)
    b.f("Ubisoft/Ubisoft Game Launcher/games/Anno/anno.forge", alloc=GIB)
    b.f("GOG Games/Witcher 3/goggame-1.info")
    b.f("Apps/GOG Galaxy/Games/Cyberpunk/x.archive", alloc=GIB)
    b.f("XboxGames/Halo/Content/halo.pak", alloc=GIB)
    b.f("XboxGames/GameSave/state.dat")
    return b


def test_launcher_games_are_one_explained_item_each() -> None:
    out = run(launcher_drive().build())
    expected = {
        r"D:\SteamLibrary\steamapps\common\Elden Ring": "game.steam",
        r"D:\SteamLibrary\steamapps\common\Hades": "game.steam",
        r"D:\Epic Games\Fortnite": "game.epic",
        r"D:\Blizzard\Diablo IV": "game.battlenet",
        r"D:\Riot Games\VALORANT": "game.riot",
        r"D:\Riot Games\Riot Client": "game.riot",
        r"D:\EA\Apex": "game.ea",
        r"D:\Ubisoft\Ubisoft Game Launcher\games\Anno": "game.ubisoft",
        r"D:\GOG Games\Witcher 3": "game.gog",
        r"D:\Apps\GOG Galaxy\Games\Cyberpunk": "game.gog",
        r"D:\XboxGames\Halo": "game.xbox",
    }
    for path, rule_id in expected.items():
        r = out[path]
        assert ids(r) == [rule_id], path
        assert (r.source, r.risk, r.action, r.selectable) == ("rule", "review", "explain_only", 0)
    for not_game in (
        r"D:\Epic Games\Launcher",  # no .egstore
        r"D:\XboxGames\GameSave",  # no Content folder
        r"D:\SteamLibrary\steamapps\common",
        r"D:\SteamLibrary",
    ):
        assert not_game not in out or not ids(out[not_game]), not_game


def test_game_folders_are_not_unexplained_residue() -> None:
    out = run(launcher_drive().build())
    unmatched = {p for p, r in out.items() if r.source == "unmatched"}
    assert unmatched == {r"D:\Epic Games\Launcher"}  # the launcher itself: no marker


def test_steam_game_in_program_files_is_protected_guidance() -> None:
    b = TreeBuilder("C:\\")
    b.f("Program Files (x86)/Steam/steamapps/common/Portal/p.vpk", alloc=GIB)
    out = run(b.build(), root="C:\\")
    r = out[r"C:\Program Files (x86)\Steam\steamapps\common\Portal"]
    assert (r.source, r.risk, r.selectable) == ("protected", "never", 0)
    assert ids(r) == ["game.steam"]


def test_child_dirs_conditions_and_contains_apply_per_child() -> None:
    rules = user(
        id="me.big",
        unit="child_dirs",
        risk="likely_safe",
        action="trash",
        match={"kind": "project_artifact", "dir_name": "lib", "contains_any": ["keep.me"]},
        conditions={"min_size_mb": 100, "project_idle_days": 30},
    )
    b = TreeBuilder(r"C:\Users\alice\work")
    old = NOW_NS - 90 * DAY_NS
    b.f("proj/lib/big/keep.me", mtime_ns=old)
    b.f("proj/lib/big/blob", alloc=200 << 20, mtime_ns=old)
    b.f("proj/lib/small/keep.me", mtime_ns=old)
    b.f("proj/lib/nomarker/blob", alloc=200 << 20, mtime_ns=old)
    b.f("proj/readme", mtime_ns=old)
    out = run(b.build(), rules, root=r"C:\Users\alice\work")
    hits = {p for p, r in out.items() if ids(r) == ["me.big"]}
    assert hits == {r"C:\Users\alice\work\proj\lib\big"}
    assert out[r"C:\Users\alice\work\proj\lib\big"].selectable == 1
    # A recently used project: no child is matched (project_idle_days via the branch).
    b2 = TreeBuilder(r"C:\Users\alice\work")
    b2.f("proj/lib/big/keep.me", mtime_ns=old)
    b2.f("proj/lib/big/blob", alloc=200 << 20, mtime_ns=old)
    b2.f("proj/src/main.c", mtime_ns=NOW_NS - DAY_NS)
    out2 = run(b2.build(), rules, root=r"C:\Users\alice\work")
    assert not any(ids(r) == ["me.big"] for r in out2.values())


def test_marker_dir_exclude_ancestors_and_conditions() -> None:
    rules = user(
        match={
            "kind": "marker_dir",
            "contains_any": [".egstore"],
            "exclude_ancestors": ["**/Backups"],
        },
        conditions={"min_size_mb": 1},
    )
    b = TreeBuilder("D:\\")
    b.f("Games/A/.egstore/m", alloc=2 << 20)
    b.f("Backups/B/.egstore/m", alloc=2 << 20)
    b.f("Games/Tiny/.egstore/m", alloc=4096)
    b.d(".egstore")  # in the scan root itself: the root is never a target
    out = run(b.build(), rules)
    hits = {p for p, r in out.items() if ids(r) == ["me.games"]}
    assert hits == {r"D:\Games\A"}


def test_marker_dir_inside_a_trash_target_only_makes_it_stricter() -> None:
    b = TreeBuilder(r"C:\Users\alice")
    for sub in ("AppData/Local", "AppData/LocalLow", "AppData/Roaming"):
        b.d(sub)
    old = NOW_NS - 200 * DAY_NS
    b.f("code/web/package.json", mtime_ns=old)
    b.f("code/web/package-lock.json", mtime_ns=old)
    b.f("code/web/node_modules/pkg/.build.info", mtime_ns=old)
    b.f("code/web/node_modules/pkg/x.js", alloc=60 << 20, mtime_ns=old)
    out = run(b.build(), root=PROFILE)
    r = out[r"C:\Users\alice\code\web\node_modules"]
    assert r.risk == "review" and r.bulk_ok == 0 and r.default_selected == 0
    assert "game.battlenet" in ids(r)


def test_never_child_dirs_rule_covers_a_root_inside_a_child() -> None:
    rules = user(
        id="me.vault",
        risk="never",
        unit="child_dirs",
        match={"kind": "project_artifact", "dir_name": "vaults"},
    )
    root = r"C:\Users\alice\vaults\personal\sub"
    pyc = rf"{root}\code\__pycache__"

    def tree() -> TreeView:
        b = TreeBuilder(root)
        b.f("code/__pycache__/m.pyc", mtime_ns=NOW_NS - 200 * DAY_NS)
        return b.build()

    assert run(tree(), CATALOG, root=root)[pyc].selectable == 1
    assert pyc not in run(tree(), rules + CATALOG, root=root)  # covered: never emitted
    # A scan of the matched folder itself is covered too (the strict side).
    vaults = r"C:\Users\alice\vaults"
    b2 = TreeBuilder(vaults)
    b2.f("code/__pycache__/m.pyc", mtime_ns=NOW_NS - 200 * DAY_NS)
    assert rf"{vaults}\code\__pycache__" not in run(b2.build(), rules + CATALOG, root=vaults)


def test_enabled_caches_match_their_folders() -> None:
    import dataclasses

    enabled = [
        dataclasses.replace(r, enabled=True) if r.category is Category.GAME else r for r in CATALOG
    ]
    b = TreeBuilder(r"C:\Users\alice")
    for sub in ("AppData/Local", "AppData/LocalLow", "AppData/Roaming"):
        b.d(sub)
    old = NOW_NS - 3 * DAY_NS
    b.f("AppData/Local/NVIDIA/DXCache/a.bin", mtime_ns=old)
    b.f("AppData/LocalLow/NVIDIA/PerDriverVersion/DXCache/b.bin", mtime_ns=old)
    b.f("AppData/Local/NVIDIA/DXCache/new.bin", mtime_ns=NOW_NS)
    b.f("AppData/Local/AMD/DxCache/c.bin", mtime_ns=old)
    out = run(b.build(), enabled, root=PROFILE)
    nv = {p for p, r in out.items() if ids(r) == ["cache.nvidia_dx"]}
    assert nv == {
        r"C:\Users\alice\AppData\Local\NVIDIA\DXCache\a.bin",
        r"C:\Users\alice\AppData\LocalLow\NVIDIA\PerDriverVersion\DXCache\b.bin",
    }
    assert ids(out[r"C:\Users\alice\AppData\Local\AMD\DxCache\c.bin"]) == ["cache.amd_dx"]
    d = TreeBuilder("D:\\")
    d.f("SteamLibrary/steamapps/shadercache/1/x.bin", alloc=GIB)
    d.f("SteamLibrary/steamapps/downloading/2/y.bin", alloc=GIB)
    out_d = run(d.build(), enabled)
    assert ids(out_d[r"D:\SteamLibrary\steamapps\shadercache"]) == ["game.steam_shadercache"]
    assert ids(out_d[r"D:\SteamLibrary\steamapps\downloading"]) == ["game.steam_downloading"]
    assert out_d[r"D:\SteamLibrary\steamapps\shadercache"].selectable == 1


# --- overrides and user-file compatibility (review findings 8, 9) ------------------------------


def _write_user(data: Any, name: str, text: str) -> None:
    from storage_advisor.rules.loader import USER_RULES_DIR

    folder = data / USER_RULES_DIR
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(text, encoding="utf-8")


def test_overrides_are_validated_again(tmp_path: Any) -> None:
    from storage_advisor.rules.loader import load_rules

    _write_user(
        tmp_path,
        "o.yaml",
        "schema_version: 1\noverrides:\n"
        "  - {rule_id: game.epic, risk: never}\n"
        "  - {rule_id: dev.pycache, risk: never}\n",
    )
    rs = load_rules(tmp_path, platform="windows")
    assert rs.by_id["game.epic"].risk is Risk.REVIEW  # refused: never marker rules
    refused = [n for n in rs.notices if n.code == "override_refused"]
    assert len(refused) == 1 and "game.epic" in refused[0].message
    pyc = rs.by_id["dev.pycache"]
    assert pyc.risk is Risk.NEVER and pyc.action is FindingAction.EXPLAIN_ONLY


def test_cachedir_child_dirs_in_a_user_file_keeps_the_file(tmp_path: Any) -> None:
    from storage_advisor.rules.loader import load_rules

    _write_user(
        tmp_path,
        "u.yaml",
        """schema_version: 1
rules:
  - id: me.tagged
    name: {en: "Tagged"}
    category: dev
    platforms: [windows]
    risk: review
    target: dir
    unit: child_dirs
    match: {kind: cachedir_tag, dir_name: cache}
    action: trash
    added_in: "0.0.1"
    verified_on: ["t"]
  - id: me.vault
    name: {en: "Vault"}
    category: app
    platforms: [windows]
    risk: never
    target: dir
    match: {kind: project_artifact, dir_name: vault}
    action: explain_only
    added_in: "0.0.1"
    verified_on: ["t"]
""",
    )
    rs = load_rules(tmp_path, platform="windows")
    assert rs.by_id["me.vault"].risk is Risk.NEVER  # the never rule did not disappear
    assert rs.by_id["me.tagged"].unit is Unit.SELF
    assert [n.code for n in rs.notices] == ["user_rule_adjusted"]


def test_builtin_cachedir_child_dirs_is_still_refused() -> None:
    doc = {
        "schema_version": 1,
        "rules": [
            {
                **BASE,
                "id": "x.tag",
                "name": {"en": "T", "ko": "T"},
                "regeneration_note": {"en": "n", "ko": "n"},
                "unit": "child_dirs",
                "action": "trash",
                "match": {"kind": "cachedir_tag", "dir_name": "c"},
            }
        ],
    }
    with pytest.raises(RuleSchemaError, match="path or project_artifact"):
        validate_document(doc, origin="builtin")


def test_never_child_dirs_rule_still_covers_files_in_the_folder() -> None:
    rules = user(
        id="me.vault",
        risk="never",
        unit="child_dirs",
        match={"kind": "project_artifact", "dir_name": "vault"},
    ) + user(
        id="me.tmp",
        risk="safe",
        action="trash",
        target="file",
        match={"kind": "file_pattern", "in": ["${USERPROFILE}/vault"], "names": ["*.tmp"]},
    )
    b = TreeBuilder(PROFILE)
    for sub in ("AppData/Local", "AppData/LocalLow", "AppData/Roaming"):
        b.d(sub)
    b.f("vault/notes.tmp", mtime_ns=NOW_NS - 200 * DAY_NS)
    b.f("vault/sub/key.dat")
    out = run(b.build(), rules, root=PROFILE)
    vault = out[rf"{PROFILE}\vault"]
    assert (vault.risk, vault.selectable) == ("never", 0)
    assert rf"{PROFILE}\vault\notes.tmp" not in out  # covered by the never folder
    assert rf"{PROFILE}\vault\sub" not in out


def test_a_never_marker_rule_would_cover_a_root_holding_the_marker() -> None:
    """Defence in depth for ``_never_covers_root`` (the schema forbids such a rule)."""
    import dataclasses

    from storage_advisor.rules.engine import _never_covers_root

    ctx = make_ctx(PROFILE, scan_root="D:\\")
    (cr,), _ = compile_rules(user(), ctx)
    never = dataclasses.replace(cr, risk=Risk.NEVER)
    b = TreeBuilder(r"D:\Games\Fortnite")
    b.d(".egstore")
    assert _never_covers_root(b.build(), [never])
    plain = TreeBuilder(r"D:\Games\Other")
    plain.f("x.bin")
    assert not _never_covers_root(plain.build(), [never])
    assert not _never_covers_root(b.build(), [cr])  # review: not a never rule
