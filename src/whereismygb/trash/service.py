r"""``clean`` services: the preview plan and the per-item executor (DESIGN §7.1, §7.3).

**Plan** (:func:`build_plan`, read-only): picks the scan (the scan named by the first
``--select`` handle, else the most recent completed scan), applies the gates of step 1 to
it (it must be the *current* completed scan of its root and at most ``max_scan_age_s``
old) and builds

* the numbered *pool*: selectable ``trash`` findings that pass ``--risk`` / ``--rule`` /
  ``--category`` (explicit ``--select`` handles are always added), grouped by risk and
  primary rule (``g1``, ``g2``, ...);
* the *excluded* items with their reason: sync-root items without ``--allow-sync-root``,
  items whose ``requires_closed`` application is running (``app_running``, with the
  process count), paths of 260 characters or more, and every ``--select`` handle that
  cannot be used (bad syntax, another or an outdated scan, unknown or non-selectable
  finding);
* the initial selection: the ``--select`` handles if any, else every ``bulk_ok`` item
  when a filter was given, else the default-selected items; minus ``--exclude``. An
  ``--exclude`` handle that is malformed or not a finding of the plan's scan refuses the
  run (:class:`CleanUsageError`, exit 2) instead of being ignored.

**Execute** (:func:`execute`): refuses on non-Windows platforms (Tier 2, ADR-0004) and for
elevated tokens (DESIGN §7.4; a failed elevation probe counts as elevated), then for each
item in order: the scan gate of step 1 again (``scan_gate``: still the current scan, not
too old), sync-root and running-application checks (the process list is read again for
every item), :class:`~.guard.Guard` (steps 2-4; a changed item is reconfirmed through
``confirm_changed`` or skipped; ``target: contents`` children that are too recent or in
use are skipped), :class:`~.volume.VolumeGate` (step 5, cumulative per volume), the
``before`` audit record, the identity checks once more (:meth:`Guard.revalidate`), one
IFileOperation on the path validated there (step 7), the outcome classification and the
``after`` record (step 8). A permanent-delete alarm, a shell timeout or an audit write
failure refuses every remaining item of the batch.

Outcome classification (M0-S1 A3, §7.1): *recycled* only when PerformOperations
succeeded, no alarm was raised, the target is gone and the ``psiNewlyCreated`` path
exists inside ``X:\$Recycle.Bin`` of the target's drive; the target still present is
*refused* (or *error* for an unexpected executor failure); the target gone without such
a ``$R`` is a *permanent* delete alarm.
"""

from __future__ import annotations

import dataclasses
import sqlite3
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from whereismygb.core.errors import ExitCode, WhereIsMyGBError
from whereismygb.core.models import FindingAction, Risk, ScanRow, ScanStatus
from whereismygb.platform import processes as _processes
from whereismygb.platform import win_env
from whereismygb.rules import keys
from whereismygb.rules.context import JudgeContext
from whereismygb.rules.model import Rule
from whereismygb.store import queries
from whereismygb.store.queries import TargetRow
from whereismygb.store.schema import open_scan_db
from whereismygb.trash.audit import AuditLog
from whereismygb.trash.guard import FsProbe, Guard, Verdict
from whereismygb.trash.model import (
    MAX_PATH_CHARS,
    Budget,
    Item,
    ItemResult,
    Outcome,
    Reason,
    utf16_len,
)
from whereismygb.trash.selection import Choice
from whereismygb.trash.shellop import RecycleTimeoutError, ShellRecycler, ShellResult
from whereismygb.trash.volume import BinState, VolumeGate, VolumeProbe

__all__ = [
    "DEFAULT_MAX_SCAN_AGE_S",
    "BatchState",
    "CleanRefusedError",
    "CleanRequest",
    "CleanRuntime",
    "CleanUsageError",
    "Excluded",
    "Group",
    "Plan",
    "PoolItem",
    "Recycler",
    "VolumePlan",
    "build_plan",
    "capacity_plan",
    "classify",
    "execute",
    "parse_handle",
    "scan_gate_for",
]

#: Handles of scans older than this are refused (DESIGN §7.1 step 1: 24 hours).
DEFAULT_MAX_SCAN_AGE_S = 24 * 3600
_RISK_ORDER = {r.value: i for i, r in enumerate(Risk)}


class CleanRefusedError(WhereIsMyGBError):
    """``clean`` refuses to run at all (exit 3): Tier 2 platform, elevated token, scan too
    old or not current."""

    exit_code = ExitCode.REFUSED


class CleanUsageError(WhereIsMyGBError):
    """The command line names something unusable (exit 2), e.g. a bad ``--exclude``."""

    exit_code = ExitCode.USAGE


class Recycler(Protocol):
    """What :func:`execute` needs from the executor (``ShellRecycler`` or a fake)."""

    def recycle(self, path: str) -> ShellResult: ...


def _default_elevated() -> bool:
    try:
        return win_env.is_elevated()
    except OSError:
        return True  # cannot tell: fail closed (DESIGN §7.4)


@dataclass(frozen=True, slots=True)
class CleanRuntime:
    """System access of :func:`execute` (tests replace every field)."""

    fs: FsProbe = field(default_factory=FsProbe)
    volume: VolumeProbe = field(default_factory=VolumeProbe)
    recycler: Callable[[], AbstractContextManager[Recycler]] = ShellRecycler
    processes: Callable[[], Counter[str]] = _processes.running_executables
    elevated: Callable[[], bool] = _default_elevated
    platform: str = sys.platform
    budget: Budget = field(default_factory=Budget)


@dataclass(frozen=True, slots=True)
class CleanRequest:
    """Selection flags of ``whereismygb clean``."""

    risks: tuple[str, ...] | None = None
    rule: str | None = None
    category: str | None = None
    select: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    allow_sync_root: bool = False
    max_scan_age_s: int = DEFAULT_MAX_SCAN_AGE_S

    @property
    def filtered(self) -> bool:
        return self.risks is not None or self.rule is not None or self.category is not None


@dataclass(frozen=True, slots=True)
class PoolItem:
    choice: Choice
    item: Item


@dataclass(slots=True)
class Group:
    number: int
    key: str
    """Primary rule id, or ``unmatched``."""
    risk: str
    items: list[PoolItem] = field(default_factory=list)

    @property
    def reclaim(self) -> int:
        return sum(p.item.target.finding.reclaim_alloc for p in self.items)

    @property
    def shared(self) -> int:
        return sum(p.item.target.finding.shared_alloc for p in self.items)


@dataclass(frozen=True, slots=True)
class Excluded:
    handle: str
    path: str | None
    reason: Reason
    detail: str = ""
    size: int = 0


@dataclass(slots=True)
class Plan:
    scan: ScanRow
    groups: list[Group]
    excluded: list[Excluded]
    initial: frozenset[int]
    explicit: frozenset[int]

    @property
    def pool(self) -> list[PoolItem]:
        return [p for g in self.groups for p in g.items]

    @property
    def choices(self) -> list[Choice]:
        return [p.choice for p in self.pool]

    def items_for(self, finding_ids: Iterable[int]) -> list[Item]:
        """The pool items of ``finding_ids`` in pool order."""
        wanted = set(finding_ids)
        return [p.item for p in self.pool if p.choice.finding_id in wanted]


def parse_handle(text: str) -> tuple[str, int] | None:
    """``"7f3a9c:42"`` -> ``("7f3a9c", 42)``; None when malformed (prefix: >= 6 hex)."""
    prefix, sep, num = text.strip().casefold().partition(":")
    if not sep or len(prefix) < 6 or any(c not in "0123456789abcdef" for c in prefix):
        return None
    if not num.isdigit() or len(num) > 18:
        return None
    return prefix, int(num)


def _gate_scan(conn: sqlite3.Connection, row: ScanRow, max_age: int, now: float) -> None:
    current = queries.current_scan(conn, row.root_key)
    if row.status is not ScanStatus.COMPLETED or current is None or current.id != row.id:
        raise CleanRefusedError(
            f"scan {row.scan_uid[:6]} is not the current scan of {row.root}; "
            "use the handles of the latest 'whereismygb report'",
            code=Reason.SCAN_NOT_CURRENT.value,
        )
    finished = row.finished_at or row.started_at
    if now - finished > max_age:
        raise CleanRefusedError(
            f"scan {row.scan_uid[:6]} is older than {max_age // 3600} h; "
            "run 'whereismygb scan' again",
            code=Reason.SCAN_TOO_OLD.value,
        )


def _primary(t: TargetRow) -> str:
    return t.finding.rule_ids[0] if t.finding.rule_ids else t.finding.source


def _running_reason(
    t: TargetRow, rules: Mapping[str, Rule], running: Counter[str] | None
) -> str | None:
    """``"msedge.exe x3"`` when a ``requires_closed`` app of the target's rules runs."""
    needed: list[str] = []
    for rid in t.finding.rule_ids:
        rule = rules.get(rid)
        if rule is not None:
            needed.extend(rule.requires_closed)
    if not needed:
        return None
    if running is None:
        return "process list unavailable"
    hits = [f"{exe} x{running[exe.casefold()]}" for exe in needed if running[exe.casefold()]]
    return ", ".join(hits) or None


def _process_list(probe: Callable[[], Counter[str]]) -> Counter[str] | None:
    try:
        return probe()
    except OSError:
        return None


def _exclusion(
    t: TargetRow,
    rules: Mapping[str, Rule],
    running: Counter[str] | None,
    allow_sync_root: bool,
) -> tuple[Reason, str] | None:
    if t.finding.sync_root and not allow_sync_root:
        return Reason.SYNC_ROOT, "--allow-sync-root"
    apps = _running_reason(t, rules, running)
    if apps is not None:
        return Reason.APP_RUNNING, apps
    if utf16_len(t.finding.path) >= MAX_PATH_CHARS:
        return Reason.PATH_TOO_LONG, str(utf16_len(t.finding.path))
    return None


def _passes(t: TargetRow, req: CleanRequest, rules: Mapping[str, Rule]) -> bool:
    f = t.finding
    if req.risks is not None and f.risk not in req.risks:
        return False
    if req.rule is not None and _primary(t) != req.rule:
        return False
    if req.category is not None:
        rule = rules.get(_primary(t))
        if rule is None or rule.category.value != req.category:
            return False
    return True


def build_plan(
    conn: sqlite3.Connection,
    req: CleanRequest,
    *,
    rules: Mapping[str, Rule],
    processes: Callable[[], Counter[str]] = _processes.running_executables,
    now: float | None = None,
    scan: ScanRow | None = None,
) -> Plan:
    """The preview plan (see module docstring).

    ``scan`` is the scan to plan when no ``--select`` handle names one (default: the most
    recent completed scan); ``whereismygb report --plan`` passes the scan its report shows. The
    gates of step 1 apply to it either way.

    Raises:
        CleanRefusedError: no usable scan, or the scan is not current / too old.
    """
    now = time.time() if now is None else now
    excluded: list[Excluded] = []
    selects: list[tuple[str, str, int]] = []
    for h in req.select:
        parsed = parse_handle(h)
        if parsed is None:
            excluded.append(Excluded(h, None, Reason.BAD_HANDLE))
        else:
            selects.append((h, *parsed))
    row: ScanRow | None = None
    wanted: list[tuple[str, int]] = []
    for h, prefix, fid in selects:
        srow = queries.scan_by_uid_prefix(conn, prefix)
        if srow is None:
            excluded.append(Excluded(h, None, Reason.SCAN_NOT_FOUND))
            continue
        if row is None:
            row = srow
        if srow.id != row.id:
            excluded.append(Excluded(h, None, Reason.SCAN_NOT_CURRENT, "one scan per run"))
            continue
        wanted.append((h, fid))
    if row is None:
        row = scan if scan is not None else queries.latest_scan(conn)
        if row is None:
            raise CleanRefusedError(
                "no completed scan found; run 'whereismygb scan' first", code="no_scan"
            )
    _gate_scan(conn, row, req.max_scan_age_s, now)

    targets = queries.finding_targets(conn, row.id)
    by_id = {t.finding.id: t for t in targets}
    excludes: list[tuple[str, int]] = []
    bad: list[str] = []
    for h in req.exclude:
        parsed = parse_handle(h)
        if parsed is None or not row.scan_uid.startswith(parsed[0]) or parsed[1] not in by_id:
            bad.append(h)
        else:
            excludes.append((h, parsed[1]))
    if bad:
        raise CleanUsageError(
            f"--exclude: not a handle of scan {row.scan_uid[:6]}: {', '.join(bad)}",
            code="bad_exclude",
        )
    explicit: set[int] = set()
    for h, fid in wanted:
        t = by_id.get(fid)
        if t is None:
            excluded.append(Excluded(h, None, Reason.FINDING_NOT_FOUND))
        elif not t.finding.selectable or t.finding.action != FindingAction.TRASH:
            excluded.append(Excluded(h, t.finding.path, Reason.NOT_SELECTABLE))
        else:
            explicit.add(fid)

    running = _process_list(processes)
    groups: dict[tuple[str, str], Group] = {}
    for t in targets:
        f = t.finding
        if not f.selectable or f.action != FindingAction.TRASH:
            continue
        if f.id not in explicit and not _passes(t, req, rules):
            continue
        reason = _exclusion(t, rules, running, req.allow_sync_root)
        if reason is not None:
            excluded.append(
                Excluded(
                    f"{row.scan_uid[:6]}:{f.id}", f.path, reason[0], reason[1], f.reclaim_alloc
                )
            )
            explicit.discard(f.id)
            continue
        gkey = (f.risk, _primary(t))
        g = groups.get(gkey)
        if g is None:
            g = groups[gkey] = Group(0, gkey[1], f.risk)
        g.items.append(
            PoolItem(
                Choice(f.id, 0, 0, 0, f.risk, f.bulk_ok), Item(t, row.scan_uid, row.started_at)
            )
        )
    ordered = sorted(groups.values(), key=lambda g: (_RISK_ORDER.get(g.risk, 9), -g.reclaim, g.key))
    number = 0
    for gi, g in enumerate(ordered, 1):
        g.number = gi
        g.items.sort(key=lambda p: (-p.item.target.finding.reclaim_alloc, p.item.path))
        for ii, p in enumerate(g.items, 1):
            number += 1
            g.items[ii - 1] = PoolItem(
                Choice(p.choice.finding_id, number, gi, ii, p.choice.risk, p.choice.bulk_ok),
                p.item,
            )
    pool_ids = {p.choice.finding_id for g in ordered for p in g.items}
    if req.select:
        initial = set(explicit)
    elif req.filtered:
        initial = {p.choice.finding_id for g in ordered for p in g.items if p.choice.bulk_ok}
    else:
        initial = {
            p.choice.finding_id
            for g in ordered
            for p in g.items
            if p.item.target.finding.default_selected and p.choice.bulk_ok
        }
    for _h, fid in excludes:
        initial.discard(fid)
    return Plan(
        scan=row,
        groups=ordered,
        excluded=excluded,
        initial=frozenset(initial & pool_ids),
        explicit=frozenset(explicit & pool_ids),
    )


@dataclass(frozen=True, slots=True)
class VolumePlan:
    """The Recycle Bin capacity line of the preview for one volume (or a refused one)."""

    root: str | None
    capacity: int = 0
    used: int = 0
    fit_items: int = 0
    fit_bytes: int = 0
    over_items: int = 0
    over_bytes: int = 0
    reason: Reason | None = None
    detail: str = ""


def capacity_plan(items: Sequence[Item], probe: VolumeProbe | None = None) -> list[VolumePlan]:
    """Simulate step 5's cumulative capacity check for ``items`` (no file is touched)."""
    gate = VolumeGate(probe if probe is not None else VolumeProbe())
    plans: dict[str, VolumePlan] = {}
    for item in items:
        st = gate.state(item.path)
        if not isinstance(st, BinState):
            key = f"!{st[0].value}"
            vp = plans.get(key) or VolumePlan(None, reason=st[0], detail=st[1])
            plans[key] = dataclasses.replace(
                vp, over_items=vp.over_items + 1, over_bytes=vp.over_bytes + item.size
            )
            continue
        vp = plans.get(st.root) or VolumePlan(st.root, st.capacity, st.used)
        if item.size <= st.remaining:
            st.admitted += item.size
            vp = dataclasses.replace(
                vp, fit_items=vp.fit_items + 1, fit_bytes=vp.fit_bytes + item.size
            )
        else:
            vp = dataclasses.replace(
                vp,
                over_items=vp.over_items + 1,
                over_bytes=vp.over_bytes + item.size,
                reason=Reason.BIN_CAPACITY,
            )
        plans[st.root] = vp
    return list(plans.values())


def _in_recycle_bin(recycled: str, original: str) -> bool:
    segs = keys.split_key(keys.fold(recycled))
    drive = keys.split_key(keys.fold(original))[0]
    return len(segs) >= 3 and segs[0] == drive and segs[1] == "$recycle.bin"


def classify(item: Item, shell: ShellResult, fs: FsProbe) -> ItemResult:
    """Outcome of one executed item from the shell report and the file system.

    A target that is present again after a successful recycle (same path, but a file ID
    other than the one the scan recorded, e.g. a ``__pycache__`` regenerated at once) is
    *recycled*: the shell reported success and the ``$R`` exists.
    """
    r = shell.newly_created
    in_bin = (
        shell.performed
        and not shell.alarm
        and r is not None
        and _in_recycle_bin(r, item.path)
        and fs.lexists(r)
    )
    if fs.entry(item.path) is not None:
        if in_bin and fs.file_id(item.path) != item.target.file_id:
            return ItemResult(
                item,
                Outcome.RECYCLED,
                detail="the target was recreated after the move",
                recycle_path=r,
            )
        if shell.error is not None:
            return ItemResult(
                item, Outcome.ERROR, Reason.EXECUTOR_ERROR, shell.error, hresult=shell.hresult
            )
        if shell.alarm:
            return ItemResult(
                item,
                Outcome.REFUSED,
                Reason.PERMANENT_DELETE,
                "the shell reported a permanent delete; stopped, target preserved",
                hresult=shell.hresult,
            )
        detail = f"{shell.stage} hr=0x{(shell.hresult or 0) & 0xFFFFFFFF:08x}"
        return ItemResult(
            item, Outcome.REFUSED, Reason.SHELL_REFUSED, detail, hresult=shell.hresult
        )
    if in_bin:
        return ItemResult(item, Outcome.RECYCLED, recycle_path=r)
    return ItemResult(
        item,
        Outcome.PERMANENT,
        Reason.PERMANENT_DELETE,
        "the target is gone but no Recycle Bin item was found",
        recycle_path=r,
        hresult=shell.hresult,
    )


def _observed(item: Item, fs: FsProbe, outcome: Outcome, reason: Reason, why: str) -> ItemResult:
    """An unfinished operation, classified only from what the file system shows now."""
    try:
        present: bool | None = fs.entry(item.path) is not None
    except Exception:  # the probe itself failed: unknown
        present = None
    if present is None:
        state = "target state unknown: check the Recycle Bin"
    elif present:
        state = "target still present"
    else:
        state = "target gone: check the Recycle Bin"
    return ItemResult(item, outcome, reason, f"{why}; {state}", target_present=present)


def _refused(item: Item, reason: Reason, detail: str = "") -> ItemResult:
    return ItemResult(item, Outcome.REFUSED, reason, detail)


ScanGate = Callable[[Item], tuple[Reason, str] | None]
"""Step 1 again, per item at execution time: ``(reason, detail)`` when the item's scan
is no longer the current one or has become too old (see :func:`scan_gate_for`)."""


def scan_gate_for(
    db_path: Path, max_age_s: int = DEFAULT_MAX_SCAN_AGE_S, clock: Callable[[], float] = time.time
) -> ScanGate:
    """A :data:`ScanGate` that re-reads ``scan.db`` (read-only) for every item."""

    def check(item: Item) -> tuple[Reason, str] | None:
        try:
            conn = open_scan_db(db_path, readonly=True)
        except (WhereIsMyGBError, sqlite3.Error) as exc:
            return Reason.SCAN_NOT_FOUND, str(exc)
        try:
            row = queries.scan_by_uid(conn, item.scan_uid)
            if row is None:
                return Reason.SCAN_NOT_FOUND, item.scan_uid[:6]
            try:
                _gate_scan(conn, row, max_age_s, clock())
            except CleanRefusedError as exc:
                return Reason(exc.code), exc.message
        except sqlite3.Error as exc:
            return Reason.SCAN_NOT_FOUND, str(exc)
        finally:
            conn.close()
        return None

    return check


def _write_after(audit: AuditLog, result: ItemResult, seq: int) -> str | None:
    """Write the ``after`` record; return why the batch must stop if it failed."""
    try:
        audit.after(result, seq)
    except OSError as exc:
        return f"audit.jsonl cannot be written: {exc}"
    return None


@dataclass(slots=True)
class BatchState:
    """What :func:`execute` reports besides the results (see its ``state``)."""

    aborted: str | None = None
    """Why the rest of the batch was refused, or None."""


def execute(
    items: Sequence[Item],
    *,
    ctx: JudgeContext,
    rules: Mapping[str, Rule],
    audit: AuditLog,
    scan_gate: ScanGate,
    runtime: CleanRuntime | None = None,
    confirm_changed: Callable[[Item, Verdict], bool] = lambda _i, _v: False,
    allow_sync_root: bool = False,
    on_result: Callable[[ItemResult], None] | None = None,
    state: BatchState | None = None,
) -> list[ItemResult]:
    """Run the per-item protocol for ``items`` (see module docstring).

    ``state``, when given, receives why the batch was stopped (``state.aborted``: a
    permanent-delete alarm, a shell timeout or an audit write failure; None when the batch
    ran to its end), also when the last item stopped it.

    ``KeyboardInterrupt`` (or any other exception) while the shell call or the outcome
    classification runs is not swallowed: the item is classified from the file system
    (``interrupted``), its ``after`` record is written and reported through
    ``on_result``, then the exception propagates. A shell call that does not return in
    time (``timeout``) is recorded the same way and stops the batch.

    Raises:
        CleanRefusedError: non-Windows platform (``code="not_windows"``) or an elevated
            token (``code="elevated"``); nothing is examined or moved.
        WhereIsMyGBError: the executor cannot start (``code="executor_unavailable"``).
    """
    rt = runtime if runtime is not None else CleanRuntime()
    if rt.platform != "win32":
        raise CleanRefusedError(
            "clean is only available on Windows in this version (ADR-0004); "
            "use your file manager on this platform",
            code="not_windows",
        )
    if rt.elevated():
        raise CleanRefusedError(
            "whereismygb clean refuses to run elevated (DESIGN §7.4). Use a normal terminal, or "
            'runas /trustlevel:0x20000 "whereismygb clean ..."',
            code="elevated",
        )
    guard = Guard(ctx, rules, rt.fs, rt.budget)
    gate = VolumeGate(rt.volume)
    results: list[ItemResult] = []
    aborted: str | None = None

    def emit(r: ItemResult) -> None:
        results.append(r)
        if on_result is not None:
            on_result(r)

    try:
        recycler_cm = rt.recycler()
        recycler = recycler_cm.__enter__()
    except Exception as exc:
        raise WhereIsMyGBError(
            f"the recycle-bin executor cannot start: {exc}", code="executor_unavailable"
        ) from exc
    try:
        for seq, item in enumerate(items, 1):
            if aborted is not None:
                emit(_refused(item, Reason.BATCH_ABORTED, aborted))
                continue
            stale = scan_gate(item)
            if stale is not None:
                emit(_refused(item, *stale))
                continue
            running = _process_list(rt.processes)  # applications may start mid-batch
            excl = _exclusion(item.target, rules, running, allow_sync_root)
            if excl is not None:
                emit(_refused(item, *excl))
                continue
            verdict = guard.check(item)
            if verdict.changed:
                if not confirm_changed(item, verdict):
                    emit(ItemResult(item, Outcome.SKIPPED, Reason.CHANGED))
                    continue
                verdict = guard.check(item)  # the prompt may have taken a while
            if verdict.reason is not None:
                outcome = Outcome.SKIPPED if verdict.skip else Outcome.REFUSED
                emit(ItemResult(item, outcome, verdict.reason, verdict.detail))
                continue
            stats = verdict.stats
            fresh = 0 if stats is None else stats.logical
            refusal = gate.admit(item.path, max(item.size, fresh))
            if refusal is not None:
                emit(_refused(item, *refusal))
                continue
            try:
                audit.before(item, seq)
            except OSError as exc:
                aborted = f"audit.jsonl cannot be written: {exc}"
                emit(_refused(item, Reason.EXECUTOR_ERROR, aborted))
                continue
            # Identity once more, right before the shell call (the re-walk can be long);
            # the IShellItem is built from the path validated here.
            checked = guard.revalidate(item)
            if not isinstance(checked, str):
                result = _refused(item, *checked)
                aborted = _write_after(audit, result, seq) or aborted
                emit(result)
                continue
            try:
                result = classify(item, recycler.recycle(checked), rt.fs)
            except RecycleTimeoutError as exc:
                result = _observed(item, rt.fs, Outcome.TIMEOUT, Reason.TIMEOUT, str(exc))
                _write_after(audit, result, seq)
                aborted = f"the shell did not return for {item.handle}"
                emit(result)
                continue
            except BaseException as exc:
                result = _observed(
                    item, rt.fs, Outcome.INTERRUPTED, Reason.INTERRUPTED, type(exc).__name__
                )
                _write_after(audit, result, seq)
                emit(result)
                raise
            aborted = _write_after(audit, result, seq) or aborted
            if result.outcome is Outcome.PERMANENT or result.reason is Reason.PERMANENT_DELETE:
                aborted = f"permanent-delete alarm on {item.handle}"
            emit(result)
    finally:
        recycler_cm.__exit__(None, None, None)
        if state is not None:
            state.aborted = aborted
    return results
