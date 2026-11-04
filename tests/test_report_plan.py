r"""``stadv report --plan`` (DESIGN §10.3): ranking and merging of Recycle Bin groups and
native-command steps, exclusions, the capacity/usage/Storage Sense footer, JSON and the
CLI. Scans are synthetic (``fixtures.scandb``); the process list, the volume probes and
Storage Sense are fakes. Nothing touches the real Recycle Bin or registry."""

from __future__ import annotations

import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path

import pytest
from rich.console import Console
from typer.testing import CliRunner

from fixtures.scandb import Spec, write_scan
from fixtures.trash import NOW_S, volume_probe
from storage_advisor.cli import plan_view
from storage_advisor.cli.app import app
from storage_advisor.core.appdirs import ensure_dirs, resolve_dirs
from storage_advisor.platform.recycle import StorageSense
from storage_advisor.rules import protected
from storage_advisor.rules.loader import load_builtin_rules
from storage_advisor.store.schema import SCAN_DB_NAME, open_scan_db
from storage_advisor.trash.service import CleanRefusedError

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows paths")

ROOT = r"C:\Users\alice\proj"
RULES = {r.id: r for r in load_builtin_rules()}
runner = CliRunner()

SPECS = [
    Spec(r"a\__pycache__", reclaim=300),
    Spec(
        r"node_modules",
        rule="dev.node_modules",
        risk="likely_safe",
        default_selected=False,
        reclaim=50_000,
    ),
    Spec(
        r"big",
        rule=None,
        source="unmatched",
        risk="review",
        default_selected=False,
        bulk_ok=False,
        reclaim=90_000,
    ),
    Spec(
        r"tagged",
        rule="generic.cachedir_tag",
        risk="likely_safe",
        default_selected=False,
        bulk_ok=False,
        reclaim=200,
    ),
    Spec(r"Edge\Cache_Data", rule="browser.edge_cache", reclaim=1000),
    Spec(
        r"synced\__pycache__",
        risk="review",
        default_selected=False,
        sync_root=True,
        bulk_ok=False,
        reclaim=70,
    ),
    Spec("d" * 240 + r"\__pycache__", reclaim=10),
    Spec(
        r"Ollama\models",
        rule="ml.ollama_models",
        risk="review",
        action="native_command",
        selectable=False,
        default_selected=False,
        bulk_ok=False,
        reclaim=60_000,
    ),
    Spec(
        r"pnpm\store",
        rule="dev.pnpm_store",
        risk="likely_safe",
        action="native_command",
        selectable=False,
        default_selected=False,
        bulk_ok=False,
        reclaim=5_000,
    ),
    Spec(
        r"Windows.old",
        rule="windows.old",
        risk="review",
        action="explain_only",
        selectable=False,
        default_selected=False,
        bulk_ok=False,
        reclaim=8_000,
        block_reason="requires_admin",
    ),
    Spec(
        r"Temp",
        rule="windows.windows_temp",
        source="protected",
        risk="never",
        action="explain_only",
        selectable=False,
        default_selected=False,
        bulk_ok=False,
        reclaim=3_000,
        block_reason="protected:system",
    ),
    Spec(
        r"docker\ext4.vhdx",
        rule=None,
        source="protected",
        risk="never",
        action="explain_only",
        selectable=False,
        default_selected=False,
        bulk_ok=False,
        file=True,
        reclaim=40_000,
        block_reason=protected.VIRTUAL_DISK,
    ),
]


@pytest.fixture(autouse=True)
def fakes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(plan_view, "processes_provider", lambda: Counter({"msedge.exe": 2}))
    monkeypatch.setattr(plan_view, "volume_probe_factory", lambda: volume_probe(used=4096))
    monkeypatch.setattr(plan_view, "storage_sense_provider", lambda: StorageSense(True, 30))


def write(db: Path, specs: list[Spec], finished: int = NOW_S - 60) -> str:
    row = write_scan(db, ROOT, specs)
    conn = sqlite3.connect(db)
    try:
        conn.execute(
            "UPDATE scan SET finished_at = ?, started_at = ? WHERE id = ?",
            (finished, finished - 10, row.id),
        )
        conn.commit()
    finally:
        conn.close()
    return row.scan_uid


def build(db: Path, lang: str = "en") -> plan_view.ExecutionPlan:
    conn = open_scan_db(db, readonly=True)
    try:
        from storage_advisor.store import queries

        row = queries.latest_scan(conn)
        assert row is not None
        return plan_view.build_execution_plan(conn, scan=row, rules=RULES, lang=lang, now=NOW_S)
    finally:
        conn.close()


def test_ranking_merges_recycle_groups_and_commands(tmp_path: Path) -> None:
    db = tmp_path / "scan.db"
    uid = write(db, SPECS)
    plan = build(db)
    got = [(r.rank, r.kind, r.group or r.command_id, r.reclaim) for r in plan.rows]
    assert got == [
        (1, "command", "ollama_rm", 60_000),
        (2, "recycle", 2, 50_000),  # node_modules, LIKELY SAFE, bulk
        (3, "command", "docker_prune_compact", 40_000),
        (4, "command", "pnpm_store_prune", 5_000),
        (5, "recycle", 1, 300),  # __pycache__, SAFE, default
        (6, "recycle", 4, 90_000),  # review: pick by handle, after every bulk row
        (7, "recycle", 3, 200),  # generic CACHEDIR.TAG: likely safe but handle only
    ]
    pyc = plan.rows[4]
    assert pyc.bulk and pyc.default_selected == 1 and pyc.risk == "safe"
    assert pyc.excluded_bytes == 80  # the sync-folder item and the long path
    assert (
        plan.rows[1].default_selected == 0
        and plan.rows[1].title == "Node.js dependencies (node_modules)"
    )
    review = plan.rows[5]
    assert not review.bulk and review.handles == (f"{uid[:6]}:3",)
    assert plan.rows[6].risk == "likely_safe" and not plan.rows[6].bulk
    ollama = plan.rows[0]
    assert ollama.command is not None and "ollama rm" in ollama.command
    assert ollama.count == 1 and ollama.handles == (f"{uid[:6]}:8",)
    assert plan.rows[2].title == "Protected"
    assert not plan.stale and plan.recoverable_days == 30


def test_exclusions_and_footer(tmp_path: Path) -> None:
    db = tmp_path / "scan.db"
    write(db, SPECS)
    plan = build(db)
    got = [(e.reason, e.size) for e in plan.excluded]
    assert got == [
        ("requires_admin", 8_000),
        ("requires_admin", 3_000),
        ("app_running", 1_000),
        ("sync_root", 70),
        ("path_too_long", 10),
    ]
    old, wtemp = plan.excluded[0], plan.excluded[1]
    assert old.command is not None and "Storage" in old.command  # windows.old -> Settings
    assert wtemp.command is not None and "Disk Cleanup" in wtemp.command
    assert plan.excluded[2].detail == "msedge.exe x2"
    assert plan.usage == [("C:\\", 4096)]
    [vol] = plan.volumes
    assert vol.root == "C:\\" and vol.fit_items == 4 and vol.over_items == 0


def test_capacity_budget_over_the_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = tmp_path / "scan.db"
    write(db, SPECS)
    used = 1024 * 1024 - 60_000  # 60,000 bytes left in a 1 MiB bin
    monkeypatch.setattr(
        plan_view, "volume_probe_factory", lambda: volume_probe(capacity_mb=1, used=used)
    )
    plan = build(db)
    [vol] = plan.volumes
    # plan order: node_modules 50,000 fits; __pycache__ 300 fits; big 90,000 over; 200 fits
    assert (vol.fit_items, vol.fit_bytes) == (3, 50_500)
    assert (vol.over_items, vol.over_bytes) == (1, 90_000)
    out = render(plan, "en")
    assert "1 item (87.9 KB) exceed the limit" in out
    monkeypatch.setattr(plan_view, "volume_probe_factory", lambda: volume_probe(capacity_mb=None))
    plan = build(db)
    assert [v.root for v in plan.volumes] == [None]
    assert "cannot be recycled: Recycle Bin size unknown" in render(plan, "en")


def render(plan: plan_view.ExecutionPlan, lang: str, top: int = 20) -> str:
    console = Console(width=400, record=True, no_color=True)
    plan_view.print_plan(console, plan, lang=lang, top=top, plain=True)
    return console.export_text()


def test_text_output_en_and_ko(tmp_path: Path) -> None:
    db = tmp_path / "scan.db"
    uid = write(db, SPECS)
    out = render(build(db), "en")
    assert f"Execution plan for scan {uid[:6]}" in out
    assert (
        "Recycle Bin (g2: Node.js dependencies (node_modules) x1)" in out and "LIKELY SAFE" in out
    )
    assert "Command: ollama list  ->  ollama rm <model>" in out and "TEXT ONLY" in out
    assert f"pick by handle: --select {uid[:6]}:3" in out
    assert "1 selected by default" in out and "80 B of this rule not included" in out
    assert "Recycle Bin C:\\ holds 4.0 KB now: empty it in Explorer" in out
    assert "4 items (137.2 KB) can move now" in out
    assert "recoverable for about 30 day(s)" in out
    assert "administrator required: Settings" in out
    assert "administrator required: Disk Cleanup" in out
    assert "application running (msedge.exe x2)" in out
    assert "sync folder: needs --allow-sync-root" in out
    assert "(--allow-sync-root)" not in out
    assert "path too long" in out and "stadv never runs the commands above" in out
    ko = render(build(db, "ko"), "ko")
    assert "실행 계획" in ko and "휴지통 (g2:" in ko and "명령: ollama" in ko
    assert "핸들로 선택" in ko and "관리자 권한 필요" in ko and "직접 실행하세요" in ko
    short = render(build(db), "en", top=2)
    assert "... and 3 more" in short


def test_stale_scan_still_planned_with_warning(tmp_path: Path) -> None:
    db = tmp_path / "scan.db"
    write(db, SPECS[:1], finished=NOW_S - 30 * 3600)
    plan = build(db)
    assert plan.stale and plan.scan_age_s == 30 * 3600
    assert "This scan is 30 h old" in render(plan, "en")


def test_empty_plan_still_shows_bin_usage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = tmp_path / "scan.db"
    structural = Spec(
        "x",
        rule=None,
        source="structural",
        risk="never",
        action="explain_only",
        selectable=False,
        default_selected=False,
        bulk_ok=False,
    )
    write(db, [structural])
    monkeypatch.setattr(plan_view, "volume_probe_factory", lambda: volume_probe(used=0))

    def broken() -> StorageSense:
        raise OSError("registry")

    monkeypatch.setattr(plan_view, "storage_sense_provider", broken)
    plan = build(db)
    assert plan.rows == [] and plan.volumes == [] and plan.usage == [("C:\\", 0)]
    assert plan.recoverable_days is None
    out = render(plan, "en")
    assert "Nothing to plan" in out and "Recycle Bin C:\\ is empty." in out
    assert "stadv never runs" not in out
    monkeypatch.setattr(plan_view, "volume_probe_factory", lambda: volume_probe(capacity_mb=None))
    assert build(db).usage == []


def test_mixed_group_is_split_and_hardlink_noted(tmp_path: Path) -> None:
    db = tmp_path / "scan.db"
    write(
        db,
        [
            Spec(r"u1", rule="dev.uv_cache", risk="likely_safe", default_selected=False),
            Spec(
                r"u2",
                rule="dev.uv_cache",
                risk="likely_safe",
                default_selected=False,
                bulk_ok=False,
            ),
        ],
    )
    plan = build(db)
    assert [(r.group, r.bulk, r.hardlink) for r in plan.rows] == [(1, True, True), (1, False, True)]
    out = render(plan, "en")
    assert "hard-linked data" in out


def test_not_current_scan_is_refused(tmp_path: Path) -> None:
    db = tmp_path / "scan.db"
    write(db, SPECS[:1])
    conn = sqlite3.connect(db)
    conn.execute("UPDATE scan SET status = 'aborted'")
    conn.commit()
    conn.close()
    conn2 = open_scan_db(db, readonly=True)
    try:
        from storage_advisor.store import queries

        row = queries.scan_by_uid(conn2, conn2.execute("SELECT scan_uid FROM scan").fetchone()[0])
        assert row is not None
        with pytest.raises(CleanRefusedError) as info:
            plan_view.build_execution_plan(conn2, scan=row, rules=RULES, lang="en", now=NOW_S)
        assert info.value.code == "scan_not_current"
    finally:
        conn2.close()


def test_plan_json(tmp_path: Path) -> None:
    db = tmp_path / "scan.db"
    uid = write(db, SPECS)
    doc = plan_view.plan_json(build(db), lang="en")
    assert doc["scan"]["uid"] == uid and doc["scan"]["stale"] is False
    rows = doc["plan"]["rows"]
    assert [r["rank"] for r in rows] == list(range(1, 8))
    assert rows[0]["kind"] == "command" and rows[0]["label"] == "TEXT ONLY"
    assert rows[1]["group"] == "g2" and rows[1]["bulk"] and not rows[1]["pick_by_handle"]
    assert rows[5]["pick_by_handle"] and rows[5]["handles"] == [f"{uid[:6]}:3"]
    excl = doc["plan"]["excluded"]
    assert excl[0]["reason"] == "requires_admin" and excl[0]["reason_text"] == (
        "administrator required"
    )
    assert doc["plan"]["recycle_bin_usage"] == [{"root": "C:\\", "bytes": 4096}]
    assert doc["plan"]["capacity"][0]["fit_items"] == 4
    assert doc["plan"]["storage_sense_recoverable_days"] == 30
    json.dumps(doc)  # serializable


def test_reason_text_fallbacks() -> None:
    assert plan_view.reason_text("en", "mystery") == "mystery"
    assert plan_view.reason_text("en", "app_running", "x.exe x1") == (
        "application running (x.exe x1)"
    )


# --- CLI --------------------------------------------------------------------------------------


def cli_scan(specs: list[Spec]) -> str:
    dirs = ensure_dirs(resolve_dirs())
    return write_scan(dirs.cache / SCAN_DB_NAME, ROOT, specs).scan_uid


def test_cli_report_plan(tmp_path: Path) -> None:
    uid = cli_scan(SPECS)
    result = runner.invoke(app, ["report", "--plan", "--plain", "--lang", "en"])
    assert result.exit_code == 0, result.output
    assert f"Execution plan for scan {uid[:6]}" in result.output
    assert "ollama rm" in result.output and "Largest folders" not in result.output
    result = runner.invoke(app, ["report", "--plan", "--json", "--scan", uid[:8]])
    assert result.exit_code == 0, result.output
    doc = json.loads(result.output)
    assert doc["scan"]["uid"] == uid and len(doc["plan"]["rows"]) == 7
    result = runner.invoke(app, ["report", "--plan", "--plain", "--lang", "ko"])
    assert result.exit_code == 0 and "실행 계획" in result.output


def test_cli_report_plan_errors(tmp_path: Path) -> None:
    result = runner.invoke(app, ["report", "--plan", "--json"])
    assert result.exit_code == 1 and "stadv scan" in result.output
    cli_scan(SPECS[:1])
    dirs = resolve_dirs()
    conn = sqlite3.connect(dirs.cache / SCAN_DB_NAME)
    uid = conn.execute("SELECT scan_uid FROM scan").fetchone()[0]
    conn.execute("UPDATE scan SET status = 'aborted'")
    conn.commit()
    conn.close()
    result = runner.invoke(app, ["report", "--plan", "--scan", uid[:6]])
    assert result.exit_code == 1 and "not completed" in result.output
