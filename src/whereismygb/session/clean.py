"""One ``clean`` run, UI-neutral (DESIGN §7.3, §7.6, §10.5).

``whereismygb clean`` and the GUI both drive a run through :class:`CleanSession`, so every
gate of ``trash.service`` applies identically: the scan gate (current scan, age), the
identity re-checks, the running-application and sync-root exclusions, the Recycle Bin
capacity budget per volume, the refusal of elevated tokens and non-Windows platforms,
and the ``audit.jsonl`` records before and after every item. Nothing here prints,
prompts or decides a verdict; the caller supplies the selection (finding ids of the
plan's pool) and, for changed items, the reconfirmation callback.

Typical use::

    with clean_session(request, runtime) as session:   # data-folder lock held
        plan = session.open()                          # rules + trash.service.build_plan
        items = session.items_for(selected)            # pool order
        session.capacity(items)                        # preview of step 5
        summary = session.execute(items, confirm_changed=..., on_result=...)
        summary.exit_code                              # core.errors.ExitCode

A front end that shows a plan, lets the user confirm items and moves them later (the
GUI) plans again with :meth:`CleanSession.open_confirmed` instead of
:meth:`~CleanSession.open`. That plan is built against exactly the confirmed scan (full
``scan_uid``; a scan that is gone is an error, never a fall back to the latest scan),
and only items whose finding id *and* path key match a confirmed item can run. Every
other confirmed item is reported as excluded with its reason::

    with clean_session(CleanRequest(), runtime) as session:
        confirmed = session.open_confirmed([Confirmed.of(i) for i in items])
        summary = session.execute(confirmed.items, ...)
        confirmed.excluded                             # confirmed but not executable

A selection spanning several scans (the space view: one scan per drive) runs through
:meth:`CleanSession.run_confirmed`, which applies :meth:`~CleanSession.open_confirmed`
and :meth:`~CleanSession.execute` to each scan's items in turn, under the same lock, and
aggregates one :class:`MultiSummary`.

Exit status of a run (``CleanSummary.exit_code``): OK when every item was recycled,
PARTIAL when some were refused or skipped or when an explicitly requested handle or a
confirmed item could not be used (:attr:`CleanSession.floor`), ERROR for a
permanent-delete alarm, a timeout or an interrupted item.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from whereismygb.core.appdirs import AppDirs, ensure_dirs, resolve_dirs
from whereismygb.core.errors import ExitCode, WhereIsMyGBError
from whereismygb.core.lock import DataDirLock
from whereismygb.rules.context import JudgeContext, gather_context
from whereismygb.rules.loader import load_rules
from whereismygb.rules.model import Rule
from whereismygb.store import queries
from whereismygb.store.schema import SCAN_DB_NAME, open_scan_db
from whereismygb.trash.audit import AuditLog
from whereismygb.trash.guard import Verdict
from whereismygb.trash.model import (
    BIG_BATCH_BYTES,
    BIG_BATCH_ITEMS,
    Item,
    ItemResult,
    Outcome,
    Reason,
)
from whereismygb.trash.service import (
    BatchState,
    CleanRefusedError,
    CleanRequest,
    CleanRuntime,
    CleanUsageError,
    Excluded,
    Plan,
    VolumePlan,
    build_plan,
    capacity_plan,
    execute,
    scan_gate_for,
)

__all__ = [
    "CleanSession",
    "CleanSummary",
    "Confirmed",
    "ConfirmedPlan",
    "MultiSummary",
    "ScanRun",
    "clean_session",
    "exceeds",
    "exit_code_for",
    "is_alarm",
    "is_big_batch",
    "is_unfinished",
    "never_confirm",
    "total_size",
]

_FAILED = (Outcome.PERMANENT, Outcome.TIMEOUT, Outcome.INTERRUPTED)
_UNFINISHED = (Outcome.INTERRUPTED, Outcome.TIMEOUT)


def is_unfinished(r: ItemResult) -> bool:
    """The shell operation did not finish (interrupted or timed out) and the target is not
    known to be still in place: it may have left its folder, check the Recycle Bin. This
    is never reported as a permanent delete (the item may well be in the bin)."""
    return r.outcome in _UNFINISHED and r.target_present is not True


def is_alarm(r: ItemResult) -> bool:
    """A permanent delete was detected for ``r`` (and it is not an unfinished item, which
    :func:`is_unfinished` reports instead). Same order of checks as ``whereismygb clean``."""
    if is_unfinished(r):
        return False
    return r.alarm or r.reason is Reason.PERMANENT_DELETE


def never_confirm(_item: Item, _verdict: Verdict) -> bool:
    """``confirm_changed`` that skips every changed item (``--yes`` and the GUI)."""
    return False


def exit_code_for(results: Sequence[ItemResult]) -> ExitCode:
    """ERROR for an alarm, a timeout or an interruption; OK when every item was recycled
    (also for an empty run); PARTIAL otherwise."""
    if any(r.outcome in _FAILED for r in results):
        return ExitCode.ERROR
    if all(r.outcome is Outcome.RECYCLED for r in results):
        return ExitCode.OK
    return ExitCode.PARTIAL


def total_size(items: Iterable[Item]) -> int:
    """Bytes ``items`` add to the Recycle Bin."""
    return sum(i.size for i in items)


def is_big_batch(
    items: Sequence[Item], *, max_bytes: int = BIG_BATCH_BYTES, max_items: int = BIG_BATCH_ITEMS
) -> bool:
    """Above 10 GB or 1,000 items: the confirmation needs an explicit extra step."""
    return total_size(items) > max_bytes or len(items) > max_items


def exceeds(items: Sequence[Item], *, max_items: int | None, max_bytes: int | None) -> bool:
    """The selection is over a hard limit (``--max-items`` / ``--max-bytes``; None: none)."""
    return (max_items is not None and len(items) > max_items) or (
        max_bytes is not None and total_size(items) > max_bytes
    )


@dataclass(frozen=True, slots=True)
class CleanSummary:
    """The results of one executed batch."""

    results: tuple[ItemResult, ...]
    floor: ExitCode = ExitCode.OK
    """PARTIAL when an explicitly requested handle could not be used."""
    aborted: str | None = None
    """Why the executor stopped the batch (alarm, timeout, audit failure), or None."""

    def count(self, outcome: Outcome) -> int:
        return sum(1 for r in self.results if r.outcome is outcome)

    @property
    def recycled(self) -> int:
        return self.count(Outcome.RECYCLED)

    @property
    def errors(self) -> int:
        """Errors, permanent deletes and timeouts (the ``errors`` of the summary line)."""
        return (
            self.count(Outcome.ERROR) + self.count(Outcome.PERMANENT) + self.count(Outcome.TIMEOUT)
        )

    @property
    def moved_bytes(self) -> int:
        return sum(r.item.size for r in self.results if r.outcome is Outcome.RECYCLED)

    @property
    def alarm(self) -> bool:
        """A permanent delete was detected (see :func:`is_alarm`)."""
        return any(is_alarm(r) for r in self.results)

    @property
    def unfinished(self) -> bool:
        """An item may have left its folder without a known outcome (see
        :func:`is_unfinished`): check the Recycle Bin."""
        return any(is_unfinished(r) for r in self.results)

    @property
    def exit_code(self) -> ExitCode:
        code = exit_code_for(self.results)
        return self.floor if code is ExitCode.OK else code


@dataclass(frozen=True, slots=True)
class Confirmed:
    """An item the user confirmed: its full scan uid, finding id and path key."""

    scan_uid: str
    finding_id: int
    path_key: str
    path: str = ""
    """Shown in the exclusion when the item cannot run (may be empty)."""

    @classmethod
    def of(cls, item: Item) -> Confirmed:
        return cls(item.scan_uid, item.target.finding.id, item.target.path_key, item.path)

    @property
    def handle(self) -> str:
        return f"{self.scan_uid[:6]}:{self.finding_id}"


@dataclass(frozen=True, slots=True)
class ConfirmedPlan:
    """The plan of :meth:`CleanSession.open_confirmed`."""

    plan: Plan
    items: list[Item] = field(default_factory=list)
    """The confirmed items that may run, in pool order (nothing else is ever here)."""
    excluded: list[Excluded] = field(default_factory=list)
    """Confirmed items that cannot run, in confirmed order, with their reason."""


@dataclass(frozen=True, slots=True)
class ScanRun:
    """One scan's share of :meth:`CleanSession.run_confirmed`."""

    scan_uid: str
    summary: CleanSummary | None
    """None when nothing of this scan ran (refused, or an earlier scan stopped the run)."""
    excluded: tuple[Excluded, ...] = ()
    """Confirmed items of this scan that did not run, with their reason."""
    refused: str | None = None
    """The ``CleanRefusedError`` code when the whole scan was refused (``scan_not_found``,
    ``scan_too_old``, ``scan_not_current``)."""


@dataclass(frozen=True, slots=True)
class MultiSummary:
    """The aggregated report of a confirmed selection spanning several scans."""

    runs: tuple[ScanRun, ...]

    @property
    def results(self) -> tuple[ItemResult, ...]:
        return tuple(r for run in self.runs if run.summary for r in run.summary.results)

    @property
    def excluded(self) -> tuple[Excluded, ...]:
        return tuple(e for run in self.runs for e in run.excluded)

    @property
    def recycled(self) -> int:
        return sum(run.summary.recycled for run in self.runs if run.summary)

    @property
    def moved_bytes(self) -> int:
        return sum(run.summary.moved_bytes for run in self.runs if run.summary)

    @property
    def alarm(self) -> bool:
        return any(run.summary.alarm for run in self.runs if run.summary)

    @property
    def unfinished(self) -> bool:
        return any(run.summary.unfinished for run in self.runs if run.summary)

    @property
    def exit_code(self) -> ExitCode:
        """ERROR when any scan's run ended in ERROR; REFUSED when nothing ran and a scan
        was refused; PARTIAL when a confirmed item did not run or a run was PARTIAL; else
        OK (also for an empty selection)."""
        codes = [run.summary.exit_code for run in self.runs if run.summary is not None]
        if ExitCode.ERROR in codes:
            return ExitCode.ERROR
        if not codes and any(run.refused for run in self.runs):
            return ExitCode.REFUSED
        if ExitCode.PARTIAL in codes or self.excluded:
            return ExitCode.PARTIAL
        return ExitCode.OK


def _stop_reason(summary: CleanSummary) -> str | None:
    """Why a run must not go on to the next scan: the executor stopped the batch (a
    permanent-delete alarm, a shell timeout or an ``audit.jsonl`` write failure, also on
    the batch's last item) or an item failed that way. An ordinary per-item refusal or
    error (e.g. a file in use) does not stop the run, as it does not stop a batch."""
    if summary.aborted is not None:
        return summary.aborted
    for r in summary.results:
        if r.outcome in _FAILED:
            return f"{r.outcome.value} on {r.item.handle}"
    return None


def _collector(
    into: list[ItemResult], on_result: Callable[[ItemResult], None] | None
) -> Callable[[ItemResult], None]:
    """Record each result in ``into`` and pass it on to ``on_result``."""

    def collect(r: ItemResult) -> None:
        into.append(r)
        if on_result is not None:
            on_result(r)

    return collect


def _refusal_reason(code: str) -> Reason:
    try:
        return Reason(code)
    except ValueError:
        return Reason.SCAN_NOT_CURRENT


class CleanSession:
    """One ``clean`` run over the current scan (see module docstring).

    Create it through :func:`clean_session` so the data-folder lock is held for the whole
    run, as ``whereismygb clean`` does.
    """

    def __init__(
        self,
        request: CleanRequest,
        *,
        data_dir: Path,
        db_path: Path,
        runtime: CleanRuntime,
        gather: Callable[[], JudgeContext],
    ) -> None:
        self.request = request
        self.data_dir = data_dir
        self.db_path = db_path
        self.runtime = runtime
        self._gather = gather
        self.rules: dict[str, Rule] = {}
        self._plan: Plan | None = None
        self._confirmed_floor: ExitCode | None = None
        """Set by :meth:`open_confirmed`: the floor of a confirmed plan."""
        self.last_run: MultiSummary | None = None
        """The summary of the latest :meth:`run_confirmed`, kept up to date while it runs."""

    @property
    def plan(self) -> Plan:
        if self._plan is None:
            raise RuntimeError("CleanSession.open() has not been called")
        return self._plan

    def open(self) -> Plan:
        """Load the rules and build the preview plan (read-only ``scan.db``).

        Raises:
            trash.service.CleanRefusedError: no usable scan, or it is not current / too old.
            trash.service.CleanUsageError: an unusable ``--exclude`` handle.
        """
        self.rules = load_rules(self.data_dir).by_id
        self._confirmed_floor = None
        conn = open_scan_db(self.db_path, readonly=True)
        try:
            self._plan = build_plan(
                conn, self.request, rules=self.rules, processes=self.runtime.processes
            )
        finally:
            conn.close()
        return self._plan

    def open_confirmed(self, confirmed: Sequence[Confirmed]) -> ConfirmedPlan:
        """Load the rules and plan exactly the ``confirmed`` items of their scan.

        The plan is built against the scan with the confirmed full ``scan_uid``: the
        handles carry the whole uid, so a 6-character prefix shared with another scan
        cannot pick the wrong scan, and a scan that is gone never falls back to the
        latest one. The session request's ``allow_sync_root`` and ``max_scan_age_s``
        apply; its filters, ``select`` and ``exclude`` do not. A confirmed item runs only
        when the plan has its finding id with the same path key. The others are excluded
        with the plan's reason (application running, not selectable, no such finding...;
        the confirmed path is shown when the plan has none) or ``not_confirmed`` when that
        finding is now another item, or when it was confirmed twice with different path
        keys (exact duplicates count once). :attr:`floor` then depends on the confirmed
        items only: PARTIAL when any of them is excluded.

        Raises:
            trash.service.CleanUsageError: ``not_one_scan``, the items do not come from
                exactly one scan (or there are none).
            trash.service.CleanRefusedError: ``scan_not_found``, the confirmed scan no
                longer exists; or the scan is not current / too old.
        """
        uids = {c.scan_uid for c in confirmed}
        if len(uids) != 1:
            raise CleanUsageError(
                "the confirmed items must come from exactly one scan", code="not_one_scan"
            )
        (uid,) = uids
        wanted: dict[int, Confirmed] = {}
        conflicting: set[int] = set()
        for c in confirmed:
            first = wanted.setdefault(c.finding_id, c)
            if first.path_key != c.path_key:
                conflicting.add(c.finding_id)
        request = CleanRequest(
            select=tuple(f"{uid}:{fid}" for fid in wanted),
            allow_sync_root=self.request.allow_sync_root,
            max_scan_age_s=self.request.max_scan_age_s,
        )
        self.rules = load_rules(self.data_dir).by_id
        conn = open_scan_db(self.db_path, readonly=True)
        try:
            row = queries.scan_by_uid(conn, uid)
            if row is None:
                raise CleanRefusedError(
                    f"scan {uid[:6]} no longer exists; scan again",
                    code=Reason.SCAN_NOT_FOUND.value,
                )
            # scan=row: even if no handle resolved, the plan could not be another scan's.
            plan = build_plan(
                conn, request, rules=self.rules, processes=self.runtime.processes, scan=row
            )
        finally:
            conn.close()
        self._plan = plan
        planned = {it.target.finding.id: it for it in plan.items_for(plan.explicit)}
        # build_plan reports a requested handle as given (full uid) and an item it left
        # out of the pool by its short handle; both name this scan's finding.
        reasons = {e.handle: e for e in reversed(plan.excluded)}
        runnable: set[int] = set()
        excluded: list[Excluded] = []
        for fid, c in wanted.items():
            path = c.path or None
            it = planned.get(fid)
            if fid in conflicting:
                excluded.append(Excluded(c.handle, path, Reason.NOT_CONFIRMED, "confirmed twice"))
            elif it is None:
                e = (
                    reasons.get(f"{uid}:{fid}")
                    or reasons.get(c.handle)
                    or Excluded(c.handle, path, Reason.FINDING_NOT_FOUND)
                )
                excluded.append(dataclasses.replace(e, handle=c.handle, path=e.path or path))
            elif it.scan_uid == c.scan_uid and it.target.path_key == c.path_key:
                runnable.add(fid)
            else:
                excluded.append(Excluded(c.handle, path, Reason.NOT_CONFIRMED, size=it.size))
        self._confirmed_floor = ExitCode.PARTIAL if excluded else ExitCode.OK
        return ConfirmedPlan(plan, plan.items_for(runnable), excluded)

    def run_confirmed(
        self,
        confirmed: Sequence[Confirmed],
        *,
        confirm_changed: Callable[[Item, Verdict], bool] = never_confirm,
        on_result: Callable[[ItemResult], None] | None = None,
        on_excluded: Callable[[Excluded], None] | None = None,
    ) -> MultiSummary:
        """Execute a confirmed selection that may span several scans (one per drive in
        the space view, ADR-0011), under this session's single data-folder lock.

        The items are grouped by ``scan_uid`` in first-seen order; each group goes through
        :meth:`open_confirmed` and :meth:`execute` exactly as a one-scan selection does, so
        every gate applies per item unchanged (scan gate, identity, protection, re-walk,
        running applications, sync roots, the Recycle Bin budget of the volume, which
        each group reads afresh, and the audit records). A scan refused as a whole (gone,
        too old, not current) is reported and the next scan still runs. When the executor
        stops a batch (permanent-delete alarm, shell timeout, ``audit.jsonl`` write
        failure, also on a batch's last item) or an item times out or is interrupted,
        nothing else runs: the remaining scans' items are reported as ``batch_aborted``.
        An ordinary per-item refusal or error does not stop the run.

        ``on_result`` receives every executed item, ``on_excluded`` every confirmed item
        that did not run (excluded by its plan, refused scan, stopped run).
        :attr:`last_run` always holds the summary so far, also when an exception
        (``KeyboardInterrupt``, the executor failing to start) ends the run: the scans
        that ran and the item in progress are in it, the rest as ``batch_aborted``.

        Raises:
            trash.service.CleanRefusedError: non-Windows platform or elevated token
                (raised by the first group that executes; nothing has run then).
            WhereIsMyGBError: the executor cannot start.
            KeyboardInterrupt: propagated after the item in progress was recorded.
        """
        groups: dict[str, list[Confirmed]] = {}
        for c in confirmed:
            groups.setdefault(c.scan_uid, []).append(c)
        runs: list[ScanRun] = []
        self.last_run = MultiSummary(())

        def excluded(found: Iterable[Excluded]) -> tuple[Excluded, ...]:
            out = tuple(found)
            if on_excluded is not None:
                for e in out:
                    on_excluded(e)
            return out

        def aborted(group: Sequence[Confirmed], why: str) -> tuple[Excluded, ...]:
            return excluded(
                Excluded(c.handle, c.path or None, Reason.BATCH_ABORTED, why) for c in group
            )

        def publish() -> None:
            self.last_run = MultiSummary(tuple(runs))

        stop: str | None = None
        ordered = list(groups.items())
        for index, (uid, group) in enumerate(ordered):
            if stop is not None:
                runs.append(ScanRun(uid, None, aborted(group, stop)))
                publish()
                continue
            try:
                cp = self.open_confirmed(group)
            except CleanRefusedError as exc:
                reason = _refusal_reason(exc.code)
                refused = excluded(
                    Excluded(c.handle, c.path or None, reason, exc.message) for c in group
                )
                runs.append(ScanRun(uid, None, refused, refused=exc.code))
                publish()
                continue
            plan_excluded = excluded(cp.excluded)
            done: list[ItemResult] = []
            collect = _collector(done, on_result)
            try:
                if cp.items:
                    summary = self.execute(
                        cp.items, confirm_changed=confirm_changed, on_result=collect
                    )
                else:
                    summary = CleanSummary((), floor=self.floor)
            except BaseException as exc:
                why = f"stopped: {type(exc).__name__}"
                code = exc.code if isinstance(exc, WhereIsMyGBError) else None
                partial = CleanSummary(tuple(done), floor=self.floor, aborted=why)
                runs.append(ScanRun(uid, partial, plan_excluded, refused=code))
                for later_uid, later in ordered[index + 1 :]:
                    runs.append(ScanRun(later_uid, None, aborted(later, why)))
                publish()
                raise
            runs.append(ScanRun(uid, summary, plan_excluded))
            publish()
            stop = _stop_reason(summary)
        return self.last_run

    @property
    def floor(self) -> ExitCode:
        """PARTIAL when an explicitly requested (``select``) handle cannot be used; after
        :meth:`open_confirmed`, when a confirmed item cannot be used (the request's
        ``select`` is not part of that plan)."""
        if self._confirmed_floor is not None:
            return self._confirmed_floor
        requested = set(self.request.select)
        unusable = any(e.handle in requested for e in self.plan.excluded)
        return ExitCode.PARTIAL if unusable else ExitCode.OK

    def items_for(self, selected: Iterable[int]) -> list[Item]:
        """The pool items of the finding ids ``selected``, in pool order (ids outside the
        pool are ignored: nothing outside the plan can ever be executed)."""
        return self.plan.items_for(selected)

    def capacity(self, items: Sequence[Item]) -> list[VolumePlan]:
        """The Recycle Bin capacity preview for ``items`` (no file is touched)."""
        return capacity_plan(items, self.runtime.volume)

    def context(self) -> JudgeContext:
        """The system values the executor re-checks rules with (known folders, TEMP...)."""
        return self._gather()

    def execute(
        self,
        items: Sequence[Item],
        *,
        confirm_changed: Callable[[Item, Verdict], bool] = never_confirm,
        on_result: Callable[[ItemResult], None] | None = None,
        ctx: JudgeContext | None = None,
    ) -> CleanSummary:
        """Run ``trash.service.execute`` for ``items`` with this run's gates.

        Raises:
            trash.service.CleanRefusedError: non-Windows platform or elevated token.
            WhereIsMyGBError: the executor cannot start.
            KeyboardInterrupt: propagated after the item in progress was recorded.
        """
        state = BatchState()
        results = execute(
            items,
            ctx=ctx if ctx is not None else self.context(),
            rules=self.rules,
            audit=AuditLog(self.data_dir),
            scan_gate=scan_gate_for(self.db_path, self.request.max_scan_age_s),
            runtime=self.runtime,
            confirm_changed=confirm_changed,
            allow_sync_root=self.request.allow_sync_root,
            on_result=on_result,
            state=state,
        )
        return CleanSummary(tuple(results), floor=self.floor, aborted=state.aborted)


@contextmanager
def clean_session(
    request: CleanRequest, runtime: CleanRuntime, *, dirs: AppDirs | None = None
) -> Iterator[CleanSession]:
    """A :class:`CleanSession` with the data folders created and their lock held.

    Raises:
        LockBusyError: another whereismygb process holds the data-folder lock.
        WhereIsMyGBError, OSError: the data folders cannot be resolved or created.
    """
    resolved = ensure_dirs(dirs if dirs is not None else resolve_dirs())
    with DataDirLock(resolved.data):
        yield CleanSession(
            request,
            data_dir=resolved.data,
            db_path=resolved.cache / SCAN_DB_NAME,
            runtime=runtime,
            gather=lambda: gather_context(dirs=resolved),
        )
