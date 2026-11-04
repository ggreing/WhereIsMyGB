"""Built-in + user rules, overrides and the strictest-wins guarantee (DESIGN §6.1 inv. 5)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from storage_advisor.core.models import Risk
from storage_advisor.rules.loader import (
    MAX_RULE_FILE_BYTES,
    USER_RULES_DIR,
    load_builtin_rules,
    load_rules,
)

USER_RULE = """
schema_version: 1
rules:
  - id: mine.renders
    name: {en: "Render cache"}
    category: app
    platforms: [windows, macos, linux]
    risk: likely_safe
    target: dir
    match: {kind: project_artifact, dir_name: render_cache}
    action: trash
    added_in: "0.1.0"
    verified_on: ["my PC"]
"""


def write(data: Path, name: str, text: str) -> Path:
    folder = data / USER_RULES_DIR
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(text, encoding="utf-8")
    return path


def test_builtin_rules_only_for_the_platform(tmp_path: Path) -> None:
    linux = load_rules(tmp_path, platform="linux")
    windows = load_rules(tmp_path, platform="windows")
    assert all("linux" in r.platforms for r in linux.rules)
    assert len(windows.rules) > len(linux.rules)
    assert "dev.pycache" in linux.by_id


def test_user_rule_is_loaded(tmp_path: Path) -> None:
    write(tmp_path, "a.yaml", USER_RULE)
    rs = load_rules(tmp_path, platform="windows")
    assert rs.by_id["mine.renders"].origin == "user:a.yaml"
    assert rs.user_files == ("a.yaml",)
    assert rs.notices == ()


@pytest.mark.parametrize(
    "text",
    [
        "schema_version: 1\nrules: [{id: x}]\n",
        "not: [valid",
        "schema_version: 1\nrules:\n  - !!python/object/apply:os.system ['echo hi']\n",
    ],
)
def test_invalid_user_file_is_skipped_with_a_notice(tmp_path: Path, text: str) -> None:
    write(tmp_path, "bad.yaml", text)
    write(tmp_path, "good.yaml", USER_RULE)
    rs = load_rules(tmp_path, platform="windows")
    assert "mine.renders" in rs.by_id
    assert [n.code for n in rs.notices] == ["user_rules_invalid"]


def test_oversized_user_file_is_skipped(tmp_path: Path) -> None:
    write(tmp_path, "big.yaml", "#" * (MAX_RULE_FILE_BYTES + 1))
    rs = load_rules(tmp_path, platform="windows")
    assert rs.notices and "larger than" in rs.notices[0].message


def test_user_rule_cannot_reuse_a_builtin_id(tmp_path: Path) -> None:
    write(tmp_path, "a.yaml", USER_RULE.replace("mine.renders", "dev.pycache"))
    rs = load_rules(tmp_path, platform="windows")
    assert rs.by_id["dev.pycache"].is_builtin
    assert [n.code for n in rs.notices] == ["user_rule_duplicate"]


def test_override_can_loosen_and_enable(tmp_path: Path) -> None:
    write(
        tmp_path,
        "o.yaml",
        "schema_version: 1\noverrides:\n"
        "  - {rule_id: dev.node_modules, risk: safe, default_selected: true}\n"
        "  - {rule_id: korea.kakaotalk_chat_data, enabled: true}\n",
    )
    rs = load_rules(tmp_path, platform="windows")
    nm = rs.by_id["dev.node_modules"]
    assert nm.risk is Risk.SAFE and nm.default_selected
    assert rs.by_id["korea.kakaotalk_chat_data"].enabled
    assert rs.notices == ()


def test_override_refusals(tmp_path: Path) -> None:
    write(
        tmp_path,
        "o.yaml",
        "schema_version: 1\noverrides:\n"
        "  - {rule_id: dev.venv, default_selected: true}\n"
        "  - {rule_id: no.such_rule, risk: safe}\n",
    )
    rs = load_rules(tmp_path, platform="windows")
    codes = sorted(n.code for n in rs.notices)
    assert codes == ["override_ignored", "override_refused"]
    assert not rs.by_id["dev.venv"].default_selected


def test_override_cannot_touch_never_rules(tmp_path: Path) -> None:
    write(
        tmp_path,
        "a.yaml",
        USER_RULE.replace("likely_safe", "never").replace("action: trash", "action: explain_only"),
    )
    rs = load_rules(tmp_path, platform="windows")
    assert rs.by_id["mine.renders"].risk is Risk.NEVER
    write(
        tmp_path,
        "b.yaml",
        "schema_version: 1\noverrides:\n  - {rule_id: mine.renders, risk: safe}\n",
    )
    rs = load_rules(tmp_path, platform="windows")
    assert rs.by_id["mine.renders"].risk is Risk.NEVER  # only built-ins can be overridden
    assert [n.code for n in rs.notices] == ["override_ignored"]


def test_tightening_override_drops_default_selection(tmp_path: Path) -> None:
    write(
        tmp_path,
        "o.yaml",
        "schema_version: 1\noverrides:\n  - {rule_id: dev.pycache, risk: review}\n",
    )
    rs = load_rules(tmp_path, platform="windows")
    r = rs.by_id["dev.pycache"]
    assert r.risk is Risk.REVIEW and not r.default_selected


@pytest.mark.skipif(sys.platform != "win32", reason="junction")
def test_user_rules_folder_that_is_a_junction_is_ignored(tmp_path: Path) -> None:
    import _winapi

    real = tmp_path / "real"
    real.mkdir()
    (real / "a.yaml").write_text(USER_RULE, encoding="utf-8")
    data = tmp_path / "data"
    data.mkdir()
    _winapi.CreateJunction(str(real), str(data / USER_RULES_DIR))
    try:
        rs = load_rules(data, platform="windows")
        assert "mine.renders" not in rs.by_id
        assert [n.code for n in rs.notices] == ["user_rules_skipped"]
    finally:
        (data / USER_RULES_DIR).rmdir()


def test_builtin_catalog_is_loaded_from_package_data() -> None:
    assert {r.origin for r in load_builtin_rules()} == {"builtin"}
