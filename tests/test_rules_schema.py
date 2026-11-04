"""Strict rule validation (DESIGN §6.3) and the shipped catalog."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from storage_advisor.core.models import FindingAction, Risk
from storage_advisor.rules.loader import load_builtin_rules
from storage_advisor.rules.model import MatchKind, Target
from storage_advisor.rules.native import NATIVE_COMMANDS
from storage_advisor.rules.schema import RuleSchemaError, validate_document

BASE: dict[str, Any] = {
    "id": "dev.example",
    "name": {"en": "Example", "ko": "예시"},
    "category": "dev",
    "platforms": ["windows"],
    "risk": "safe",
    "default_selected": True,
    "target": "dir",
    "match": {"kind": "project_artifact", "dir_name": "example"},
    "regeneration_note": {"en": "Rebuilt.", "ko": "다시 만듭니다."},
    "action": "trash",
    "references": ["https://example.org/doc"],
    "added_in": "0.1.0",
}


def doc(**rule_changes: Any) -> dict[str, Any]:
    rule = copy.deepcopy(BASE)
    for k, v in rule_changes.items():
        if v is None:
            rule.pop(k, None)
        else:
            rule[k] = v
    return {"schema_version": 1, "rules": [rule]}


def check(d: dict[str, Any], origin: str = "builtin") -> None:
    validate_document(d, origin=origin)


def test_minimal_rule_is_valid() -> None:
    rules, overrides = validate_document(doc())
    assert rules[0].id == "dev.example"
    assert rules[0].match.dir_name == (("example",),)
    assert overrides == []


@pytest.mark.parametrize(
    ("changes", "fragment"),
    [
        ({"regex": "a.*"}, "unknown key"),
        ({"script": "rm -rf"}, "unknown key"),
        ({"match": {"kind": "project_artifact", "dir_name": "x", "regex": ".*"}}, "unknown key"),
        ({"conditions": {"older_than": 3}}, "unknown key"),
        ({"risk": "dangerous"}, "must be one of"),
        ({"target": "disk"}, "must be one of"),
        ({"unit": "files"}, "must be one of"),
        ({"match": {"kind": "regex", "pattern": ".*"}}, "must be one of"),
        ({"hardlink_role": "both"}, "must be one of"),
        ({"risk": "likely_safe"}, "default_selected: true is only allowed"),
        ({"risk": "never", "default_selected": False}, "risk: never requires action"),
        ({"action": "native_command"}, "needs native_cleanup"),
        ({"native_cleanup": "rm -rf C:\\"}, "not in the allowlist"),
        ({"references": None}, "references or verified_on"),
        ({"references": ["http://insecure.example"]}, "invalid value"),
        ({"name": {"en": "Only English"}}, "ko"),
        ({"regeneration_note": None}, "regeneration_note"),
        ({"id": "NoDots"}, "area.name"),
        ({"platforms": ["windows", "amiga"]}, "subset"),
        ({"added_in": "soon"}, "version"),
        ({"default_selected": "yes"}, "true or false"),
        ({"target": "file"}, "target: file"),
        ({"target": "contents"}, "needs target: dir"),
        (
            {
                "unit": "child_dirs",
                "target": "contents",
                "match": {"kind": "path", "paths": ["${TEMP}"]},
            },
            "child_dirs",
        ),
        ({"requires_closed": ["chrome"]}, "invalid value"),
        ({"name": {"en": "bad\x1b[31m", "ko": "x"}}, "control characters"),
    ],
)
def test_invalid_rules_are_rejected(changes: dict[str, Any], fragment: str) -> None:
    with pytest.raises(RuleSchemaError, match=fragment.replace("(", r"\(")):
        check(doc(**changes))


@pytest.mark.parametrize(
    "pattern",
    [
        "C:/Users/x",  # no template
        "${LOCALAPPDATA}/[a-z]*",  # character classes are not supported
        "${LOCALAPPDATA}/**/cache",  # ** only in exclude_ancestors
        "${LOCALAPPDATA}/../x",
        "${LOCALAPPDATA}//x",
        "${NOPE}/x",
        "${KNOWN:Nope}/x",
        "${env:BAD-NAME}/x",
        "${env:X|C:/fixed}",  # default must be a known folder template
        "${LOCALAPPDATA}x",
        "${LOCALAPPDATA}/a:b",
        "${LOCALAPPDATA}/{a,b}",
    ],
)
def test_bad_path_patterns(pattern: str) -> None:
    match = {"kind": "path", "paths": [pattern], "contains_any": ["m"]}
    with pytest.raises(RuleSchemaError):
        check(doc(match=match, target="dir"))


def test_env_template_requires_structural_markers() -> None:
    match = {"kind": "path", "paths": ["${env:MY_CACHE|${LOCALAPPDATA}/my}"]}
    with pytest.raises(RuleSchemaError, match="structural markers"):
        check(doc(match=match))
    match["contains_any"] = ["index"]
    check(doc(match=match))


@pytest.mark.parametrize("name", ["*", "*.*", "setup.e*", "a/b.exe", "x.[ab]"])
def test_file_pattern_names_need_a_literal_extension(name: str) -> None:
    match = {"kind": "file_pattern", "in": ["${DOWNLOADS}"], "names": [name]}
    with pytest.raises(RuleSchemaError):
        check(doc(match=match, target="file", default_selected=False, risk="review"))


def test_exclude_ancestors_accepts_double_star() -> None:
    match = {
        "kind": "project_artifact",
        "dir_name": "x",
        "exclude_ancestors": ["**/resources/app", "${PROGRAMFILES}/**/x"],
    }
    check(doc(match=match))


def test_overrides_only_in_user_files_and_duplicates_rejected() -> None:
    d = doc()
    d["overrides"] = [{"rule_id": "dev.example", "risk": "safe"}]
    with pytest.raises(RuleSchemaError, match="unknown key"):
        check(d)
    rules, overrides = validate_document(d, origin="user:x.yaml")
    assert overrides[0].risk is Risk.SAFE
    twice = {"schema_version": 1, "rules": [copy.deepcopy(BASE), copy.deepcopy(BASE)]}
    with pytest.raises(RuleSchemaError, match="duplicate"):
        check(twice)
    with pytest.raises(RuleSchemaError, match="schema_version"):
        check({"schema_version": 2, "rules": []})


def test_user_rules_may_be_english_only() -> None:
    rules, _ = validate_document(
        doc(name={"en": "Mine"}, regeneration_note=None), origin="user:mine.yaml"
    )
    assert rules[0].name.ko is None


# --- the shipped catalog -----------------------------------------------------------------------


def test_catalog_is_valid_and_complete() -> None:
    rules = load_builtin_rules()
    assert len(rules) >= 40
    ids = [r.id for r in rules]
    assert len(ids) == len(set(ids))
    for r in rules:
        assert r.references or r.verified_on, r.id
        assert r.name.en and r.name.ko, r.id
        assert r.regeneration_note.en and r.regeneration_note.ko, r.id
        if r.native_cleanup is not None:
            assert r.native_cleanup in NATIVE_COMMANDS
        if r.action is not FindingAction.TRASH:
            assert not r.default_selected
        if r.default_selected:
            assert r.risk is Risk.SAFE


def test_catalog_covers_design_rows() -> None:
    by_id = {r.id: r for r in load_builtin_rules()}
    expected = {
        "windows.user_temp": Risk.SAFE,
        "dev.pycache": Risk.SAFE,
        "dev.pytest_cache": Risk.SAFE,
        "dev.mypy_cache": Risk.SAFE,
        "dev.ruff_cache": Risk.SAFE,
        "dev.pip_cache": Risk.SAFE,
        "dev.npm_cache": Risk.SAFE,
        "dev.cargo_registry_cache": Risk.SAFE,
        "dev.go_build_cache": Risk.SAFE,
        "browser.chrome_cache": Risk.SAFE,
        "browser.edge_cache": Risk.SAFE,
        "browser.firefox_cache": Risk.SAFE,
        "app.discord_cache": Risk.SAFE,
        "app.slack_cache": Risk.SAFE,
        "app.teams_cache": Risk.SAFE,
        "windows.crash_dumps": Risk.SAFE,
        "dev.node_modules": Risk.LIKELY_SAFE,
        "dev.venv": Risk.LIKELY_SAFE,
        "dev.cargo_target": Risk.LIKELY_SAFE,
        "dev.dotnet_bin_obj": Risk.LIKELY_SAFE,
        "dev.vs_folder": Risk.LIKELY_SAFE,
        "dev.gradle_build": Risk.LIKELY_SAFE,
        "dev.unity_library": Risk.LIKELY_SAFE,
        "dev.unreal_intermediate": Risk.LIKELY_SAFE,
        "dev.gradle_caches": Risk.LIKELY_SAFE,
        "windows.inetcache": Risk.LIKELY_SAFE,
        "dev.uv_cache": Risk.LIKELY_SAFE,
        "generic.cachedir_tag": Risk.LIKELY_SAFE,
        "downloads.installers": Risk.REVIEW,
        "ml.hf_hub": Risk.REVIEW,
        "ml.ollama_models": Risk.REVIEW,
        "dev.maven_repository": Risk.REVIEW,
        "dev.android_avd": Risk.REVIEW,
        "windows.old": Risk.REVIEW,
        "dev.yarn_berry_cache": Risk.REVIEW,
        "korea.kakaotalk_chat_data": Risk.REVIEW,
    }
    for rule_id, risk in expected.items():
        assert by_id[rule_id].risk is risk, rule_id
    assert by_id["dev.uv_cache"].hardlink_role.value == "store"
    assert by_id["ml.hf_hub"].unit.value == "child_dirs"
    for rid in (
        "windows.windows_temp",
        "windows.update_download_cache",
        "windows.wer_archive",
        "windows.delivery_optimization",
    ):
        assert by_id[rid].requires_admin and by_id[rid].action is FindingAction.EXPLAIN_ONLY
    natives = {r.native_cleanup for r in by_id.values() if r.native_cleanup}
    assert {
        "ollama_rm",
        "hf_cache_prune",
        "docker_prune_compact",
        "pnpm_store_prune",
        "uv_cache_prune",
        "go_clean_modcache",
        "conda_clean_all",
        "dotnet_nuget_clear",
        "cargo_clean",
    } <= natives


def test_korea_rules_are_review_and_disabled() -> None:
    korea = [r for r in load_builtin_rules() if r.category.value == "korea"]
    assert korea
    for r in korea:
        assert r.risk is Risk.REVIEW and not r.enabled and not r.default_selected


def test_catalog_has_no_regex_or_free_text_commands() -> None:
    for r in load_builtin_rules():
        for p in (*r.match.paths, *r.match.exclude_ancestors):
            assert not any(c in p for c in "[]{}()|^+") or p.startswith("${"), p
        if r.match.kind is MatchKind.FILE_PATTERN:
            assert r.target is Target.FILE
