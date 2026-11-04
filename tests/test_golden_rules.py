"""Golden end-to-end test of the rule layer: real scandir walk -> scan.db -> judge -> CLI.

The tree lives in the isolated fake profile (``conftest``: ``USERPROFILE`` inside pytest's
temp folder on C:). Known folders, TEMP and sync roots are fakes from ``fixtures.system``.
"""

from __future__ import annotations

import dataclasses
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from fixtures.golden_rules import build_rules_golden
from storage_advisor.cli.app import app
from storage_advisor.core import appdirs
from storage_advisor.rules import context
from storage_advisor.rules.loader import RuleSet, load_rules
from storage_advisor.scan.service import run_scan
from storage_advisor.store import queries
from storage_advisor.store.queries import FindingRow
from storage_advisor.store.schema import open_scan_db

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows golden tree")

runner = CliRunner()


@pytest.fixture
def profile() -> Path:
    p = Path(os.environ["USERPROFILE"])
    if not str(p).upper().startswith("C:"):
        pytest.skip("the fake profile is not on the C: volume")
    build_rules_golden(p)
    return p


def _relaxed(rs: RuleSet) -> RuleSet:
    """node_modules without its 50 MB minimum (the fixture files are tiny)."""
    rules = tuple(
        dataclasses.replace(r, conditions=dataclasses.replace(r.conditions, min_size_mb=None))
        if r.id == "dev.node_modules"
        else r
        for r in rs.rules
    )
    return dataclasses.replace(rs, rules=rules)


def _findings(profile: Path, rules: RuleSet | None = None) -> dict[str, FindingRow]:
    outcome = run_scan(profile, rules=rules)
    assert outcome.judgement is not None
    conn = open_scan_db(outcome.db_path or Path(), readonly=True)
    try:
        rows = queries.findings(conn, outcome.scan.id)
    finally:
        conn.close()
    base = str(outcome.scan.root)
    out: dict[str, FindingRow] = {}
    for f in rows:
        rel = f.path[len(base) :].lstrip("\\").replace("\\", "/") or "."
        assert rel not in out
        out[rel] = f
    return out


def test_golden_verdicts(profile: Path) -> None:
    f = _findings(profile, _relaxed(load_rules(appdirs.app_dirs().data)))

    npki = f["AppData/LocalLow/NPKI"]
    assert (npki.source, npki.risk, npki.selectable) == ("protected", "never", False)
    assert "AppData/Local/Kakao/KakaoTalk/users/abc123/chat_data" not in f  # disabled
    assert not [k for k in f if "resources/app" in k]  # Electron app bundle untouched
    web = f["code/web/node_modules"]
    assert (web.rule_ids, web.risk, web.selectable) == (("dev.node_modules",), "likely_safe", True)
    venv = f["code/py/.venv"]
    assert (venv.risk, venv.default_selected) == ("review", False)  # no lock file
    pyc = f["code/py/__pycache__"]
    assert (pyc.risk, pyc.default_selected, pyc.bulk_ok) == ("safe", True, True)
    vm = f["code/vm/.venv"]
    assert (vm.selectable, vm.block_reason) == (False, "contains_protected")
    assert f["code/vm/.venv/disk.vhdx"].source == "protected"
    rs = f["code/rs/target"]
    assert (rs.rule_ids, rs.risk) == (("dev.cargo_target",), "likely_safe")
    assert "code/fake/target" not in f  # wrong CACHEDIR.TAG signature
    hub = ".cache/huggingface/hub"
    assert hub not in f
    for item in ("models--org--model", "datasets--org--set"):
        r = f[f"{hub}/{item}"]
        assert (r.rule_ids, r.risk, r.default_selected) == (("ml.hf_hub",), "review", False)
    assert f["AppData/Local/Temp/old.tmp"].default_selected
    assert "AppData/Local/Temp/fresh.tmp" not in f
    assert f["Downloads/old-setup.exe"].risk == "review"
    synced = f["Synced"]
    assert synced.source == "structural"
    sp = f["Synced/proj/__pycache__"]
    assert (sp.risk, sp.sync_root, sp.default_selected) == ("review", True, False)
    assert f["Synced/vm.vhdx"].source == "protected"
    for k in ("AppData", "AppData/Local", "AppData/LocalLow", "AppData/Roaming", "Downloads", "."):
        if k in f:
            assert f[k].source == "structural"


def test_kakaotalk_rule_enabled_by_user_override(profile: Path) -> None:
    data = appdirs.app_dirs().data
    (data / "rules.d").mkdir()
    (data / "rules.d" / "kakao.yaml").write_text(
        "schema_version: 1\noverrides:\n  - {rule_id: korea.kakaotalk_chat_data, enabled: true}\n",
        encoding="utf-8",
    )
    f = _findings(profile)
    r = f["AppData/Local/Kakao/KakaoTalk/users/abc123/chat_data"]
    assert (r.rule_ids, r.risk, r.default_selected, r.bulk_ok) == (
        ("korea.kakaotalk_chat_data",),
        "review",
        False,
        False,
    )


@pytest.mark.parametrize("temp", ["C:\\", "PROFILE", "", "D:\\"])
def test_temp_misconfiguration_disables_the_temp_rule(
    profile: Path, monkeypatch: pytest.MonkeyPatch, temp: str
) -> None:
    value = str(profile) if temp == "PROFILE" else temp
    monkeypatch.setattr(context, "user_env_provider", lambda name: value)
    result = runner.invoke(app, ["scan", str(profile), "--json"])
    assert result.exit_code == 0, result.output
    doc = json.loads(result.output)
    notices = doc["findings"]["notices"]
    assert any("windows.user_temp" in n["message"] for n in notices), notices
    rep = json.loads(runner.invoke(app, ["report", "--json", "--risk", "all"]).output)
    paths = [i["path"] for i in rep["findings"]["items"]]
    assert not any(p.endswith("old.tmp") for p in paths)


def _report(*args: str) -> dict[str, Any]:
    result = runner.invoke(app, ["report", "--json", "--top", "1000", *args])
    assert result.exit_code == 0, result.output
    data: dict[str, Any] = json.loads(result.output)
    return data


def test_cli_scan_and_report_with_findings(profile: Path) -> None:
    scan = runner.invoke(app, ["scan", str(profile), "--json"])
    assert scan.exit_code == 0, scan.output
    doc = json.loads(scan.output)
    summary = doc["findings"]
    assert summary["by_risk"]["safe"]["count"] >= 2
    assert summary["protected"] >= 3 and summary["structural"] >= 5
    uid = doc["scan"]["uid"]

    rep = _report()
    items = rep["findings"]["items"]
    assert {i["risk"] for i in items} <= {"safe", "likely_safe", "review"}
    assert all(i["handle"].startswith(uid[:6] + ":") for i in items)
    pyc = next(i for i in items if i["path"].endswith(r"code\py\__pycache__"))
    assert pyc["label"] == "SAFE" and pyc["rule_name"]
    assert pyc["regeneration_note"]
    assert rep["findings"]["summary"]["safe"]["count"] == summary["by_risk"]["safe"]["count"]

    never = _report("--risk", "never")["findings"]["items"]
    assert never and {i["label"] for i in never} == {"PROTECTED"}

    ko = _report("--lang", "ko")["findings"]["items"]
    pyc_ko = next(i for i in ko if i["path"].endswith(r"code\py\__pycache__"))
    assert pyc_ko["rule_name"] == "파이썬 바이트코드 캐시(__pycache__)"

    text = runner.invoke(app, ["report", "--plain", "--lang", "en"])
    assert text.exit_code == 0, text.output
    assert "SAFE  Python bytecode cache (__pycache__)" in text.output
    assert "REVIEW" in text.output and uid[:6] + ":" in text.output

    sub = _report(str(profile / "code" / "py"))["findings"]["items"]
    assert sub and all(r"\code\py" in i["path"] for i in sub)


def test_cli_rejects_bad_risk_and_lang(profile: Path) -> None:
    assert runner.invoke(app, ["scan", str(profile), "--json"]).exit_code == 0
    assert runner.invoke(app, ["report", "--risk", "bogus"]).exit_code == 2
    assert runner.invoke(app, ["report", "--lang", "de"]).exit_code == 2


def test_scan_summary_prints_findings_block(profile: Path) -> None:
    result = runner.invoke(app, ["scan", str(profile), "--plain"])
    assert result.exit_code == 0, result.output
    assert "Applying rules..." in result.output
    assert "Findings" in result.output
    assert "SAFE" in result.output and "PROTECTED" in result.output
