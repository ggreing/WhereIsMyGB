"""A confirmed selection spanning several scans (``CleanSession.run_confirmed``, ADR-0011).

Two tiny tmp trees are scanned as two scans; the items come from the space view (its
``SpaceItem.confirmed`` hand-over) and move through the fake runtime of ``test_clean_cmd``
(the "recycler" renames into ``tmp_path``). Nothing reaches the real Recycle Bin.
"""

from __future__ import annotations

import dataclasses
import sys
from collections import Counter
from pathlib import Path

import pytest

from storage_advisor.core.appdirs import HOME_ENV, resolve_dirs
from storage_advisor.core.errors import ExitCode
from storage_advisor.rules.loader import load_rules
from storage_advisor.session.clean import Confirmed, MultiSummary, ScanRun, clean_session
from storage_advisor.session.space import SpaceView, load_space
from storage_advisor.store import queries
from storage_advisor.store.schema import SCAN_DB_NAME, open_scan_db
from storage_advisor.trash.audit import read_records
from storage_advisor.trash.model import Outcome, Reason
from storage_advisor.trash.service import CleanRefusedError, CleanRequest, Excluded
from storage_advisor.trash.shellop import ShellResult
from test_clean_cmd import MovingRecycler, _old, make_runtime, scan

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="clean is Windows-only")


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    if not str(tmp_path).upper().startswith("C:"):
        pytest.skip("tmp_path is not on the C: volume")
    root = tmp_path / "home"
    root.mkdir()
    monkeypatch.setenv(HOME_ENV, str(root))
    return root


@pytest.fixture
def rec(tmp_path: Path, home: Path) -> MovingRecycler:
    bin_dir = tmp_path / "fake-bin"
    bin_dir.mkdir()
    return MovingRecycler(bin_dir)


def make_tree(base: Path, *names: str) -> Path:
    for name in names:
        pyc = base / name / "__pycache__"
        pyc.mkdir(parents=True)
        (pyc / f"stadv-multi-{name}.pyc").write_bytes(b"x" * 100)
        (base / name / "m.py").write_text("x = 1\n")
        _old(pyc / f"stadv-multi-{name}.pyc", pyc)
    return base


@pytest.fixture
def two_scans(tmp_path: Path, rec: MovingRecycler) -> tuple[str, str]:
    scan(make_tree(tmp_path / "one", "a", "b"))
    scan(make_tree(tmp_path / "two", "c"))
    conn = open_scan_db(resolve_dirs().cache / SCAN_DB_NAME, readonly=True)
    try:
        rows = queries.completed_scans(conn)
    finally:
        conn.close()
    by_root = {Path(r.root).name: r.scan_uid for r in rows}
    return by_root["one"], by_root["two"]


def space(uids: tuple[str, ...]) -> SpaceView:
    dirs = resolve_dirs()
    rules = load_rules(dirs.data).by_id
    return load_space(dirs.cache / SCAN_DB_NAME, uids, rules=rules, lang="en", processes=Counter)


def checked(view: SpaceView) -> list[Confirmed]:
    out = [i.confirmed() for i in view.items if i.movable]
    return [c for c in out if c is not None]


def test_one_selection_moves_items_of_two_scans(
    two_scans: tuple[str, str], rec: MovingRecycler
) -> None:
    view = space(two_scans)
    items = checked(view)
    assert {c.scan_uid for c in items} == set(two_scans) and len(items) == 3
    seen: list[str] = []
    with clean_session(CleanRequest(), make_runtime(rec)) as s:
        summary = s.run_confirmed(items, on_result=lambda r: seen.append(r.item.handle))
    first_seen = list(dict.fromkeys(c.scan_uid for c in items))
    assert [run.scan_uid for run in summary.runs] == first_seen
    assert set(first_seen) == set(two_scans)
    assert summary.recycled == 3 and summary.exit_code is ExitCode.OK
    assert summary.moved_bytes > 0 and not summary.alarm and not summary.unfinished
    assert len(seen) == 3 and summary.excluded == ()
    assert all(not Path(c.path).exists() for c in items)
    events = [r["event"] for r in read_records(resolve_dirs().data)]
    assert events.count("before") == 3 and events.count("after") == 3


def test_a_refused_scan_does_not_stop_the_others(
    two_scans: tuple[str, str], rec: MovingRecycler
) -> None:
    items = checked(space(two_scans))
    gone = Confirmed("f" * 32, 1, "c:\\nowhere", "C:\\nowhere")
    with clean_session(CleanRequest(), make_runtime(rec)) as s:
        summary = s.run_confirmed([gone, *items])
    first = summary.runs[0]
    assert (first.scan_uid, first.summary, first.refused) == ("f" * 32, None, "scan_not_found")
    assert [e.reason for e in first.excluded] == [Reason.SCAN_NOT_FOUND]
    assert summary.recycled == 3 and summary.exit_code is ExitCode.PARTIAL
    with clean_session(CleanRequest(), make_runtime(rec)) as s:
        only_gone = s.run_confirmed([gone])
    assert only_gone.exit_code is ExitCode.REFUSED and only_gone.results == ()


def test_an_alarm_stops_the_remaining_scans(two_scans: tuple[str, str], tmp_path: Path) -> None:
    class Nuking(MovingRecycler):
        def recycle(self, path: str) -> ShellResult:
            self.calls.append(path)
            Path(path).rename(self.bin_dir / f"gone{len(self.calls)}")
            return ShellResult(True, pre_calls=1, newly_created=None)

    nuke = Nuking(tmp_path / "fake-bin")
    items = checked(space(two_scans))
    first_uid = items[0].scan_uid
    ordered = sorted(items, key=lambda c: c.scan_uid != first_uid)
    with clean_session(CleanRequest(), make_runtime(nuke)) as s:
        summary = s.run_confirmed(ordered)
    assert summary.alarm and summary.exit_code is ExitCode.ERROR
    assert len(nuke.calls) == 1  # the first item only; its batch and the next scan stop
    last = summary.runs[-1]
    assert last.summary is None and last.excluded
    assert {e.reason for e in last.excluded} == {Reason.BATCH_ABORTED}
    first = summary.runs[0]
    assert first.summary is not None
    assert [r.outcome for r in first.summary.results][0] is Outcome.PERMANENT


def _scan_two_first(items: list[Confirmed], two: str) -> list[Confirmed]:
    """Scan "two" (one item) first, then scan "one"."""
    return sorted(items, key=lambda c: c.scan_uid != two)


def test_an_audit_failure_on_the_last_item_stops_the_next_scans(
    two_scans: tuple[str, str], rec: MovingRecycler, monkeypatch: pytest.MonkeyPatch
) -> None:
    from storage_advisor.trash.audit import AuditLog

    def fail_after(self: AuditLog, *_a: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(AuditLog, "after", fail_after)
    one, two = two_scans
    items = _scan_two_first(checked(space(two_scans)), two)
    with clean_session(CleanRequest(), make_runtime(rec)) as s:
        summary = s.run_confirmed(items)
    first, second = summary.runs
    assert first.scan_uid == two and first.summary is not None
    assert [r.outcome for r in first.summary.results] == [Outcome.RECYCLED]  # its real result
    assert first.summary.aborted is not None and "audit.jsonl" in first.summary.aborted
    assert second.scan_uid == one and second.summary is None
    assert {e.reason for e in second.excluded} == {Reason.BATCH_ABORTED}
    assert len(rec.calls) == 1


def test_an_ordinary_item_error_does_not_stop_the_run(
    two_scans: tuple[str, str], tmp_path: Path
) -> None:
    class Busy(MovingRecycler):
        def recycle(self, path: str) -> ShellResult:
            if not self.calls:
                self.calls.append(path)
                return ShellResult(False, error="file in use")  # nothing moved
            return super().recycle(path)

    busy = Busy(tmp_path / "fake-bin")
    one, two = two_scans
    items = _scan_two_first(checked(space(two_scans)), two)
    with clean_session(CleanRequest(), make_runtime(busy)) as s:
        summary = s.run_confirmed(items)
    first = summary.runs[0].summary
    assert first is not None and first.aborted is None
    assert [(r.outcome, r.reason) for r in first.results] == [
        (Outcome.ERROR, Reason.EXECUTOR_ERROR)
    ]
    assert summary.recycled == 2 and summary.exit_code is ExitCode.PARTIAL


def test_an_exception_keeps_the_scans_already_run(
    two_scans: tuple[str, str], tmp_path: Path
) -> None:
    class Interrupting(MovingRecycler):
        def recycle(self, path: str) -> ShellResult:
            if self.calls:
                raise KeyboardInterrupt
            return super().recycle(path)

    stop = Interrupting(tmp_path / "fake-bin")
    one, two = two_scans
    items = _scan_two_first(checked(space(two_scans)), two)
    seen: list[str] = []
    gone = Confirmed("f" * 32, 1, "c:\\nowhere", "C:\\nowhere")
    excluded: list[Reason] = []
    with (
        clean_session(CleanRequest(), make_runtime(stop)) as s,
        pytest.raises(KeyboardInterrupt),
    ):
        s.run_confirmed(
            [gone, *items],
            on_result=lambda r: seen.append(r.outcome.value),
            on_excluded=lambda e: excluded.append(e.reason),
        )
    last = s.last_run
    assert last is not None
    assert [run.scan_uid for run in last.runs] == ["f" * 32, two, one]
    assert last.runs[1].summary is not None and last.runs[1].summary.recycled == 1
    interrupted = last.runs[2].summary
    assert interrupted is not None and interrupted.aborted == "stopped: KeyboardInterrupt"
    assert [r.outcome for r in interrupted.results] == [Outcome.INTERRUPTED]
    assert seen == ["recycled", "interrupted"]
    assert excluded == [Reason.SCAN_NOT_FOUND]
    assert last.exit_code is ExitCode.ERROR


def test_an_executor_that_cannot_start_reports_the_rest(
    two_scans: tuple[str, str], tmp_path: Path
) -> None:
    from contextlib import contextmanager

    from storage_advisor.core.errors import StadvError

    rec = MovingRecycler(tmp_path / "fake-bin")
    starts: list[int] = []

    @contextmanager
    def flaky():  # type: ignore[no-untyped-def]
        starts.append(1)
        if len(starts) > 1:
            raise OSError("COM not available")
        yield rec

    one, two = two_scans
    items = _scan_two_first(checked(space(two_scans)), two)
    excluded: list[Excluded] = []
    with (
        clean_session(CleanRequest(), dataclasses.replace(make_runtime(rec), recycler=flaky)) as s,
        pytest.raises(StadvError) as ei,
    ):
        s.run_confirmed(items, on_excluded=excluded.append)
    assert ei.value.code == "executor_unavailable"
    last = s.last_run
    assert last is not None and last.recycled == 1
    assert last.runs[1].refused == "executor_unavailable" and last.runs[1].summary is not None
    assert last.runs[1].summary.results == ()


def test_items_that_are_no_longer_the_confirmed_ones(
    two_scans: tuple[str, str], rec: MovingRecycler
) -> None:
    items = checked(space(two_scans))
    changed = [dataclasses.replace(c, path_key=c.path_key + "-x") for c in items]
    with clean_session(CleanRequest(), make_runtime(rec)) as s:
        summary = s.run_confirmed(changed)
    assert summary.recycled == 0 and summary.exit_code is ExitCode.PARTIAL
    assert {e.reason for e in summary.excluded} == {Reason.NOT_CONFIRMED}
    assert all(run.summary is not None and run.summary.results == () for run in summary.runs)


def test_elevated_refuses_before_anything_moves(
    two_scans: tuple[str, str], rec: MovingRecycler
) -> None:
    items = checked(space(two_scans))
    with (
        clean_session(CleanRequest(), make_runtime(rec, elevated=lambda: True)) as s,
        pytest.raises(CleanRefusedError) as ei,
    ):
        s.run_confirmed(items)
    assert ei.value.code == "elevated" and rec.calls == []


def test_empty_selection_and_summary_helpers() -> None:
    assert MultiSummary(()).exit_code is ExitCode.OK
    refused = MultiSummary((ScanRun("u", None, (), refused="scan_too_old"),))
    assert refused.exit_code is ExitCode.REFUSED and refused.recycled == 0
    assert refused.moved_bytes == 0 and not refused.alarm and not refused.unfinished


def test_unknown_refusal_codes_map_to_not_current() -> None:
    from storage_advisor.session.clean import _refusal_reason

    assert _refusal_reason("scan_too_old") is Reason.SCAN_TOO_OLD
    assert _refusal_reason("something_else") is Reason.SCAN_NOT_CURRENT
