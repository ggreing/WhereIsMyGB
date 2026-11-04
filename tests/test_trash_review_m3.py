r"""Regression tests for the independent M3 safety review (fakes only; nothing real moves).

Each section names the review finding it pins down:

1. identity re-checked right before the shell call;
2. the 260 limit counts UTF-16 code units;
3. Ctrl+C / exceptions mid-item keep the outcome (and ``history`` shows orphans);
4. a target recreated after a successful recycle is still *recycled*;
5. negative selectors remove every kind of item;
6. bad ``--exclude`` handles refuse the run;
7. ``history`` only probes real Recycle Bin item paths and survives malformed lines;
8. the scan gate and the process list are re-applied at execution time;
plus the shell timeout, the registry type checks and ``contents`` skips.
"""

from __future__ import annotations

import dataclasses
import json
import sqlite3
import sys
import threading
from collections import Counter
from pathlib import Path

import pytest

from fixtures.scandb import Spec, write_scan
from fixtures.system import make_ctx
from fixtures.trash import BIN, NOW_S, FakeFs, FakeRecycler, item, runtime, volume_probe
from storage_advisor.core.errors import ExitCode
from storage_advisor.rules.loader import load_builtin_rules
from storage_advisor.store import queries
from storage_advisor.store.schema import open_scan_db
from storage_advisor.trash import service
from storage_advisor.trash.audit import AUDIT_FILE_NAME, AuditLog, read_records
from storage_advisor.trash.guard import Guard
from storage_advisor.trash.history import ORPHANED, is_bin_item_path, load_history
from storage_advisor.trash.model import (
    MAX_PATH_CHARS,
    Item,
    ItemResult,
    Outcome,
    Reason,
    utf16_len,
)
from storage_advisor.trash.selection import Choice, apply_selection
from storage_advisor.trash.service import (
    CleanRequest,
    CleanUsageError,
    build_plan,
    execute,
    scan_gate_for,
)
from storage_advisor.trash.shellop import (
    ComApi,
    RecycleTimeoutError,
    ShellRecycler,
    ShellResult,
)
from storage_advisor.trash.volume import VolumeGate

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows paths")

RULES = {r.id: r for r in load_builtin_rules()}
ROOT = r"C:\Users\alice\proj"
EMOJI = "\U0001f600"


def no_gate(_item: Item) -> None:
    return None


def _pyc(name: str, fid: int, fs: FakeFs | None = None) -> tuple[Item, str]:
    path = ROOT + "\\" + name + r"\__pycache__"
    if fs is not None:
        fs.add(path, is_dir=True, file_id=f"id-{fid}")
        fs.add(path + r"\x.pyc", size=10)
    return item(path, fid=fid, file_id=f"id-{fid}"), path


def run(
    items: list[Item], rt: service.CleanRuntime, tmp_path: Path, **kw: object
) -> list[ItemResult]:
    kw.setdefault("scan_gate", no_gate)
    return execute(items, ctx=make_ctx(), rules=RULES, audit=AuditLog(tmp_path), runtime=rt, **kw)  # type: ignore[arg-type]


# --- 1. identity right before the shell call -----------------------------------------------------


def test_identity_swapped_during_the_walk_is_refused(tmp_path: Path) -> None:
    fs = FakeFs()
    it, path = _pyc("m1", 1, fs)
    real_listdir = fs.listdir

    def swapping_listdir(p: str) -> list[object]:
        out = real_listdir(p)
        fs.ids[fs._k(path)] = "id-OTHER"  # replaced (rename into place) mid-walk
        return out  # type: ignore[return-value]

    fs.listdir = swapping_listdir  # type: ignore[method-assign,assignment]
    rec = FakeRecycler(fs)
    results = run([it], runtime(fs, rec), tmp_path)
    assert (results[0].outcome, results[0].reason) == (Outcome.REFUSED, Reason.IDENTITY_CHANGED)
    assert rec.calls == []
    events = [(r["event"], r.get("outcome")) for r in read_records(tmp_path)]
    assert events == [("before", None), ("after", "refused")]


def test_shell_gets_the_revalidated_canonical_path(tmp_path: Path) -> None:
    fs = FakeFs()
    it, path = _pyc("m1", 1, fs)
    rec = FakeRecycler(fs)
    fs.canon[fs._k(path)] = path  # on-disk casing as canonical() reports it
    run([it], runtime(fs, rec), tmp_path)
    assert rec.calls == [path]
    g = Guard(make_ctx(), RULES, fs.probe())
    assert g.revalidate(it) == (Reason.MISSING, "")  # it was moved meanwhile


# --- 2. UTF-16 length --------------------------------------------------------------------------


def test_utf16_len_counts_surrogate_pairs() -> None:
    p = "C:\\" + "a" * 240 + EMOJI * 10  # 253 code points, 263 UTF-16 units
    assert len(p) < MAX_PATH_CHARS <= utf16_len(p) == 263
    assert utf16_len("abc") == 3 and utf16_len("\ud800") == 1


def test_non_bmp_paths_are_measured_in_utf16(tmp_path: Path) -> None:
    long_dir = ROOT + "\\" + "d" * 200 + "\\" + EMOJI * 15 + r"\__pycache__"
    assert len(long_dir) < MAX_PATH_CHARS <= utf16_len(long_dir)
    fs = FakeFs()
    fs.add(long_dir, is_dir=True, file_id="id-1")
    it = item(long_dir, files=0, logical=0)
    v = Guard(make_ctx(), RULES, fs.probe()).check(it)
    assert v.reason is Reason.PATH_TOO_LONG and v.detail == str(utf16_len(long_dir))
    refused = VolumeGate(volume_probe()).admit(long_dir, 1)
    assert refused is not None and refused[0] is Reason.PATH_TOO_LONG
    child = ROOT + r"\m\__pycache__"
    fs = FakeFs()
    fs.add(child, is_dir=True, file_id="id-1")
    fs.add(child + "\\" + "f" * 210 + EMOJI * 10 + ".pyc", size=10)
    v = Guard(make_ctx(), RULES, fs.probe()).check(item(child))
    assert v.reason is Reason.PATH_TOO_LONG


def test_plan_excludes_non_bmp_long_paths(tmp_path: Path) -> None:
    db = tmp_path / "scan.db"
    write_scan(db, ROOT, [Spec("e" * 180 + "\\" + EMOJI * 32 + r"\__pycache__")])
    conn = open_scan_db(db, readonly=True)
    try:
        plan = build_plan(conn, CleanRequest(), rules=RULES, processes=Counter)
    finally:
        conn.close()
    assert [e.reason for e in plan.excluded] == [Reason.PATH_TOO_LONG]


# --- 3. interruptions -------------------------------------------------------------------------


class _Interrupting(FakeRecycler):
    def recycle(self, path: str) -> ShellResult:
        super().recycle(path)
        raise KeyboardInterrupt


def test_ctrl_c_after_the_shell_call_keeps_the_outcome(tmp_path: Path) -> None:
    fs = FakeFs()
    it, path = _pyc("m1", 1, fs)
    seen: list[ItemResult] = []
    with pytest.raises(KeyboardInterrupt):
        run([it], runtime(fs, _Interrupting(fs)), tmp_path, on_result=seen.append)
    recs = list(read_records(tmp_path))
    assert [r["event"] for r in recs] == ["before", "after"]
    assert recs[1]["outcome"] == "interrupted" and recs[1]["target_present"] is False
    assert "check the Recycle Bin" in recs[1]["detail"]
    assert seen[0].outcome is Outcome.INTERRUPTED and seen[0].alarm
    hist = load_history(tmp_path, lexists=lambda p: True, drive_fixed=lambda r: True)
    assert [(e.outcome, e.in_bin) for e in hist.entries] == [("interrupted", None)]


def test_exception_in_classification_is_recorded_then_raised(tmp_path: Path) -> None:
    fs = FakeFs()
    it, _path = _pyc("m1", 1, fs)
    real = fs.lexists

    def lexists(p: str) -> bool:
        if p.startswith(BIN):
            raise RuntimeError("probe")
        return real(p)

    probe = dataclasses.replace(fs.probe(), lexists=lexists)
    rt = dataclasses.replace(runtime(fs), fs=probe)
    with pytest.raises(RuntimeError, match="probe"):
        run([it], rt, tmp_path)
    after = [r for r in read_records(tmp_path) if r["event"] == "after"]
    assert after[0]["outcome"] == "interrupted" and after[0]["detail"].startswith("RuntimeError")


def test_interrupted_state_unknown_and_present(tmp_path: Path) -> None:
    fs = FakeFs()
    it, path = _pyc("m1", 1, fs)
    calls = {"n": 0}
    real_entry = fs.entry

    def flaky_entry(p: str) -> object:
        calls["n"] += 1
        if calls["n"] > 100:
            raise OSError("listing failed")
        return real_entry(p)

    class StillThere(FakeRecycler):
        def recycle(self, p: str) -> ShellResult:
            calls["n"] = 1000  # every later probe fails
            raise KeyboardInterrupt

    probe = dataclasses.replace(fs.probe(), entry=flaky_entry)  # type: ignore[arg-type]
    rt = dataclasses.replace(runtime(fs, StillThere(fs)), fs=probe)
    with pytest.raises(KeyboardInterrupt):
        run([it], rt, tmp_path)
    res = service._observed(it, fs.probe(), Outcome.INTERRUPTED, Reason.INTERRUPTED, "x")
    assert res.target_present is True and not res.alarm and "still present" in res.detail
    after = [r for r in read_records(tmp_path) if r["event"] == "after"][0]
    assert after["target_present"] is None and "unknown" in after["detail"]


def test_history_shows_orphaned_before_records(tmp_path: Path) -> None:
    it = item(ROOT + r"\x\__pycache__", fid=3)
    log = AuditLog(tmp_path, clock=lambda: 100.0, batch="b1")
    log.before(it, 1)  # the process died here
    log.before(it, 2)
    log.after(ItemResult(it, Outcome.REFUSED, Reason.LOCKED), 2)
    hist = load_history(tmp_path, lexists=lambda p: True, drive_fixed=lambda r: True)
    assert sorted((e.outcome, e.reason) for e in hist.entries) == [
        ("interrupted", ORPHANED),
        ("refused", "locked"),
    ]


# --- 4. recreated target -------------------------------------------------------------------------


def test_recreated_target_is_still_recycled(tmp_path: Path) -> None:
    fs = FakeFs()
    it, path = _pyc("m1", 1, fs)

    class Regen(FakeRecycler):
        def recycle(self, p: str) -> ShellResult:
            res = super().recycle(p)
            self.fs.add(p, is_dir=True, file_id="id-new")  # an app recreates the folder
            return res

    results = run([it], runtime(fs, Regen(fs)), tmp_path)
    assert results[0].outcome is Outcome.RECYCLED and results[0].recycle_path is not None
    assert results[0].detail == "the target was recreated after the move"
    after = [r for r in read_records(tmp_path) if r["event"] == "after"][0]
    assert after["recycle_path"] == results[0].recycle_path
    # same file ID still there: the shell did not move it, whatever it claims
    fs = FakeFs()
    it, path = _pyc("m2", 2, fs)
    claim = ShellResult(True, newly_created=BIN + r"\$RX")
    fs.add(BIN + r"\$RX", is_dir=True)
    res = service.classify(it, claim, fs.probe())
    assert (res.outcome, res.reason) == (Outcome.REFUSED, Reason.SHELL_REFUSED)


# --- 5. negative selectors -----------------------------------------------------------------------


def test_negative_selectors_remove_non_bulk_items() -> None:
    pool = [
        Choice(1, 1, 1, 1, "review", False),
        Choice(2, 2, 1, 2, "review", True),
        Choice(3, 3, 2, 1, "safe", False),
    ]
    assert apply_selection({1, 2}, "-g1", pool) == frozenset()
    assert apply_selection({1, 2}, "-1-2", pool) == frozenset()
    assert apply_selection({1, 3}, "-safe", pool) == {1}
    assert apply_selection(set(), "g1, 1-3, safe", pool) == {2}  # adding stays bulk-only


# --- 6. --exclude ------------------------------------------------------------------------------


def test_bad_exclude_handles_refuse_the_run(tmp_path: Path) -> None:
    db = tmp_path / "scan.db"
    row = write_scan(db, ROOT, [Spec(r"a\__pycache__")])
    conn = open_scan_db(db, readonly=True)
    try:
        good = f"{row.scan_uid[:6]}:1"
        plan = build_plan(conn, CleanRequest(exclude=(good,)), rules=RULES, processes=Counter)
        assert plan.initial == frozenset()
        bad = ("bogus", "ffffff:1", f"{row.scan_uid[:6]}:99")
        with pytest.raises(CleanUsageError) as info:
            build_plan(conn, CleanRequest(exclude=(good, *bad)), rules=RULES, processes=Counter)
    finally:
        conn.close()
    assert info.value.exit_code is ExitCode.USAGE and info.value.code == "bad_exclude"
    assert all(h in info.value.message for h in bad) and good not in info.value.message


# --- 7. history ---------------------------------------------------------------------------------


def _audit(tmp_path: Path, *recs: object) -> None:
    lines = [r if isinstance(r, str) else json.dumps(r) for r in recs]
    (tmp_path / AUDIT_FILE_NAME).write_text("\n".join(lines) + "\n", encoding="utf-8")


GOOD = {"event": "after", "outcome": "recycled", "time": 5, "size": 1, "path": r"C:\x"}


def test_history_never_probes_foreign_paths(tmp_path: Path) -> None:
    foreign = [
        r"\\evil\share\x",
        r"C:\Users\alice\Documents\$Rfake",
        r"C:\$Recycle.Bin\S-1-5-21-1\..\..\Windows",
        r"C:\$Recycle.Bin\S-1-5-21-1\$R\sub",
        "relative$R",
    ]
    _audit(tmp_path, *({**GOOD, "recycle_path": p} for p in foreign))
    probed: list[str] = []
    hist = load_history(
        tmp_path, lexists=lambda p: probed.append(p) or True, drive_fixed=lambda r: True
    )
    assert probed == [] and all(e.in_bin is None for e in hist.entries)
    ok = BIN + r"\$RAB12CD.txt"
    _audit(tmp_path, {**GOOD, "recycle_path": ok})
    hist = load_history(
        tmp_path, lexists=lambda p: probed.append(p) or True, drive_fixed=lambda r: True
    )
    assert probed == [ok] and hist.entries[0].in_bin is True
    removable = load_history(tmp_path, lexists=lambda p: True, drive_fixed=lambda r: False)
    assert removable.entries[0].in_bin is None
    assert is_bin_item_path(ok, lambda r: r == "C:\\")
    assert not is_bin_item_path(ok.replace("C:", "D:"), lambda r: r == "C:\\")


def test_history_skips_malformed_lines(tmp_path: Path) -> None:
    _audit(
        tmp_path,
        "not json",
        "[1, 2]",
        "",
        json.dumps({**GOOD, "time": float("nan")}),  # NaN token
        '{"event": "after", "time": Infinity, "size": 1, "path": "C:\\\\x"}',
        {**GOOD, "time": 1e300},
        {**GOOD, "time": -1},
        {**GOOD, "time": True},
        {**GOOD, "time": "5"},
        {**GOOD, "size": 10**30},
        {**GOOD, "size": -5},
        {**GOOD, "size": 1.5},
        {**GOOD, "size": False},
        {**GOOD, "path": None},
        {**GOOD, "path": ""},
        {**GOOD, "event": "weird"},
        {**GOOD, "outcome": 7, "reason": 3, "rule_ids": "x"},
        GOOD,
    )
    hist = load_history(tmp_path, lexists=lambda p: True, drive_fixed=lambda r: True)
    assert hist.skipped == 15  # every line above except the blank one and the last two
    assert [e.outcome for e in hist.entries] == ["recycled", ""]  # newest (last) first
    assert hist.entries[1].reason is None and hist.entries[1].rule_ids == ()


def test_history_default_drive_check() -> None:
    from storage_advisor.trash import history

    assert history._drive_fixed("C:\\") is True


# --- 8. gates re-applied at execution -------------------------------------------------------------


def test_scan_gate_refusals_at_execution(tmp_path: Path) -> None:
    fs = FakeFs()
    it, _path = _pyc("m1", 1, fs)
    rec = FakeRecycler(fs)
    results = run(
        [it], runtime(fs, rec), tmp_path, scan_gate=lambda i: (Reason.SCAN_TOO_OLD, "25 h")
    )
    assert (results[0].outcome, results[0].reason) == (Outcome.REFUSED, Reason.SCAN_TOO_OLD)
    assert rec.calls == []


def test_scan_gate_for(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = tmp_path / "scan.db"
    missing = scan_gate_for(tmp_path / "none.db")
    refused = missing(item(ROOT, scan_uid="00000000"))
    assert refused is not None and refused[0] is Reason.SCAN_NOT_FOUND
    row = write_scan(db, ROOT, [Spec(r"a\__pycache__")])
    finished = row.finished_at or 0
    it = item(ROOT + r"\a\__pycache__", scan_uid=row.scan_uid)
    assert scan_gate_for(db, 3600, lambda: finished + 10)(it) is None
    old = scan_gate_for(db, 3600, lambda: finished + 7200)(it)
    assert old is not None and old[0] is Reason.SCAN_TOO_OLD
    gone = scan_gate_for(db)(item(ROOT, scan_uid="feedbeef"))
    assert gone == (Reason.SCAN_NOT_FOUND, "feedbe")
    write_scan(db, ROOT, [Spec(r"b\__pycache__")])  # replaces the old scan of ROOT
    stale = scan_gate_for(db, 3600, lambda: finished + 10)(it)
    assert stale is not None and stale[0] is Reason.SCAN_NOT_FOUND

    def broken(_conn: object, _uid: str) -> object:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(queries, "scan_by_uid", broken)
    err = scan_gate_for(db)(it)
    assert err is not None and err[0] is Reason.SCAN_NOT_FOUND and "disk I/O" in err[1]


def test_scan_gate_not_current(tmp_path: Path) -> None:
    db = tmp_path / "scan.db"
    row = write_scan(db, ROOT, [Spec(r"a\__pycache__")])
    conn = sqlite3.connect(db)
    conn.execute("UPDATE scan SET status = 'aborted'")
    conn.commit()
    conn.close()
    it = item(ROOT + r"\a\__pycache__", scan_uid=row.scan_uid)
    res = scan_gate_for(db, 10**9, lambda: float(row.finished_at or 0))(it)
    assert res is not None and res[0] is Reason.SCAN_NOT_CURRENT


def test_process_list_is_refreshed_per_item(tmp_path: Path) -> None:
    fs = FakeFs()
    a, _ = _pyc("m1", 1, fs)
    b, _ = _pyc("m2", 2, fs)
    edge = dataclasses.replace(
        b,
        target=dataclasses.replace(
            b.target,
            finding=dataclasses.replace(b.target.finding, rule_ids=("browser.edge_cache",)),
        ),
    )
    snapshots = iter([Counter(), Counter({"msedge.exe": 1})])
    rt = runtime(fs, running=lambda: next(snapshots))
    results = run([a, edge], rt, tmp_path)
    assert [r.outcome for r in results] == [Outcome.RECYCLED, Outcome.REFUSED]
    assert results[1].reason is Reason.APP_RUNNING


# --- timeouts ---------------------------------------------------------------------------


class _Hanging(FakeRecycler):
    def recycle(self, path: str) -> ShellResult:
        raise RecycleTimeoutError("no result after 600 s")


def test_timeout_stops_the_batch_and_is_audited(tmp_path: Path) -> None:
    fs = FakeFs()
    a, _ = _pyc("m1", 1, fs)
    b, _ = _pyc("m2", 2, fs)
    results = run([a, b], runtime(fs, _Hanging(fs)), tmp_path)
    assert [(r.outcome, r.reason) for r in results] == [
        (Outcome.TIMEOUT, Reason.TIMEOUT),
        (Outcome.REFUSED, Reason.BATCH_ABORTED),
    ]
    assert results[0].target_present is True and not results[0].alarm
    after = [r for r in read_records(tmp_path) if r["event"] == "after"]
    assert [r["outcome"] for r in after] == ["timeout"]


def _blocking_api(release: threading.Event, *, block_init: bool = False) -> ComApi:
    class Op:
        def SetOperationFlags(self, _f: int) -> None:
            return None

        def DeleteItem(self, _i: object, _s: object) -> None:
            return None

        def PerformOperations(self) -> None:
            release.wait(10)

    def init() -> None:
        if block_init:
            release.wait(10)

    return ComApi(
        co_initialize=init,
        co_uninitialize=lambda: None,
        create_item=lambda p: p,
        create_operation=Op,
        wrap_sink=lambda s: s,
        item_path=lambda i: None,
        com_error=OSError,
        abort_error=RuntimeError,
    )


def test_shell_recycler_item_and_join_timeouts() -> None:
    release = threading.Event()
    rec = ShellRecycler(lambda: _blocking_api(release), item_timeout=0.05, join_timeout=0.05)
    with rec:
        with pytest.raises(RecycleTimeoutError):
            rec.recycle(r"C:\x")
        with pytest.raises(RuntimeError, match="not running"):
            rec.recycle(r"C:\y")  # never after a timeout
    release.set()
    slow = threading.Event()
    starting = ShellRecycler(lambda: _blocking_api(slow, block_init=True), join_timeout=0.05)
    with pytest.raises(RecycleTimeoutError, match="did not start"), starting:
        pass  # pragma: no cover - never entered
    slow.set()


# --- registry types, contents skips ------------------------------------------------------


@pytest.mark.parametrize("field", ["no_recycle_files", "bin_settings", "size_policy"])
def test_registry_values_of_the_wrong_type_refuse_the_volume(field: str) -> None:
    def bad(*_a: object) -> object:
        raise ValueError("HKCU\\x\\NukeOnDelete is not an integer: '0'")

    gate = VolumeGate(dataclasses.replace(volume_probe(), **{field: bad}))
    refused = gate.admit(ROOT, 1)
    assert refused is not None and refused[0] is Reason.POLICY_UNKNOWN


def test_contents_children_that_are_too_new_or_in_use_are_skipped(tmp_path: Path) -> None:
    temp = r"C:\Users\alice\AppData\Local\Temp"
    fs = FakeFs()
    young = temp + r"\young.tmp"
    used = temp + r"\used.tmp"
    fs.add(young, size=1, file_id="id-1", mtime=(NOW_S - 3600) * 10**9)
    fs.add(used, size=1, file_id="id-2")
    fs.locked.add(used.casefold())
    a = item(
        young,
        kind="file",
        fid=1,
        file_id="id-1",
        logical=1,
        rule_ids=("windows.user_temp",),
        mtime=(NOW_S - 3600) * 10**9,
    )
    b = item(used, kind="file", fid=2, file_id="id-2", logical=1, rule_ids=("windows.user_temp",))
    results = run([a, b], runtime(fs), tmp_path)
    assert [(r.outcome, r.reason) for r in results] == [
        (Outcome.SKIPPED, Reason.TOO_RECENT),
        (Outcome.SKIPPED, Reason.LOCKED),
    ]
    # a dir rule's own age condition is a refusal, not a skip
    rules = dict(RULES)
    rules["dev.pycache"] = dataclasses.replace(
        RULES["dev.pycache"],
        conditions=dataclasses.replace(RULES["dev.pycache"].conditions, min_age_hours=48),
    )
    fs = FakeFs()
    it, path = _pyc("m1", 1, fs)
    fs.add(path + r"\new.pyc", size=1, mtime=(NOW_S - 60) * 10**9)
    v = Guard(make_ctx(), rules, fs.probe()).check(it)
    assert v.reason is Reason.TOO_RECENT and not v.skip


def test_interrupted_alarm_property() -> None:
    it = item(ROOT)
    assert ItemResult(it, Outcome.TIMEOUT, target_present=False).alarm
    assert not ItemResult(it, Outcome.TIMEOUT, target_present=None).alarm
    assert not ItemResult(it, Outcome.INTERRUPTED, target_present=True).alarm
