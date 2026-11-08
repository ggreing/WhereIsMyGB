r"""Synthetic results and a fake backend for the GUI tests (no scan, no Qt, no system).

:func:`results_data` builds a ``ResultsData`` with

* g1: two SAFE ``dev.pycache`` items (``bulk_ok``, selected by default) and one LIKELY
  SAFE item that is ``bulk_ok`` but not default-selected,
* g2: one REVIEW item (not ``bulk_ok``) in the same group as a SAFE one,
* g3: a REVIEW-only group (a large folder no rule explains),
* an excluded item (application running) and an admin-only exclusion,
* protected, structural and native-command findings that are not selectable,
* one command row (``docker system prune``).

:class:`FakeBackend` implements ``gui.backend.Backend`` from such data and records what
the window asks it to do; ``execute`` "recycles" every handle it gets.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from fixtures.trash import NOW_S, item
from storage_advisor.core.models import (
    Media,
    ProgressCallback,
    ScanProgress,
    ScanRow,
    ScanStats,
    ScanStatus,
)
from storage_advisor.doctor.checks import Check, DoctorReport, Status
from storage_advisor.gui.backend import CleanStatus, ExecutionReport, ResultsData, Suggestion
from storage_advisor.platform.recycle import StorageSense
from storage_advisor.rules.loader import load_rules
from storage_advisor.scan.service import PhaseCallback, ScanOutcome
from storage_advisor.session.clean import CleanSummary
from storage_advisor.session.plan import ExecutionPlan, PlanExclusion, PlanRow
from storage_advisor.store.queries import FindingRow
from storage_advisor.trash.history import History, HistoryEntry
from storage_advisor.trash.model import Item, ItemResult, Outcome, Reason
from storage_advisor.trash.selection import Choice
from storage_advisor.trash.service import Excluded, Group, Plan, PoolItem, VolumePlan

__all__ = ["ROOT", "UID", "FakeBackend", "finding", "results_data"]

UID = "abcdef0123456789abcdef0123456789"
ROOT = "C:\\work"


def scan_row(*, finished: int = NOW_S) -> ScanRow:
    return ScanRow(
        id=1,
        scan_uid=UID,
        root=ROOT,
        root_key="c:\\work",
        started_at=finished - 60,
        finished_at=finished,
        status=ScanStatus.COMPLETED,
        strategy="sequential",
        media=Media.SSD,
        fs_type="ntfs",
        volume_serial=1,
        cluster_size=4096,
        entries=100,
        errors=0,
    )


def finding(
    fid: int,
    path: str,
    *,
    source: str = "rule",
    rule_ids: tuple[str, ...] = ("dev.pycache",),
    risk: str = "safe",
    action: str = "trash",
    selectable: bool = True,
    default_selected: bool = False,
    bulk_ok: bool = False,
    sync_root: bool = False,
    reclaim: int = 1000,
    block_reason: str | None = None,
) -> FindingRow:
    return FindingRow(
        id=fid,
        target_kind="dir",
        target_id=fid,
        path=path,
        source=source,
        rule_ids=rule_ids,
        risk=risk,
        action=action,
        selectable=selectable,
        default_selected=default_selected,
        sync_root=sync_root,
        bulk_ok=bulk_ok,
        reclaim_alloc=reclaim,
        shared_alloc=0,
        block_reason=block_reason,
    )


def _pool_item(
    fid: int,
    path: str,
    *,
    number: int,
    group: int,
    index: int,
    risk: str,
    bulk_ok: bool,
    default: bool,
    rule_ids: tuple[str, ...] = ("dev.pycache",),
    source: str = "rule",
    reclaim: int = 1000,
) -> PoolItem:
    it = item(
        path,
        fid=fid,
        rule_ids=rule_ids,
        source=source,
        risk=risk,
        bulk_ok=bulk_ok,
        default_selected=default,
        reclaim=reclaim,
        alloc=max(4096, reclaim),
        scan_uid=UID,
    )
    return PoolItem(Choice(fid, number, group, index, risk, bulk_ok), it)


def results_data(
    *,
    stale: bool = False,
    big: bool = False,
    recoverable_days: int | None = None,
) -> ResultsData:
    size = 6 * 1024**3 if big else 1000
    g1 = Group(1, "dev.pycache", "safe")
    g1.items = [
        _pool_item(
            1,
            f"{ROOT}\\a\\__pycache__",
            number=1,
            group=1,
            index=1,
            risk="safe",
            bulk_ok=True,
            default=True,
            reclaim=size,
        ),
        _pool_item(
            2,
            f"{ROOT}\\b\\__pycache__",
            number=2,
            group=1,
            index=2,
            risk="safe",
            bulk_ok=True,
            default=True,
            reclaim=size,
        ),
    ]
    g2 = Group(2, "dev.node_modules", "likely_safe")
    g2.items = [
        _pool_item(
            3,
            f"{ROOT}\\web\\node_modules",
            number=3,
            group=2,
            index=1,
            risk="likely_safe",
            bulk_ok=True,
            default=False,
            rule_ids=("dev.node_modules",),
        ),
        _pool_item(
            4,
            f"{ROOT}\\old\\node_modules",
            number=4,
            group=2,
            index=2,
            risk="review",
            bulk_ok=False,
            default=False,
            rule_ids=("dev.node_modules",),
        ),
    ]
    g3 = Group(3, "unmatched", "review")
    g3.items = [
        _pool_item(
            5,
            f"{ROOT}\\big",
            number=5,
            group=3,
            index=1,
            risk="review",
            bulk_ok=False,
            default=False,
            rule_ids=(),
            source="unmatched",
        ),
    ]
    plan = Plan(
        scan=scan_row(),
        groups=[g1, g2, g3],
        excluded=[
            Excluded(
                f"{UID[:6]}:6", f"{ROOT}\\edge-cache", Reason.APP_RUNNING, "msedge.exe x3", 500
            )
        ],
        initial=frozenset({1, 2}),
        explicit=frozenset(),
    )
    findings = [
        finding(1, f"{ROOT}\\a\\__pycache__", default_selected=True, bulk_ok=True),
        finding(2, f"{ROOT}\\b\\__pycache__", default_selected=True, bulk_ok=True),
        finding(
            3,
            f"{ROOT}\\web\\node_modules",
            risk="likely_safe",
            bulk_ok=True,
            rule_ids=("dev.node_modules",),
        ),
        finding(4, f"{ROOT}\\old\\node_modules", risk="review", rule_ids=("dev.node_modules",)),
        finding(5, f"{ROOT}\\big", risk="review", source="unmatched", rule_ids=()),
        finding(6, f"{ROOT}\\edge-cache", rule_ids=("browser.edge_cache",)),
        finding(
            7,
            f"{ROOT}\\keys",
            source="protected",
            rule_ids=(),
            risk="never",
            selectable=False,
            block_reason="protected:credentials",
        ),
        finding(
            8,
            ROOT,
            source="structural",
            rule_ids=(),
            risk="never",
            selectable=False,
            block_reason="structural",
        ),
        finding(
            9, f"{ROOT}\\linked", risk="review", selectable=False, block_reason="reparse_point"
        ),
        finding(
            10,
            f"{ROOT}\\docker",
            rule_ids=("container.docker_wsl",),
            risk="review",
            action="native_command",
            selectable=False,
        ),
        finding(
            11,
            "C:\\Windows\\Temp",
            source="protected",
            rule_ids=(),
            risk="never",
            selectable=False,
            block_reason="requires_admin",
        ),
    ]
    xplan = ExecutionPlan(
        scan=plan.scan,
        rows=[
            PlanRow(
                kind="command",
                reclaim=7000,
                count=1,
                title="Docker Desktop",
                command_id="docker_prune_compact",
                command="docker system prune",
                note="Removes unused images.",
            ),
            PlanRow(
                kind="recycle",
                reclaim=2000,
                count=2,
                title="Python bytecode cache",
                risk="safe",
                group=1,
                rule_id="dev.pycache",
                bulk=True,
            ),
        ],
        excluded=[
            PlanExclusion(
                f"{UID[:6]}:6", f"{ROOT}\\edge-cache", 500, "app_running", "msedge.exe x3"
            ),
            PlanExclusion(
                f"{UID[:6]}:11", "C:\\Windows\\Temp", 300, "requires_admin", command="cleanmgr"
            ),
        ],
        volumes=[],
        usage=[],
        recoverable_days=recoverable_days,
        scan_age_s=30 * 3600 if stale else 60,
        clean_plan=plan,
    )
    return ResultsData(
        scan=plan.scan,
        xplan=xplan,
        plan=plan,
        findings=findings,
        rules=load_rules(None).by_id,
    )


@dataclass
class FakeBackend:
    """A recording ``gui.backend.Backend`` over :func:`results_data`."""

    lang: str = "en"
    data: ResultsData = field(default_factory=results_data)
    status: CleanStatus = field(default_factory=lambda: CleanStatus(True, False))
    days: int | None = None
    problems: dict[str, str] = field(default_factory=dict)
    """``path -> gui.err code`` returned by ``check_location``."""
    scans: list[str] = field(default_factory=list)
    executed: list[list[str]] = field(default_factory=list)
    refuse: BaseException | None = None
    """Raised before any item (the whole run is refused, e.g. elevated)."""
    fail_execute: BaseException | None = None
    """Raised after the scripted results were reported (an interrupted move)."""
    outcomes: dict[str, Callable[[Item], ItemResult]] = field(default_factory=dict)
    """``handle -> result factory``; default: recycled."""
    fail_scan: BaseException | None = None
    last: ScanRow | None = None
    calls: list[str] = field(default_factory=list)

    def suggestions(self) -> list[Suggestion]:
        return [Suggestion("downloads", "C:\\Users\\me\\Downloads"), Suggestion("dev", "C:\\dev")]

    def check_location(self, path: str) -> str | None:
        return self.problems.get(path)

    def latest_scan(self) -> ScanRow | None:
        return self.last

    def clean_status(self) -> CleanStatus:
        return self.status

    def scan(
        self,
        root: str,
        *,
        progress: ProgressCallback,
        cancel: threading.Event,
        on_phase: PhaseCallback,
    ) -> ScanOutcome:
        self.scans.append(root)
        progress(ScanProgress(3, 7, 100, 4096, 0, 0.5, current=f"{root}\\sub"))
        on_phase("judging")
        if self.fail_scan is not None:
            raise self.fail_scan
        # The window only reads .scan, .stats and .preflight.warnings of the outcome.
        stats = ScanStats(3, 7, 100, 4096, 0, 0, 0, 0, 0, 0.5)
        return _FakeOutcome(scan=self.data.scan, stats=stats)  # type: ignore[return-value]

    def load_results(self, scan_uid: str | None = None) -> ResultsData:
        return self.data

    def capacity(self, items: Sequence[Item]) -> list[VolumePlan]:
        n = len(items)
        return [VolumePlan("C:\\", 1024**3, 0, n, sum(i.size for i in items))]

    def recoverable_days(self) -> int | None:
        return self.days

    def execute(
        self, items: Sequence[Item], on_result: Callable[[ItemResult], None]
    ) -> ExecutionReport:
        self.executed.append([i.handle for i in items])
        if self.refuse is not None:
            raise self.refuse
        results = []
        for it in items:
            make = self.outcomes.get(it.handle)
            r = (
                make(it)
                if make is not None
                else ItemResult(it, Outcome.RECYCLED, recycle_path="C:\\$Recycle.Bin\\S-1\\$R1")
            )
            on_result(r)
            results.append(r)
        if self.fail_execute is not None:
            raise self.fail_execute
        return ExecutionReport(CleanSummary(tuple(results)))

    def history(self, limit: int = 500) -> History:
        self.calls.append("history")
        entry = HistoryEntry(
            NOW_S,
            f"{UID[:6]}:1",
            f"{ROOT}\\a\\__pycache__",
            "recycled",
            None,
            4096,
            ("dev.pycache",),
            "C:\\$Recycle.Bin\\S-1\\$R1",
            True,
        )
        return History([entry], skipped=1)

    def storage_sense(self) -> StorageSense | None:
        return StorageSense(True, 30)

    def diagnostics(self) -> DoctorReport:
        self.calls.append("diagnostics")
        return DoctorReport(
            [
                Check("os", "system", Status.OK, "Operating system", "Windows 11"),
                Check("elevation", "system", Status.WARN, "Elevation", "elevated", "hint"),
            ]
        )


@dataclass
class _Preflight:
    warnings: tuple[object, ...] = ()


@dataclass
class _FakeOutcome:
    """Duck-typed ``ScanOutcome``: what the window reads after a scan."""

    scan: ScanRow
    stats: object
    preflight: _Preflight = field(default_factory=_Preflight)
