r"""The execution plan of a scan (DESIGN §10.3, §10.4): data only, no rendering.

One ranked list that merges what ``clean`` can move to the Recycle Bin with the commands
stadv only shows as text. ``stadv report --plan`` (``cli.plan_view``) renders it; the GUI
shows the same rows, so ``g2`` and the exclusions mean the same thing everywhere.

* **Recycle rows** come from ``trash.service.build_plan`` (the pool, groups, exclusions
  and group numbers of ``stadv clean``). Only selectable ``trash`` findings appear. A
  group is one row; when it mixes items the selection grammar can take (``bulk_ok``) with
  items that need review, it is split into two rows with the same group number.
* **Command rows** group the native-command / explain-only findings by their allowlist
  id (``rules.native.NATIVE_COMMANDS``); the size is the sum of the related findings'
  reclaimable allocation. Nothing is ever executed.
* **Ranking**: rows that can be taken in bulk and command rows first, by estimated
  reclaim (largest first); then the rows that need a handle per item, by reclaim.
* **Footer data**: Recycle Bin usage of every volume involved, the capacity budget
  (``trash.service.capacity_plan`` over every recycle row in plan order), the Storage
  Sense retention, the scan age and the items left out with their reason (application
  running, path too long, sync folder, administrator required).

The plan always covers the whole scan and is built for scans of any age (staleness is
reported instead); a scan that is not the current one of its root is refused, as in
``clean``. The system probes are parameters (``cli.plan_view`` passes its patchable
module attributes; the GUI passes the defaults).
"""

from __future__ import annotations

import dataclasses
import sqlite3
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from storage_advisor.core.models import FindingSource, ScanRow
from storage_advisor.core.text import clean as _clean
from storage_advisor.locales import MESSAGES, tr
from storage_advisor.platform import processes as _processes
from storage_advisor.platform import recycle
from storage_advisor.platform.recycle import StorageSense
from storage_advisor.rules.model import HardlinkRole, Rule
from storage_advisor.rules.native import NATIVE_COMMANDS
from storage_advisor.session.findings import handle, native_step
from storage_advisor.store import queries
from storage_advisor.store.queries import FindingRow
from storage_advisor.trash.model import Item, Reason
from storage_advisor.trash.service import (
    DEFAULT_MAX_SCAN_AGE_S,
    CleanRequest,
    Group,
    Plan,
    PoolItem,
    VolumePlan,
    build_plan,
    capacity_plan,
    parse_handle,
)
from storage_advisor.trash.volume import BinState, VolumeGate, VolumeProbe

__all__ = [
    "ADMIN_REASON",
    "ExecutionPlan",
    "PlanExclusion",
    "PlanRow",
    "build_execution_plan",
    "reason_text",
    "recoverable_days",
]

#: The plan is built for scans of any age; staleness is reported instead (see docstring).
ANY_AGE_S = 100 * 365 * 86_400
#: ``PlanExclusion.reason`` of items that need administrator rights (use Disk Cleanup).
ADMIN_REASON = "requires_admin"


@dataclass(frozen=True, slots=True)
class PlanRow:
    """One ranked step of the plan."""

    kind: str
    """``recycle`` or ``command``."""
    reclaim: int
    count: int
    title: str
    rank: int = 0
    risk: str | None = None
    group: int | None = None
    """``stadv clean`` group number (recycle rows)."""
    rule_id: str | None = None
    bulk: bool = False
    """Recycle rows: the selection grammar can take these items (``g<n>``)."""
    default_selected: int = 0
    """Recycle rows: items ``stadv clean`` selects by default."""
    handles: tuple[str, ...] = ()
    command_id: str | None = None
    command: str | None = None
    note: str = ""
    excluded_bytes: int = 0
    """Recycle rows: bytes of this rule left out (see the exclusions)."""
    hardlink: bool = False
    items: tuple[Item, ...] = field(default=(), repr=False, compare=False)

    @property
    def tier(self) -> int:
        return 0 if self.kind == "command" or self.bulk else 1


@dataclass(frozen=True, slots=True)
class PlanExclusion:
    handle: str
    path: str | None
    size: int
    reason: str
    """A ``trash.model.Reason`` value or ``requires_admin``."""
    detail: str = ""
    command: str | None = None


@dataclass(frozen=True, slots=True)
class ExecutionPlan:
    scan: ScanRow
    rows: list[PlanRow]
    excluded: list[PlanExclusion]
    volumes: list[VolumePlan]
    """Capacity budget per volume (or per refusal reason)."""
    usage: list[tuple[str, int]]
    """``(volume root, bytes in its Recycle Bin now)``."""
    recoverable_days: int | None
    scan_age_s: int
    clean_plan: Plan | None = field(default=None, repr=False, compare=False)
    """The ``trash.service`` plan the recycle rows come from (pool, groups, initial
    selection); None only for plans built by tests."""
    findings: tuple[FindingRow, ...] = field(default=(), repr=False, compare=False)
    """Every finding of the scan (loaded once for the plan; the GUI lists them too)."""

    @property
    def stale(self) -> bool:
        return self.scan_age_s > DEFAULT_MAX_SCAN_AGE_S


def recoverable_days(probe: Callable[[], StorageSense] = recycle.storage_sense) -> int | None:
    """Days recycled items stay recoverable when Storage Sense empties the Recycle Bin
    (None: it does not, or the setting cannot be read)."""
    try:
        return probe().recoverable_days
    except OSError:
        return None


def _primary(f: FindingRow) -> str:
    return f.rule_ids[0] if f.rule_ids else f.source


def _rule_title(key: str, rules: dict[str, Rule], lang: str) -> str:
    rule = rules.get(key)
    if rule is not None:
        return rule.name.get(lang)
    return tr(lang, "clean_no_rule")


def _recycle_rows(
    groups: Sequence[Group], rules: dict[str, Rule], initial: frozenset[int], lang: str
) -> list[PlanRow]:
    rows: list[PlanRow] = []
    for g in groups:
        rule = rules.get(g.key)
        hardlink = rule is not None and rule.hardlink_role is not HardlinkRole.NONE
        parts: list[tuple[bool, list[PoolItem]]] = [
            (True, [p for p in g.items if p.choice.bulk_ok]),
            (False, [p for p in g.items if not p.choice.bulk_ok]),
        ]
        for bulk, members in parts:
            if not members:
                continue
            rows.append(
                PlanRow(
                    kind="recycle",
                    reclaim=sum(p.item.target.finding.reclaim_alloc for p in members),
                    count=len(members),
                    title=_rule_title(g.key, rules, lang),
                    risk=g.risk,
                    group=g.number,
                    rule_id=g.key,
                    bulk=bulk,
                    default_selected=sum(1 for p in members if p.choice.finding_id in initial),
                    handles=() if bulk else tuple(p.item.handle for p in members),
                    hardlink=hardlink,
                    items=tuple(p.item for p in members),
                )
            )
    return rows


def _is_admin(f: FindingRow, rules: dict[str, Rule]) -> bool:
    rule = rules.get(f.rule_ids[0]) if f.rule_ids else None
    return f.block_reason == ADMIN_REASON or (rule is not None and rule.requires_admin)


def _command_rows(
    findings: Sequence[FindingRow], rules: dict[str, Rule], scan_uid: str, lang: str
) -> tuple[list[PlanRow], list[PlanExclusion]]:
    by_id: dict[str, list[tuple[FindingRow, str]]] = {}
    admin: list[PlanExclusion] = []
    for f in findings:
        step = native_step(f, rules, lang)
        if _is_admin(f, rules):
            if f.source in (FindingSource.RULE, FindingSource.PROTECTED):
                native = step[0] if step is not None else "disk_cleanup"
                admin.append(
                    PlanExclusion(
                        handle(scan_uid, f.id),
                        f.path,
                        f.reclaim_alloc,
                        ADMIN_REASON,
                        command=NATIVE_COMMANDS[native].command,
                    )
                )
            continue
        if step is not None:
            by_id.setdefault(step[0], []).append((f, step[1]))
    rows: list[PlanRow] = []
    for native_id, members in by_id.items():
        cmd = NATIVE_COMMANDS[native_id]
        titles = list(dict.fromkeys(t for _f, t in members if t))
        rows.append(
            PlanRow(
                kind="command",
                reclaim=sum(f.reclaim_alloc for f, _t in members),
                count=len(members),
                title=", ".join(titles),
                command_id=native_id,
                command=cmd.command,
                note=cmd.note.get(lang),
                handles=tuple(handle(scan_uid, f.id) for f, _t in members),
            )
        )
    return rows, admin


def _rank(rows: list[PlanRow]) -> list[PlanRow]:
    ordered = sorted(
        rows,
        key=lambda r: (r.tier, -r.reclaim, r.kind != "recycle", r.group or 0, r.command_id or ""),
    )
    return [dataclasses.replace(r, rank=i) for i, r in enumerate(ordered, 1)]


def _with_excluded(rows: list[PlanRow], excluded_by_rule: dict[str, int]) -> list[PlanRow]:
    """Attach the excluded bytes of each rule to its first recycle row."""
    out: list[PlanRow] = []
    seen: set[str] = set()
    for r in rows:
        key = r.rule_id
        if r.kind == "recycle" and key is not None and key not in seen and key in excluded_by_rule:
            seen.add(key)
            r = dataclasses.replace(r, excluded_bytes=excluded_by_rule[key])
        out.append(r)
    return out


def _usage(
    volumes: Sequence[VolumePlan], scan_root: str, probe: VolumeProbe
) -> list[tuple[str, int]]:
    usage = [(v.root, v.used) for v in volumes if v.root is not None]
    if not usage:
        st = VolumeGate(probe).state(scan_root)
        if isinstance(st, BinState):
            usage.append((st.root, st.used))
    return usage


def build_execution_plan(
    conn: sqlite3.Connection,
    *,
    scan: ScanRow,
    rules: dict[str, Rule],
    lang: str,
    now: float | None = None,
    processes: Callable[[], Counter[str]] = _processes.running_executables,
    volume_probe: Callable[[], VolumeProbe] = VolumeProbe,
    storage_sense: Callable[[], StorageSense] = recycle.storage_sense,
) -> ExecutionPlan:
    """The execution plan of ``scan`` (see module docstring).

    Raises:
        trash.service.CleanRefusedError: ``scan`` is not the current scan of its root.
    """
    now = time.time() if now is None else now
    plan = build_plan(
        conn,
        CleanRequest(max_scan_age_s=ANY_AGE_S),
        rules=rules,
        processes=processes,
        now=now,
        scan=scan,
    )
    row = plan.scan
    findings = queries.findings(conn, row.id)
    by_fid = {f.id: f for f in findings}
    recycle_rows = _recycle_rows(plan.groups, rules, plan.initial, lang)
    command_rows, admin = _command_rows(findings, rules, row.scan_uid, lang)

    excluded: list[PlanExclusion] = []
    excluded_by_rule: dict[str, int] = {}
    for e in plan.excluded:
        # The sync-root detail only repeats the flag the reason text already names.
        detail = "" if e.reason is Reason.SYNC_ROOT else e.detail
        excluded.append(PlanExclusion(e.handle, e.path, e.size, e.reason.value, detail))
        parsed = parse_handle(e.handle)
        f = by_fid.get(parsed[1]) if parsed is not None else None
        if f is not None:
            key = _primary(f)
            excluded_by_rule[key] = excluded_by_rule.get(key, 0) + e.size
    excluded.extend(admin)
    excluded.sort(key=lambda x: (-x.size, x.handle))

    rows = _with_excluded(_rank(recycle_rows + command_rows), excluded_by_rule)
    probe = volume_probe()
    items = [i for r in rows if r.kind == "recycle" for i in r.items]
    volumes = capacity_plan(items, probe)
    finished = row.finished_at or row.started_at
    return ExecutionPlan(
        scan=row,
        rows=rows,
        excluded=excluded,
        volumes=volumes,
        usage=_usage(volumes, row.root, probe),
        recoverable_days=recoverable_days(storage_sense),
        scan_age_s=max(0, int(now - finished)),
        clean_plan=plan,
        findings=tuple(findings),
    )


def reason_text(lang: str, reason: str, detail: str = "", command: str | None = None) -> str:
    """Localized exclusion reason (``reason.<code>`` / ``plan_reason.<code>``)."""
    key = f"reason.{reason}"
    if key not in MESSAGES["en"]:
        key = f"plan_reason.{reason}" if f"plan_reason.{reason}" in MESSAGES["en"] else ""
    text = tr(lang, key) if key else reason
    if command:
        text += f": {command}"
    if detail:
        text += f" ({_clean(detail)})"
    return text
