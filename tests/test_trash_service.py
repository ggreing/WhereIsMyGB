r"""``trash.service``: the preview plan on a synthetic scan.db and the per-item executor
with fake file system, volume, process list and recycler. Nothing is moved for real."""

from __future__ import annotations

import dataclasses
import sqlite3
import sys
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from fixtures.scandb import Spec, write_scan
from fixtures.system import make_ctx
from fixtures.trash import BIN, NOW_S, FakeFs, FakeRecycler, item, runtime, volume_probe
from storage_advisor.core.errors import ExitCode, StadvError
from storage_advisor.rules.loader import load_builtin_rules
from storage_advisor.store.schema import open_scan_db
from storage_advisor.trash import service
from storage_advisor.trash.audit import AuditLog, read_records
from storage_advisor.trash.guard import Verdict
from storage_advisor.trash.model import Item, ItemResult, Outcome, Reason
from storage_advisor.trash.selection import SelectionError, apply_selection
from storage_advisor.trash.service import (
    CleanRefusedError,
    CleanRequest,
    Plan,
    build_plan,
    capacity_plan,
    classify,
    execute,
    parse_handle,
)
from storage_advisor.trash.shellop import ShellResult

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows paths")

ROOT = r"C:\Users\alice\proj"
RULES = {r.id: r for r in load_builtin_rules()}


def no_gate(_item: Item) -> None:
    return None


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "scan.db"


def plan_for(db: Path, req: CleanRequest | None = None, **kw: object) -> Plan:
    conn = open_scan_db(db, readonly=True)
    try:
        return build_plan(conn, req or CleanRequest(), rules=RULES, now=NOW_S, **kw)  # type: ignore[arg-type]
    finally:
        conn.close()


def scan(db: Path, specs: list[Spec], root: str = ROOT, finished: int = NOW_S - 60) -> str:
    row = write_scan(db, root, specs)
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


MIXED = [
    Spec(r"a\__pycache__", reclaim=300),
    Spec(r"b\__pycache__", reclaim=100, default_selected=False),
    Spec(
        r"node_modules",
        rule="dev.node_modules",
        risk="likely_safe",
        default_selected=False,
        reclaim=5000,
    ),
    Spec(
        r"big",
        rule=None,
        source="unmatched",
        risk="review",
        default_selected=False,
        bulk_ok=False,
        reclaim=9000,
    ),
    Spec(r"Edge\Cache_Data", rule="browser.edge_cache", reclaim=50),
    Spec(
        r"synced\__pycache__", risk="review", default_selected=False, sync_root=True, bulk_ok=False
    ),
    Spec(
        r"locked",
        rule=None,
        source="structural",
        risk="never",
        action="explain_only",
        selectable=False,
        default_selected=False,
        bulk_ok=False,
    ),
    Spec(
        r"log.txt",
        rule=None,
        source="unmatched",
        risk="review",
        default_selected=False,
        bulk_ok=False,
        file=True,
    ),
]


# --- handles and plan --------------------------------------------------------------------------


def test_parse_handle() -> None:
    assert parse_handle(" 7F3A9C:42 ") == ("7f3a9c", 42)
    for bad in ("7f3a9c", "7f3a9:1", "7f3a9z:1", "7f3a9c:x", "7f3a9c:" + "9" * 19, ":1"):
        assert parse_handle(bad) is None


def test_default_plan_groups_and_exclusions(db: Path) -> None:
    uid = scan(db, MIXED)
    plan = plan_for(db, processes=lambda: Counter({"msedge.exe": 3}))
    keys = [(g.number, g.risk, g.key) for g in plan.groups]
    assert keys == [
        (1, "safe", "dev.pycache"),
        (2, "likely_safe", "dev.node_modules"),
        (3, "review", "unmatched"),
    ]
    g1 = plan.groups[0]
    assert [p.choice.number for p in g1.items] == [1, 2]
    assert g1.items[0].item.path.endswith(r"a\__pycache__") and g1.reclaim == 400 and g1.shared == 0
    assert [p.choice.number for p in plan.groups[2].items] == [4, 5]  # review: folder, then file
    reasons = {e.path.rsplit("\\", 2)[-2] if e.path else e.handle: e.reason for e in plan.excluded}
    assert reasons == {"Edge": Reason.APP_RUNNING, "synced": Reason.SYNC_ROOT}
    edge = next(e for e in plan.excluded if e.reason is Reason.APP_RUNNING)
    assert edge.detail == "msedge.exe x3" and edge.size == 50 and edge.handle.startswith(uid[:6])
    pyc_a = g1.items[0].choice.finding_id
    assert plan.initial == {pyc_a}  # default-selected and bulk
    assert plan.explicit == frozenset()
    assert [i.path for i in plan.items_for([pyc_a, 999])] == [g1.items[0].item.path]
    assert len(plan.pool) == 5 and len(plan.choices) == 5


def test_sync_root_allowed_and_process_list_failures(db: Path) -> None:
    scan(db, MIXED)

    def broken() -> Counter[str]:
        raise OSError("snapshot failed")

    plan = plan_for(db, CleanRequest(allow_sync_root=True), processes=broken)
    edge = next(e for e in plan.excluded if e.reason is Reason.APP_RUNNING)
    assert edge.detail == "process list unavailable"
    assert any(p.item.target.finding.sync_root for p in plan.pool)
    plan = plan_for(db, CleanRequest(allow_sync_root=True), processes=Counter)
    assert plan.excluded == []


def test_long_paths_and_unknown_rules(db: Path) -> None:
    long_rel = "d" * 240 + r"\__pycache__"
    scan(db, [Spec(long_rel), Spec(r"x\__pycache__", rule="user.gone")])
    plan = plan_for(db, processes=Counter)
    assert [e.reason for e in plan.excluded] == [Reason.PATH_TOO_LONG]
    assert [g.key for g in plan.groups] == ["user.gone"]


def test_filters_select_bulk_items(db: Path) -> None:
    scan(db, MIXED)
    p = plan_for(db, CleanRequest(risks=("likely_safe",)), processes=Counter)
    assert [g.key for g in p.groups] == ["dev.node_modules"] and len(p.initial) == 1
    p = plan_for(db, CleanRequest(rule="dev.pycache"), processes=Counter)
    assert [g.key for g in p.groups] == ["dev.pycache"] and len(p.initial) == 2
    p = plan_for(db, CleanRequest(category="browser"), processes=Counter)
    assert [g.key for g in p.groups] == ["browser.edge_cache"]
    p = plan_for(db, CleanRequest(category="dev", risks=("review", "safe")), processes=Counter)
    assert [g.key for g in p.groups] == ["dev.pycache"]  # unmatched has no rule/category
    p = plan_for(db, CleanRequest(risks=("review",)), processes=Counter)
    assert p.initial == frozenset()  # review items are never bulk-selected


def test_explicit_handles(db: Path) -> None:
    uid = scan(db, MIXED)
    p0 = plan_for(db, processes=Counter)
    review = next(p for p in p0.pool if p.item.target.finding.risk == "review")
    rid = review.choice.finding_id
    never = 7  # the structural finding (spec order)
    req = CleanRequest(
        select=(f"{uid[:6]}:{rid}", "nonsense", "ffffff:1", f"{uid[:8]}:999", f"{uid[:6]}:{never}"),
        risks=("safe",),
        exclude=(),
    )
    p = plan_for(db, req, processes=Counter)
    assert p.explicit == {rid} and p.initial == {rid}
    assert rid in {c.finding_id for c in p.choices}  # explicit items bypass --risk
    reasons = [e.reason for e in p.excluded]
    assert reasons[:2] == [Reason.BAD_HANDLE, Reason.SCAN_NOT_FOUND]
    assert Reason.FINDING_NOT_FOUND in reasons and Reason.NOT_SELECTABLE in reasons
    # --exclude removes it again
    p = plan_for(db, dataclasses.replace(req, exclude=(f"{uid[:6]}:{rid}",)), processes=Counter)
    assert p.initial == frozenset() and p.explicit == {rid}
    # an explicit handle that is excluded at plan time leaves the explicit set
    p = plan_for(
        db, CleanRequest(select=(f"{uid[:6]}:5",)), processes=lambda: Counter({"msedge.exe": 1})
    )
    assert p.explicit == frozenset()


def test_handles_of_another_scan(db: Path) -> None:
    uid1 = scan(db, [Spec(r"a\__pycache__")])
    uid2 = scan(db, [Spec(r"__pycache__")], root=r"C:\Users\alice\other")
    p = plan_for(db, CleanRequest(select=(f"{uid1[:6]}:1", f"{uid2[:6]}:2")), processes=Counter)
    assert p.scan.scan_uid == uid1
    assert [e.reason for e in p.excluded] == [Reason.SCAN_NOT_CURRENT]


def test_scan_gates(db: Path) -> None:
    open_scan_db(db).close()  # an empty database
    with pytest.raises(CleanRefusedError) as info:
        plan_for(db)
    assert info.value.code == "no_scan" and info.value.exit_code is ExitCode.REFUSED
    uid = scan(db, [Spec(r"a\__pycache__")], finished=NOW_S - 25 * 3600)
    with pytest.raises(CleanRefusedError) as info:
        plan_for(db)
    assert info.value.code == "scan_too_old"
    assert plan_for(db, CleanRequest(max_scan_age_s=26 * 3600)).scan.scan_uid == uid
    conn = sqlite3.connect(db)
    conn.execute("UPDATE scan SET status = 'aborted'")
    conn.commit()
    conn.close()
    with pytest.raises(CleanRefusedError) as info:
        plan_for(db, CleanRequest(select=(f"{uid[:6]}:1",)))
    assert info.value.code == "scan_not_current"


VALID = [
    Spec("s", risk="safe"),
    Spec("ls", risk="likely_safe", default_selected=False),
    Spec("r", risk="review", default_selected=False, bulk_ok=False),
    Spec("u", rule=None, source="unmatched", risk="review", default_selected=False, bulk_ok=False),
    Spec(
        "n",
        risk="likely_safe",
        selectable=False,
        default_selected=False,
        bulk_ok=False,
        block_reason="reparse_point",
    ),
    Spec(
        "p",
        rule=None,
        source="protected",
        risk="never",
        action="explain_only",
        selectable=False,
        default_selected=False,
        bulk_ok=False,
    ),
    Spec(
        "c",
        rule="ml.ollama_models",
        risk="review",
        action="native_command",
        selectable=False,
        default_selected=False,
        bulk_ok=False,
    ),
]


@settings(
    max_examples=25, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(
    picks=st.lists(st.sampled_from(range(len(VALID))), min_size=1, max_size=8),
    texts=st.lists(st.text(alphabet="0123456789g.-, safenor?", max_size=12), max_size=4),
)
def test_plan_and_grammar_never_select_non_bulk(
    tmp_path_factory: pytest.TempPathFactory, picks: list[int], texts: list[str]
) -> None:
    db = tmp_path_factory.mktemp("prop") / "scan.db"
    specs = [dataclasses.replace(VALID[k], rel=f"{VALID[k].rel}{i}") for i, k in enumerate(picks)]
    scan(db, specs)
    plan = plan_for(db, processes=Counter)
    conn = open_scan_db(db, readonly=True)
    try:
        from storage_advisor.store import queries

        rows = {t.finding.id: t.finding for t in queries.finding_targets(conn, plan.scan.id)}
    finally:
        conn.close()
    allowed = {fid for fid, f in rows.items() if f.selectable and f.bulk_ok and f.action == "trash"}
    assert {c.finding_id for c in plan.choices} <= {fid for fid, f in rows.items() if f.selectable}
    selected = plan.initial
    assert selected <= allowed
    for text in texts:
        try:
            selected = apply_selection(selected, text, plan.choices)
        except SelectionError:
            continue
        assert selected <= allowed


# --- capacity plan -----------------------------------------------------------------------------


def test_capacity_plan() -> None:
    a, b, c = (
        item(ROOT + r"\a", alloc=600 * 2**20),
        item(ROOT + r"\b", alloc=600 * 2**20),
        item(ROOT + r"\c", alloc=1),
    )
    (vp,) = capacity_plan([a, b, c], volume_probe())
    assert (vp.root, vp.fit_items, vp.over_items, vp.reason) == ("C:\\", 2, 1, Reason.BIN_CAPACITY)
    assert vp.fit_bytes == 600 * 2**20 + 10 and vp.capacity == 2**30
    (vp,) = capacity_plan([a, c], volume_probe())
    assert vp.reason is None and vp.over_items == 0
    bad = dataclasses.replace(volume_probe(), volume_guid=lambda r: None)
    (vp,) = capacity_plan([a, c], bad)
    assert vp.root is None and vp.over_items == 2 and vp.reason is Reason.NO_VOLUME_GUID
    assert capacity_plan([]) == []


# --- classification ----------------------------------------------------------------------------


def _fs_with(*paths: str) -> FakeFs:
    fs = FakeFs()
    for p in paths:
        fs.add(p, is_dir=True)
    return fs


def test_classify() -> None:
    it = item(ROOT + r"\__pycache__")
    r_path = BIN + r"\$RAAA"
    ok = ShellResult(performed=True, newly_created=r_path)
    assert classify(it, ok, _fs_with(r_path).probe()).outcome is Outcome.RECYCLED
    # still present
    present = _fs_with(it.path).probe()
    res = classify(it, ShellResult(False, -2147467260, sink_refused=True), present)
    assert (res.outcome, res.reason) == (Outcome.REFUSED, Reason.SHELL_REFUSED)
    assert "0x80004004" in res.detail
    res = classify(it, ShellResult(False, None, stage="unexpected", error="KeyError"), present)
    assert (res.outcome, res.reason) == (Outcome.ERROR, Reason.EXECUTOR_ERROR)
    res = classify(it, ShellResult(False, -2147467260, alarm=True), present)
    assert (res.outcome, res.reason) == (Outcome.REFUSED, Reason.PERMANENT_DELETE)
    # gone, but no proof it reached the Recycle Bin
    for shell, fs in (
        (ShellResult(True), _fs_with()),
        (ShellResult(True, newly_created=r_path), _fs_with()),
        (ShellResult(True, newly_created=r"C:\elsewhere\$RAAA"), _fs_with(r"C:\elsewhere\$RAAA")),
        (
            ShellResult(True, newly_created=r"D:\$Recycle.Bin\S\$RAAA"),
            _fs_with(r"D:\$Recycle.Bin\S\$RAAA"),
        ),
        (ShellResult(True, newly_created=r"C:\$Recycle.Bin"), _fs_with(r"C:\$Recycle.Bin")),
        (ShellResult(True, alarm=True, newly_created=r_path), _fs_with(r_path)),
        (ShellResult(False, -1, newly_created=r_path), _fs_with(r_path)),
    ):
        res = classify(it, shell, fs.probe())
        assert (res.outcome, res.reason) == (Outcome.PERMANENT, Reason.PERMANENT_DELETE), shell
        assert res.alarm


# --- execute -----------------------------------------------------------------------------------


def _pyc(name: str, fid: int) -> tuple[Item, str]:
    path = ROOT + "\\" + name + r"\__pycache__"
    return item(path, fid=fid, file_id=f"id-{fid}"), path


def _setup(n: int = 2) -> tuple[FakeFs, list[Item]]:
    fs = FakeFs()
    items: list[Item] = []
    for i in range(1, n + 1):
        it, path = _pyc(f"m{i}", i)
        fs.add(path, is_dir=True, file_id=f"id-{i}")
        fs.add(path + r"\x.pyc", size=10)
        items.append(it)
    return fs, items


def run(
    items: list[Item], rt: service.CleanRuntime, tmp_path: Path, **kw: object
) -> list[ItemResult]:
    kw.setdefault("scan_gate", no_gate)
    return execute(items, ctx=make_ctx(), rules=RULES, audit=AuditLog(tmp_path), runtime=rt, **kw)  # type: ignore[arg-type]


def test_execute_recycles_and_audits(tmp_path: Path) -> None:
    fs, items = _setup()
    rec = FakeRecycler(fs)
    seen: list[ItemResult] = []
    results = run(items, runtime(fs, rec), tmp_path, on_result=seen.append)
    assert [r.outcome for r in results] == [Outcome.RECYCLED, Outcome.RECYCLED] and seen == results
    assert rec.calls == [i.path for i in items] and rec.entered == rec.exited == 1
    recs = list(read_records(tmp_path))
    assert [r["event"] for r in recs] == ["before", "after", "before", "after"]
    assert recs[1]["recycle_name"] == "$R000001"


def test_execute_refuses_whole_run(tmp_path: Path) -> None:
    fs, items = _setup(1)
    with pytest.raises(CleanRefusedError) as info:
        run(items, runtime(fs, platform="linux"), tmp_path)
    assert info.value.code == "not_windows"
    with pytest.raises(CleanRefusedError) as info:
        run(items, runtime(fs, elevated=True), tmp_path)
    assert info.value.code == "elevated"

    @contextmanager
    def broken() -> Iterator[FakeRecycler]:
        raise ImportError("no pywin32")
        yield  # pragma: no cover

    rt = dataclasses.replace(runtime(fs), recycler=broken)
    with pytest.raises(StadvError) as err:
        run(items, rt, tmp_path)
    assert err.value.code == "executor_unavailable"
    assert not (tmp_path / "audit.jsonl").exists()


def test_default_elevation_probe_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom() -> bool:
        raise OSError("token")

    monkeypatch.setattr(service.win_env, "is_elevated", boom)
    assert service._default_elevated() is True
    monkeypatch.setattr(service.win_env, "is_elevated", lambda: False)
    assert service._default_elevated() is False


def test_execute_default_runtime(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    fs, _ = _setup(0)
    monkeypatch.setattr(service, "CleanRuntime", lambda: runtime(fs))
    assert (
        execute([], ctx=make_ctx(), rules=RULES, audit=AuditLog(tmp_path), scan_gate=no_gate) == []
    )


def test_execute_per_item_refusals(tmp_path: Path) -> None:
    fs, items = _setup(4)
    edge = dataclasses.replace(
        items[0],
        target=dataclasses.replace(
            items[0].target,
            finding=dataclasses.replace(items[0].target.finding, rule_ids=("browser.edge_cache",)),
        ),
    )
    sync = item(items[1].path, fid=2, file_id="id-2", sync_root=True, risk="review", bulk_ok=False)
    stale = dataclasses.replace(
        items[2], target=dataclasses.replace(items[2].target, file_id="old")
    )
    rec = FakeRecycler(fs)
    rt = runtime(fs, rec, running=lambda: Counter({"msedge.exe": 1}))
    results = run([edge, sync, stale, items[3]], rt, tmp_path)
    assert [(r.outcome, r.reason) for r in results] == [
        (Outcome.REFUSED, Reason.APP_RUNNING),
        (Outcome.REFUSED, Reason.SYNC_ROOT),
        (Outcome.REFUSED, Reason.IDENTITY_CHANGED),
        (Outcome.RECYCLED, None),
    ]
    assert rec.calls == [items[3].path]
    results = run([sync], runtime(fs, rec), tmp_path, allow_sync_root=True)
    assert results[0].outcome is Outcome.RECYCLED


def test_execute_changed_items(tmp_path: Path) -> None:
    fs, items = _setup(2)
    fs.add(items[0].path + r"\new.pyc", size=1)
    fs.add(items[1].path + r"\new.pyc", size=1)
    asked: list[Verdict] = []
    results = run(items[:1], runtime(fs), tmp_path)
    assert (results[0].outcome, results[0].reason) == (Outcome.SKIPPED, Reason.CHANGED)

    def yes(_i: Item, v: Verdict) -> bool:
        asked.append(v)
        return True

    results = run(items, runtime(fs), tmp_path, confirm_changed=yes)
    assert [r.outcome for r in results] == [Outcome.RECYCLED, Outcome.RECYCLED] and len(asked) == 2

    fs, items = _setup(1)
    fs.add(items[0].path + r"\new.pyc", size=1)

    def swap(i: Item, _v: Verdict) -> bool:
        fs.ids[i.path.casefold()] = "replaced-while-asking"
        return True

    results = run(items, runtime(fs), tmp_path, confirm_changed=swap)
    assert (results[0].outcome, results[0].reason) == (Outcome.REFUSED, Reason.IDENTITY_CHANGED)


def test_execute_volume_refusal_and_capacity(tmp_path: Path) -> None:
    fs, items = _setup(2)
    big = [
        dataclasses.replace(i, target=dataclasses.replace(i.target, agg_alloc=700 * 2**20))
        for i in items
    ]
    results = run(big, runtime(fs), tmp_path)
    assert [r.outcome for r in results] == [Outcome.RECYCLED, Outcome.REFUSED]
    assert results[1].reason is Reason.BIN_CAPACITY
    nuke = volume_probe(nuke=True)
    fs, items = _setup(1)
    results = run(items, runtime(fs, volume=nuke), tmp_path)
    assert results[0].reason is Reason.NUKE_ON_DELETE


def test_alarm_aborts_the_rest_of_the_batch(tmp_path: Path) -> None:
    fs, items = _setup(3)
    rec = FakeRecycler(fs)
    gone = ShellResult(performed=True)  # no $R reported

    def vanish(path: str) -> ShellResult:
        fs.remove(path)
        return gone

    rec.script[items[0].path] = gone
    orig = rec.recycle
    rec.recycle = lambda p: vanish(p) if p == items[0].path else orig(p)  # type: ignore[method-assign]
    results = run(items, runtime(fs, rec), tmp_path)
    assert [(r.outcome, r.reason) for r in results] == [
        (Outcome.PERMANENT, Reason.PERMANENT_DELETE),
        (Outcome.REFUSED, Reason.BATCH_ABORTED),
        (Outcome.REFUSED, Reason.BATCH_ABORTED),
    ]
    after = [r for r in read_records(tmp_path) if r["event"] == "after"]
    assert after[0]["outcome"] == "permanent"


def test_preserved_alarm_also_aborts(tmp_path: Path) -> None:
    fs, items = _setup(2)
    rec = FakeRecycler(
        fs, script={items[0].path: ShellResult(False, -2147467260, alarm=True, sink_refused=True)}
    )
    results = run(items, runtime(fs, rec), tmp_path)
    assert [(r.outcome, r.reason) for r in results] == [
        (Outcome.REFUSED, Reason.PERMANENT_DELETE),
        (Outcome.REFUSED, Reason.BATCH_ABORTED),
    ]


def test_audit_failures_stop_the_batch(tmp_path: Path) -> None:
    fs, items = _setup(2)
    rec = FakeRecycler(fs)
    log = AuditLog(tmp_path / "no-such-dir")
    results = execute(
        items, ctx=make_ctx(), rules=RULES, audit=log, scan_gate=no_gate, runtime=runtime(fs, rec)
    )
    assert [r.reason for r in results] == [Reason.EXECUTOR_ERROR, Reason.BATCH_ABORTED]
    assert rec.calls == []  # never executed without the "before" record

    fs, items = _setup(2)
    rec = FakeRecycler(fs)

    class FailingAfter(AuditLog):
        def after(self, result: ItemResult, seq: int) -> None:
            raise OSError("disk full")

    log = FailingAfter(tmp_path)
    results = execute(
        items, ctx=make_ctx(), rules=RULES, audit=log, scan_gate=no_gate, runtime=runtime(fs, rec)
    )
    assert [r.outcome for r in results] == [Outcome.RECYCLED, Outcome.REFUSED]
    assert results[1].reason is Reason.BATCH_ABORTED and len(rec.calls) == 1


def test_default_runtime_fields() -> None:
    rt = service.CleanRuntime()
    assert rt.platform == sys.platform and rt.recycler is service.ShellRecycler
