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

The plan itself is built by ``session.plan`` (shared with the GUI); this module renders
it. The system probes are module attributes so tests can replace them.
"""

from __future__ import annotations

import sqlite3
import time
from collections import Counter
from collections.abc import Callable
from typing import Any

from rich import box
from rich.console import Console
from rich.table import Table
from rich.text import Text

from storage_advisor.cli import findings_view
from storage_advisor.cli._text import clean as _clean
from storage_advisor.core.models import ScanRow
from storage_advisor.core.sizes import format_size
from storage_advisor.locales import tr
from storage_advisor.platform import processes as _processes
from storage_advisor.platform import recycle
from storage_advisor.platform.recycle import StorageSense
from storage_advisor.rules.model import Rule
from storage_advisor.session import plan as _plan
from storage_advisor.session.plan import ExecutionPlan, PlanExclusion, PlanRow, reason_text
from storage_advisor.trash.service import VolumePlan
from storage_advisor.trash.volume import VolumeProbe

__all__ = [
    "ExecutionPlan",
    "PlanExclusion",
    "PlanRow",
    "build_execution_plan",
    "plan_json",
    "print_plan",
    "processes_provider",
    "reason_text",
    "storage_sense_provider",
    "volume_probe_factory",
]

#: Process list for ``requires_closed`` (tests replace it).
processes_provider: Callable[[], Counter[str]] = _processes.running_executables
#: Volume / Recycle Bin probes (tests replace it).
volume_probe_factory: Callable[[], VolumeProbe] = VolumeProbe
#: Storage Sense probe (registry reads only; tests replace it).
storage_sense_provider: Callable[[], StorageSense] = recycle.storage_sense

#: Handles listed on a "pick by handle" row.
_HANDLES_SHOWN = 3


def build_execution_plan(
    conn: sqlite3.Connection,
    *,
    scan: ScanRow,
    rules: dict[str, Rule],
    lang: str,
    now: float | None = None,
) -> ExecutionPlan:
    """The execution plan of ``scan`` with this module's probes (``session.plan``).

    Raises:
        trash.service.CleanRefusedError: ``scan`` is not the current scan of its root.
    """
    return _plan.build_execution_plan(
        conn,
        scan=scan,
        rules=rules,
        lang=lang,
        now=now,
        processes=processes_provider,
        volume_probe=volume_probe_factory,
        storage_sense=storage_sense_provider,
    )


# --- rendering --------------------------------------------------------------------------------


def _count(lang: str, n: int) -> str:
    return tr(lang, "item") if n == 1 else tr(lang, "items", n=n)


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
