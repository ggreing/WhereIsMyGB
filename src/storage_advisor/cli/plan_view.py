r"""Execution plan for ``stadv report --plan`` (DESIGN §10.3, §7.3).

One ranked table that merges what ``stadv clean`` can move to the Recycle Bin with the
commands stadv only shows as text:

* **Recycle rows** come from ``trash.service.build_plan`` (the same pool, groups,
  exclusions and group numbers ``stadv clean`` shows, so ``g2`` means the same thing in
  both). Only selectable ``trash`` findings appear. A group is one row; when it mixes
  items the selection grammar can take (``bulk_ok``) with items that need review, it is
  split into two rows with the same group number. Rows that need review are flagged
  "pick by handle" and list the first handles.
* **Command rows** group the native-command / explain-only findings by their allowlist
  id (``rules.native.NATIVE_COMMANDS``); the size is the sum of the related findings'
  reclaimable allocation. Nothing is ever executed.
* **Ranking**: rows that can be taken in bulk (recycle rows with ``bulk_ok`` items) and
  command rows first, by estimated reclaim (largest first); then the rows that need a
  handle per item, by reclaim.
* **Footer**: the current Recycle Bin usage of every volume involved, the capacity budget
  (``trash.service.capacity_plan`` over every recycle row in plan order: what can move
  now and what would exceed the limit), the Storage Sense retention warning, a stale-scan
  warning, and the items left out with their reason: application running, path too long,
  sync folder (needs ``--allow-sync-root``), administrator required (use Disk Cleanup).

〔v0.1 구현 결정〕 The plan always covers the whole selected scan (PATH and ``--scan``
only choose the scan) because its group numbers must match ``stadv clean``. A scan older
than ``clean``'s 24-hour limit still gets a plan, with a warning; a scan that is not the
current one of its root is refused as in ``clean``.

The system probes are module attributes so tests can replace them.
"""

from __future__ import annotations

import dataclasses
import sqlite3
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from rich import box
from rich.console import Console
from rich.table import Table
from rich.text import Text

from storage_advisor.cli import findings_view
from storage_advisor.cli._text import clean as _clean
from storage_advisor.core.models import FindingSource, ScanRow
from storage_advisor.core.sizes import format_size
from storage_advisor.locales import MESSAGES, tr
from storage_advisor.platform import processes as _processes
from storage_advisor.platform import recycle
from storage_advisor.platform.recycle import StorageSense
from storage_advisor.rules.model import HardlinkRole, Rule
from storage_advisor.rules.native import NATIVE_COMMANDS
from storage_advisor.store import queries
from storage_advisor.store.queries import FindingRow
from storage_advisor.trash.model import Item, Reason
from storage_advisor.trash.service import (
    DEFAULT_MAX_SCAN_AGE_S,
    CleanRequest,
    Group,
    PoolItem,
    VolumePlan,
    build_plan,
    capacity_plan,
    parse_handle,
)
from storage_advisor.trash.volume import BinState, VolumeGate, VolumeProbe

__all__ = [
    "ExecutionPlan",
    "PlanExclusion",
    "PlanRow",
    "build_execution_plan",
    "plan_json",
    "print_plan",
    "processes_provider",
    "storage_sense_provider",
    "volume_probe_factory",
]

#: Process list for ``requires_closed`` (tests replace it).
processes_provider: Callable[[], Counter[str]] = _processes.running_executables
#: Volume / Recycle Bin probes (tests replace it).
volume_probe_factory: Callable[[], VolumeProbe] = VolumeProbe
#: Storage Sense probe (registry reads only; tests replace it).
storage_sense_provider: Callable[[], StorageSense] = recycle.storage_sense

#: The plan is built for scans of any age; staleness is reported instead (see docstring).
_ANY_AGE_S = 100 * 365 * 86_400
#: Handles listed on a "pick by handle" row.
_HANDLES_SHOWN = 3
_ADMIN = "requires_admin"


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

    @property
    def stale(self) -> bool:
        return self.scan_age_s > DEFAULT_MAX_SCAN_AGE_S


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
    return f.block_reason == _ADMIN or (rule is not None and rule.requires_admin)


def _command_rows(
    findings: Sequence[FindingRow], rules: dict[str, Rule], scan_uid: str, lang: str
) -> tuple[list[PlanRow], list[PlanExclusion]]:
    by_id: dict[str, list[tuple[FindingRow, str]]] = {}
    admin: list[PlanExclusion] = []
    for f in findings:
        step = findings_view.native_step(f, rules, lang)
        if _is_admin(f, rules):
            if f.source in (FindingSource.RULE, FindingSource.PROTECTED):
                native = step[0] if step is not None else "disk_cleanup"
                admin.append(
                    PlanExclusion(
                        findings_view.handle(scan_uid, f.id),
                        f.path,
                        f.reclaim_alloc,
                        _ADMIN,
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
                handles=tuple(findings_view.handle(scan_uid, f.id) for f, _t in members),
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


def _recoverable_days() -> int | None:
    try:
        return storage_sense_provider().recoverable_days
    except OSError:
        return None


def build_execution_plan(
    conn: sqlite3.Connection,
    *,
    scan: ScanRow,
    rules: dict[str, Rule],
    lang: str,
    now: float | None = None,
) -> ExecutionPlan:
    """The execution plan of ``scan`` (see module docstring).

    Raises:
        trash.service.CleanRefusedError: ``scan`` is not the current scan of its root.
    """
    now = time.time() if now is None else now
    plan = build_plan(
        conn,
        CleanRequest(max_scan_age_s=_ANY_AGE_S),
        rules=rules,
        processes=processes_provider,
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
    probe = volume_probe_factory()
    items = [i for r in rows if r.kind == "recycle" for i in r.items]
    volumes = capacity_plan(items, probe)
    finished = row.finished_at or row.started_at
    return ExecutionPlan(
        scan=row,
        rows=rows,
        excluded=excluded,
        volumes=volumes,
        usage=_usage(volumes, row.root, probe),
        recoverable_days=_recoverable_days(),
        scan_age_s=max(0, int(now - finished)),
    )


# --- rendering --------------------------------------------------------------------------------


def _count(lang: str, n: int) -> str:
    return tr(lang, "item") if n == 1 else tr(lang, "items", n=n)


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


def _method(r: PlanRow, lang: str) -> str:
    if r.kind == "command":
        return tr(lang, "plan_method_command", command=r.command or "")
    return tr(
        lang,
        "plan_method_recycle",
        group=r.group,
        title=_clean(r.title),
        count=r.count,
    )


def _label(r: PlanRow, lang: str) -> str:
    if r.kind == "command":
        return tr(lang, "plan_text_only")
    return findings_view.RISK_LABELS.get(r.risk or "", r.risk or "")


def _notes(r: PlanRow, lang: str) -> list[str]:
    notes: list[str] = []
    if r.kind == "command":
        if r.title:
            notes.append(_clean(r.title))
        if r.note:
            notes.append(_clean(r.note))
        return notes
    if r.default_selected:
        notes.append(tr(lang, "plan_default", n=r.default_selected))
    if not r.bulk:
        shown = ", ".join(r.handles[:_HANDLES_SHOWN])
        more = len(r.handles) - _HANDLES_SHOWN
        if more > 0:
            shown += f" (+{more})"
        notes.append(tr(lang, "plan_pick_by_handle", handles=shown))
    if r.excluded_bytes:
        notes.append(tr(lang, "plan_row_excluded", size=format_size(r.excluded_bytes)))
    if r.hardlink:
        notes.append(tr(lang, "plan_hardlink"))
    return notes


def _capacity_line(vp: VolumePlan, lang: str) -> str:
    if vp.root is None:
        return tr(
            lang,
            "clean_capacity_refused",
            count=_count(lang, vp.over_items),
            size=format_size(vp.over_bytes),
            reason=reason_text(lang, vp.reason.value if vp.reason else "", vp.detail),
        )
    text = tr(
        lang,
        "plan_budget",
        root=vp.root,
        cap=format_size(vp.capacity),
        used=format_size(vp.used),
        fit=_count(lang, vp.fit_items),
        fit_size=format_size(vp.fit_bytes),
    )
    if vp.over_items:
        text += tr(
            lang,
            "plan_budget_over",
            over=_count(lang, vp.over_items),
            over_size=format_size(vp.over_bytes),
        )
    return text


def print_plan(console: Console, plan: ExecutionPlan, *, lang: str, top: int, plain: bool) -> None:
    """Render the plan (table, footer, exclusions)."""
    row = plan.scan
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(row.finished_at or row.started_at))
    console.print(
        Text(tr(lang, "plan_title", uid=row.scan_uid[:6], root=_clean(row.root), when=when)),
        style="" if plain else "bold",
    )
    if plan.stale:
        console.print(Text(tr(lang, "plan_stale", hours=plan.scan_age_s // 3600)))
    box_style = None if plain else box.SIMPLE_HEAD
    if plan.rows:
        table = Table(box=box_style, show_edge=False, pad_edge=False)
        table.add_column("#", justify="right", no_wrap=True)
        table.add_column(tr(lang, "plan_reclaim"), justify="right", no_wrap=True)
        table.add_column(tr(lang, "plan_method"), overflow="fold")
        table.add_column(tr(lang, "plan_label"), no_wrap=True)
        table.add_column(tr(lang, "notes"), overflow="fold")
        for r in plan.rows:
            table.add_row(
                str(r.rank),
                format_size(r.reclaim),
                Text(_method(r, lang)),
                _label(r, lang),
                Text("; ".join(_notes(r, lang))),
            )
        console.print(table)
    else:
        console.print(tr(lang, "plan_empty"))

    console.print()
    for root, used in plan.usage:
        key = "plan_bin_usage" if used else "plan_bin_empty"
        console.print(Text(tr(lang, key, root=root, size=format_size(used))))
    for vp in plan.volumes:
        console.print(Text(_capacity_line(vp, lang)))
    if plan.recoverable_days is not None:
        console.print(Text(tr(lang, "plan_storage_sense", days=plan.recoverable_days)))

    if plan.excluded:
        console.print()
        table = Table(title=tr(lang, "clean_excluded"), box=box_style, title_justify="left")
        table.add_column(tr(lang, "handle"), no_wrap=True)
        table.add_column(tr(lang, "size"), justify="right", no_wrap=True)
        table.add_column(tr(lang, "path"), overflow="fold")
        table.add_column(tr(lang, "clean_reason"), overflow="fold")
        for e in plan.excluded[:top]:
            table.add_row(
                Text(_clean(e.handle)),
                format_size(e.size) if e.size else "",
                Text(_clean(e.path or "")),
                Text(reason_text(lang, e.reason, e.detail, e.command)),
            )
        console.print(table)
        more = len(plan.excluded) - top
        if more > 0:
            console.print(tr(lang, "more", n=more))
    console.print()
    console.print(tr(lang, "plan_next"))
    if any(r.kind == "command" for r in plan.rows):
        console.print(tr(lang, "plan_commands_note"))


def plan_json(plan: ExecutionPlan, *, lang: str) -> dict[str, Any]:
    """The ``report --plan --json`` document."""
    row = plan.scan
    return {
        "scan": {
            "uid": row.scan_uid,
            "root": row.root,
            "finished_at": row.finished_at,
            "age_s": plan.scan_age_s,
            "stale": plan.stale,
        },
        "plan": {
            "lang": lang,
            "rows": [
                {
                    "rank": r.rank,
                    "kind": r.kind,
                    "reclaim_bytes": r.reclaim,
                    "count": r.count,
                    "title": r.title,
                    "risk": r.risk,
                    "label": _label(r, lang),
                    "group": None if r.group is None else f"g{r.group}",
                    "rule_id": r.rule_id,
                    "bulk": r.bulk,
                    "default_selected": r.default_selected,
                    "pick_by_handle": r.kind == "recycle" and not r.bulk,
                    "handles": list(r.handles),
                    "command_id": r.command_id,
                    "command": r.command,
                    "note": r.note or None,
                    "excluded_bytes": r.excluded_bytes,
                    "hardlink_shared": r.hardlink,
                }
                for r in plan.rows
            ],
            "excluded": [
                {
                    "handle": e.handle,
                    "path": e.path,
                    "size_bytes": e.size,
                    "reason": e.reason,
                    "reason_text": reason_text(lang, e.reason),
                    "detail": e.detail or None,
                    "command": e.command,
                }
                for e in plan.excluded
            ],
            "recycle_bin_usage": [{"root": r, "bytes": u} for r, u in plan.usage],
            "capacity": [
                {
                    "root": v.root,
                    "capacity_bytes": v.capacity,
                    "used_bytes": v.used,
                    "fit_items": v.fit_items,
                    "fit_bytes": v.fit_bytes,
                    "over_items": v.over_items,
                    "over_bytes": v.over_bytes,
                    "reason": None if v.reason is None else v.reason.value,
                    "detail": v.detail or None,
                }
                for v in plan.volumes
            ],
            "storage_sense_recoverable_days": plan.recoverable_days,
        },
    }
