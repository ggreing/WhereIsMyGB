"""View models of the GUI pages, without Qt (DESIGN §10.5).

The widgets in :mod:`.window` only display what these classes compute and forward
clicks to them, so every rule about what may be checked lives here and is unit-tested
without a display:

* Verdicts come from the rules (``scan.db`` findings, ``trash.service.build_plan``);
  nothing here changes a risk, a ``bulk_ok`` flag or a reason.
* Only items of the ``stadv clean`` pool are checkable. Excluded items (application
  running, path too long, sync folder, ...), protected, structural and other
  non-selectable findings are listed with their reason but can never be checked.
* The initial selection is the plan's (default-selected ``bulk_ok`` items). Adding a
  whole group, like ``g<n>`` in the CLI, only adds its ``bulk_ok`` items; REVIEW items
  are only added one by one by an explicit click (the GUI equivalent of
  ``--select <handle>``). Removing works on every item.
* Native commands (``docker system prune`` ...) are text to copy; nothing runs them.

All text is localized through ``locales.tr`` (keys ``gui.*`` plus the CLI's ``reason.*``)
and every path or name from the file system goes through ``core.text.clean``.
"""

from __future__ import annotations

import enum
import time
from collections.abc import Sequence
from dataclasses import dataclass, field

from storage_advisor.core import paths
from storage_advisor.core.models import FindingAction, FindingSource, Risk, ScanProgress
from storage_advisor.core.sizes import format_size
from storage_advisor.core.text import clean
from storage_advisor.doctor.checks import SECTIONS, STATUS_LABELS, DoctorReport
from storage_advisor.locales import MESSAGES, tr
from storage_advisor.platform.recycle import StorageSense
from storage_advisor.session.clean import (
    is_alarm,
    is_big_batch,
    is_unfinished,
    total_size,
)
from storage_advisor.session.findings import RISK_LABELS, handle, native_step
from storage_advisor.session.history import storage_sense_text
from storage_advisor.session.plan import reason_text
from storage_advisor.store.queries import FindingRow
from storage_advisor.trash.history import History
from storage_advisor.trash.model import Item, ItemResult, Outcome
from storage_advisor.trash.service import VolumePlan

from .backend import CleanStatus, ExecutionReport, ResultsData, Suggestion

__all__ = [
    "BLOCKED_ROWS_SHOWN",
    "Banner",
    "CommandRow",
    "ConfirmContent",
    "ExecutionView",
    "HistoryRow",
    "ResultGroup",
    "ResultRow",
    "ResultsModel",
    "RowKind",
    "count_text",
    "diagnostics_rows",
    "history_rows",
    "outcome_label",
    "progress_lines",
    "suggestion_label",
    "warning_text",
]

#: Protected / non-selectable rows listed on the results page (the rest are counted).
BLOCKED_ROWS_SHOWN = 300


def count_text(lang: str, n: int) -> str:
    """``1 item`` / ``3 items`` (``1개`` / ``3개``)."""
    return tr(lang, "item") if n == 1 else tr(lang, "items", n=n)


def suggestion_label(s: Suggestion, lang: str) -> str:
    return tr(lang, f"gui.suggest.{s.key}")


def warning_text(code: str, message: str, lang: str) -> str:
    """A scan warning (pre-flight notice or data-folder note) in ``lang``: the
    ``gui.warn.<code>`` text when there is one, else the (cleaned) English message."""
    key = f"gui.warn.{code}"
    return tr(lang, key) if key in MESSAGES["en"] else clean(message)


def _elide_middle(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    keep = max(1, (limit - 3) // 2)
    return f"{text[:keep]}...{text[-keep:]}"


def progress_lines(p: ScanProgress, lang: str) -> tuple[str, str, str]:
    """(counts, speed, current folder) for the scanning page."""
    entries = p.dirs + p.files
    rate = entries / p.elapsed_s if p.elapsed_s > 0 else 0.0
    counts = tr(
        lang,
        "gui.scan.counts",
        dirs=f"{p.dirs:,}",
        files=f"{p.files:,}",
        size=format_size(p.alloc_bytes),
    )
    speed = tr(lang, "gui.scan.speed", rate=f"{rate:,.0f}", seconds=f"{p.elapsed_s:,.0f}")
    current = _elide_middle(clean(p.current), 90) if p.current else ""
    return counts, speed, current


# --- results ----------------------------------------------------------------------------------


class RowKind(enum.StrEnum):
    ITEM = "item"
    """In the ``clean`` pool: checkable."""
    EXCLUDED = "excluded"
    """Selectable by the rules but left out now (app running, sync folder, ...)."""
    BLOCKED = "blocked"
    """Protected, structural or otherwise not selectable."""


@dataclass(frozen=True, slots=True)
class ResultRow:
    key: str
    """The handle ``<scan>:<id>``."""
    finding_id: int | None
    kind: RowKind
    title: str
    path: str
    """Display path (cleaned; relative to the scan root when inside it)."""
    full_path: str
    """Cleaned full path (tooltips)."""
    raw_path: str | None
    """The path as recorded, for "Open in Explorer" (None: not offered)."""
    size: int
    risk: str
    badge: str
    reason: str
    bulk_ok: bool = False

    @property
    def checkable(self) -> bool:
        return self.kind is RowKind.ITEM


@dataclass(frozen=True, slots=True)
class ResultGroup:
    key: str
    """``g<n>`` for pool groups, ``excluded`` or ``blocked``."""
    title: str
    risk: str | None
    rows: tuple[ResultRow, ...]
    note: str = ""
    hidden: int = 0
    """Rows not listed (``blocked`` only)."""

    @property
    def checkable(self) -> bool:
        """A group checkbox exists when the group has items bulk selection can take."""
        return any(r.checkable and r.bulk_ok for r in self.rows)

    @property
    def size(self) -> int:
        return sum(r.size for r in self.rows)


@dataclass(frozen=True, slots=True)
class CommandRow:
    command: str
    title: str
    note: str
    size: int
    count: int


@dataclass(frozen=True, slots=True)
class Banner:
    level: str
    """``error`` (moving is disabled), ``warning`` or ``info``."""
    text: str


@dataclass(frozen=True, slots=True)
class ConfirmContent:
    title: str
    headline: str
    """How many items move."""
    sizes: tuple[str, str]
    """Two labelled sizes: what the Recycle Bin receives (max of logical and allocated, as
    ``stadv clean``; it drives the big-batch and capacity checks) and the space expected to
    be freed (the results page's "Selected" total: exclusive allocated reclaim)."""
    lines: tuple[str, ...]
    """Per-rule breakdown (Recycle Bin sizes)."""
    volumes: tuple[str, ...]
    """Recycle Bin capacity lines."""
    notes: tuple[str, ...]
    """Restore hint, REVIEW count, Storage Sense warning."""
    big_batch: bool
    """An extra explicit acknowledgement is required (10 GB / 1,000 items)."""
    acknowledge: str
    confirm_label: str
    cancel_label: str


def _relative(path: str, base: str) -> str:
    if len(path) > len(base) and paths.is_same_or_ancestor(
        paths.key_from_canonical(base), paths.key_from_canonical(path)
    ):
        return path[len(base) :].lstrip("\\/")
    return path


def _rule_title(rule_ids: Sequence[str], data: ResultsData, lang: str) -> str:
    rule = data.rules.get(rule_ids[0]) if rule_ids else None
    return rule.name.get(lang) if rule is not None else tr(lang, "clean_no_rule")


def block_text(f: FindingRow, lang: str) -> str:
    """Why a finding can never be checked."""
    if f.source == FindingSource.STRUCTURAL:
        return tr(lang, "reason.structural")
    reason = f.block_reason or ""
    if reason.startswith("protected:"):
        kind = reason.split(":", 1)[1]
        key = f"gui.protected.{kind}"
        detail = tr(lang, key) if key in MESSAGES["en"] else clean(kind.replace("_", " "))
        return f"{tr(lang, 'reason.protected')} ({detail})"
    key = f"gui.block.{reason}"
    if reason and key in MESSAGES["en"]:
        return tr(lang, key)
    if f.source == FindingSource.PROTECTED or f.risk == Risk.NEVER.value:
        return tr(lang, "reason.protected")
    if f.action == FindingAction.EXPLAIN_ONLY:
        return tr(lang, "gui.block.explain_only")
    return tr(lang, "reason.not_selectable")


class ResultsModel:
    """The results page: groups, the live selection and the confirmation text."""

    def __init__(self, data: ResultsData, lang: str, status: CleanStatus) -> None:
        self.data = data
        self.lang = lang
        self.status = status
        self.root = data.scan.root
        self.groups: list[ResultGroup] = []
        self._rows: dict[int, ResultRow] = {}
        self._items: dict[int, Item] = {}
        self._order: list[int] = []
        self._build_pool()
        self._build_excluded_and_blocked()
        self.commands = [
            CommandRow(
                command=r.command or "",
                title=clean(r.title),
                note=clean(r.note),
                size=r.reclaim,
                count=r.count,
            )
            for r in data.xplan.rows
            if r.kind == "command" and r.command
        ]
        self.initial = frozenset(data.plan.initial & self._rows.keys())
        self._selected: set[int] = set(self.initial)

    # -- construction --------------------------------------------------------------------

    def _row_for_item(self, item: Item, bulk_ok: bool) -> ResultRow:
        f = item.target.finding
        full = clean(f.path)
        reason = "" if bulk_ok else tr(self.lang, "gui.reason.review")
        if f.sync_root:
            reason = tr(self.lang, "reason.sync_root")
        return ResultRow(
            key=item.handle,
            finding_id=f.id,
            kind=RowKind.ITEM,
            title=_rule_title(f.rule_ids, self.data, self.lang),
            path=clean(_relative(f.path, self.root)),
            full_path=full,
            raw_path=None if f.sync_root else f.path,
            size=f.reclaim_alloc,
            risk=f.risk,
            badge=RISK_LABELS.get(f.risk, f.risk),
            reason=reason,
            bulk_ok=bulk_ok,
        )

    def _build_pool(self) -> None:
        for g in self.data.plan.groups:
            rows: list[ResultRow] = []
            for p in g.items:
                row = self._row_for_item(p.item, p.choice.bulk_ok)
                rows.append(row)
                self._rows[p.choice.finding_id] = row
                self._items[p.choice.finding_id] = p.item
                self._order.append(p.choice.finding_id)
            rule = self.data.rules.get(g.key)
            title = tr(
                self.lang,
                "gui.group.title",
                badge=RISK_LABELS.get(g.risk, g.risk),
                title=rule.name.get(self.lang) if rule else tr(self.lang, "clean_no_rule"),
                n=g.number,
            )
            note = clean(rule.regeneration_note.get(self.lang)) if rule is not None else ""
            self.groups.append(ResultGroup(f"g{g.number}", title, g.risk, tuple(rows), note))

    def _build_excluded_and_blocked(self) -> None:
        by_handle = {handle(self.data.scan.scan_uid, f.id): f for f in self.data.findings}
        excluded: list[ResultRow] = []
        listed = {r.key for r in self._rows.values()}
        for e in self.data.xplan.excluded:
            f = by_handle.get(e.handle)
            listed.add(e.handle)
            path = e.path or ""
            sync = f is not None and f.sync_root
            excluded.append(
                ResultRow(
                    key=e.handle,
                    finding_id=None,
                    kind=RowKind.EXCLUDED,
                    title=_rule_title(f.rule_ids, self.data, self.lang) if f else "",
                    path=clean(_relative(path, self.root)),
                    full_path=clean(path),
                    raw_path=path if path and not sync else None,
                    size=e.size,
                    risk=f.risk if f is not None else "",
                    badge=RISK_LABELS.get(f.risk, f.risk) if f is not None else "",
                    reason=reason_text(self.lang, e.reason, e.detail, e.command),
                )
            )
        if excluded:
            self.groups.append(
                ResultGroup(
                    "excluded",
                    tr(self.lang, "gui.group.excluded"),
                    None,
                    tuple(excluded),
                    tr(self.lang, "gui.group.excluded_note"),
                )
            )
        blocked: list[ResultRow] = []
        total = 0
        for f in self.data.findings:
            h = handle(self.data.scan.scan_uid, f.id)
            if h in listed or native_step(f, self.data.rules, self.lang) is not None:
                continue
            if f.selectable and f.action == FindingAction.TRASH:
                continue  # in the pool, or filtered out by nothing: never shown as blocked
            total += 1
            if len(blocked) >= BLOCKED_ROWS_SHOWN:
                continue
            blocked.append(
                ResultRow(
                    key=h,
                    finding_id=None,
                    kind=RowKind.BLOCKED,
                    title=self._source_title(f),
                    path=clean(_relative(f.path, self.root)),
                    full_path=clean(f.path),
                    raw_path=None,
                    size=f.reclaim_alloc,
                    risk=f.risk,
                    badge=RISK_LABELS.get(f.risk, f.risk),
                    reason=block_text(f, self.lang),
                )
            )
        if blocked:
            self.groups.append(
                ResultGroup(
                    "blocked",
                    tr(self.lang, "gui.group.blocked"),
                    None,
                    tuple(blocked),
                    tr(self.lang, "gui.group.blocked_note"),
                    hidden=total - len(blocked),
                )
            )

    def _source_title(self, f: FindingRow) -> str:
        if f.source == FindingSource.RULE:
            return _rule_title(f.rule_ids, self.data, self.lang)
        key = f"gui.source.{f.source}"
        return tr(self.lang, key) if key in MESSAGES["en"] else ""

    # -- state ---------------------------------------------------------------------------

    @property
    def can_clean(self) -> bool:
        """Moving is possible at all (platform, elevation, scan age)."""
        return self.status.can_clean and not self.data.xplan.stale

    @property
    def selected(self) -> frozenset[int]:
        return frozenset(self._selected)

    def is_checked(self, finding_id: int) -> bool:
        return finding_id in self._selected

    def set_checked(self, finding_id: int, on: bool) -> bool:
        """Check or uncheck one item; False (and no change) when it is not checkable."""
        if finding_id not in self._rows:
            return False
        if on:
            self._selected.add(finding_id)
        else:
            self._selected.discard(finding_id)
        return True

    def group(self, key: str) -> ResultGroup | None:
        return next((g for g in self.groups if g.key == key), None)

    def group_state(self, key: str) -> str:
        """``all``, ``some`` or ``none`` of the group's checkable items are checked."""
        g = self.group(key)
        ids = [r.finding_id for r in g.rows if r.checkable] if g is not None else []
        hits = sum(1 for i in ids if i in self._selected)
        if not ids or hits == 0:
            return "none"
        return "all" if hits == len(ids) else "some"

    def toggle_group(self, key: str) -> None:
        """Group checkbox click: add the group's ``bulk_ok`` items, or, when they are all
        checked already, remove every item of the group (REVIEW items included)."""
        g = self.group(key)
        if g is None or not g.checkable:
            return
        bulk = {r.finding_id for r in g.rows if r.checkable and r.bulk_ok}
        every = {r.finding_id for r in g.rows if r.checkable}
        bulk_ids = {i for i in bulk if i is not None}
        if bulk_ids <= self._selected:
            self._selected -= {i for i in every if i is not None}
        else:
            self._selected |= bulk_ids

    def reset(self) -> None:
        """Back to the plan's default selection."""
        self._selected = set(self.initial)

    def clear(self) -> None:
        self._selected.clear()

    def selected_items(self) -> list[Item]:
        """The checked pool items in plan order."""
        return [self._items[i] for i in self._order if i in self._selected]

    def selected_handles(self) -> list[str]:
        return [i.handle for i in self.selected_items()]

    @property
    def selected_bytes(self) -> int:
        """Space expected to be freed: the exclusive allocated reclaim shown on the rows
        (not the Recycle Bin size of :func:`~storage_advisor.session.clean.total_size`)."""
        return sum(self._rows[i].size for i in self._selected)

    # -- text ----------------------------------------------------------------------------

    def summary_text(self) -> str:
        rows = list(self._rows.values())
        if not rows:
            return tr(self.lang, "gui.results.nothing")
        safe = sum(1 for r in rows if r.bulk_ok)
        review = len(rows) - safe
        return tr(
            self.lang,
            "gui.results.summary",
            size=format_size(sum(r.size for r in rows)),
            safe=f"{safe:,}",
            review=f"{review:,}",
        )

    def scan_text(self) -> str:
        row = self.data.scan
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(row.finished_at or row.started_at))
        return tr(self.lang, "gui.results.scan", root=clean(row.root), when=when)

    def selection_text(self) -> str:
        return tr(
            self.lang,
            "gui.results.selected",
            count=count_text(self.lang, len(self._selected)),
            size=format_size(self.selected_bytes),
        )

    def banners(self, recoverable_days: int | None = None) -> list[Banner]:
        out: list[Banner] = []
        if not self.status.platform_ok:
            out.append(Banner("error", tr(self.lang, "gui.banner.platform")))
        elif self.status.elevated:
            out.append(Banner("error", tr(self.lang, "gui.banner.elevated")))
        if self.data.xplan.stale:
            hours = self.data.xplan.scan_age_s // 3600
            out.append(Banner("error", tr(self.lang, "gui.banner.stale", hours=hours)))
        if self.data.partial:
            out.append(Banner("warning", tr(self.lang, "gui.banner.partial")))
        out.extend(Banner("warning", clean(w)) for w in self.data.warnings)
        if recoverable_days is not None:
            out.append(
                Banner("warning", tr(self.lang, "gui.banner.storage_sense", days=recoverable_days))
            )
        return out

    def confirm(
        self, volumes: Sequence[VolumePlan], recoverable_days: int | None
    ) -> ConfirmContent:
        """The confirmation dialog for the current selection (rule ids and labels only)."""
        lang = self.lang
        items = self.selected_items()
        by_rule: dict[str, list[Item]] = {}
        for i in items:
            rid = i.target.finding.rule_ids[0] if i.target.finding.rule_ids else "-"
            by_rule.setdefault(rid, []).append(i)
        lines: list[str] = []
        for rid, group in by_rule.items():
            rule = self.data.rules.get(rid)
            label = rule.name.get(lang) if rule is not None else tr(lang, "clean_no_rule")
            risk = RISK_LABELS.get(group[0].target.finding.risk, "")
            size = format_size(total_size(group))
            lines.append(f"{risk}  {rid}  {clean(label)}: {count_text(lang, len(group))}, {size}")
        notes = [tr(lang, "gui.confirm.restore")]
        review = sum(1 for i in items if not self._rows[i.target.finding.id].bulk_ok)
        if review:
            notes.append(tr(lang, "gui.confirm.review", n=review))
        if recoverable_days is not None:
            notes.append(tr(lang, "gui.confirm.storage_sense", days=recoverable_days))
        notes.append(tr(lang, "gui.confirm.space"))
        return ConfirmContent(
            title=tr(lang, "gui.confirm.title"),
            headline=tr(lang, "gui.confirm.headline", count=count_text(lang, len(items))),
            sizes=(
                tr(lang, "gui.confirm.bin_size", size=format_size(total_size(items))),
                tr(lang, "gui.confirm.freed", size=format_size(self.selected_bytes)),
            ),
            lines=tuple(lines),
            volumes=tuple(capacity_line(v, lang) for v in volumes),
            notes=tuple(notes),
            big_batch=is_big_batch(items),
            acknowledge=tr(lang, "gui.confirm.big_batch"),
            confirm_label=tr(lang, "gui.confirm.move"),
            cancel_label=tr(lang, "gui.cancel"),
        )


def capacity_line(vp: VolumePlan, lang: str) -> str:
    """One Recycle Bin capacity line (the same wording as ``stadv clean``)."""
    if vp.root is None:
        return tr(
            lang,
            "clean_capacity_refused",
            count=count_text(lang, vp.over_items),
            size=format_size(vp.over_bytes),
            reason=reason_text(lang, vp.reason.value if vp.reason else "", vp.detail),
        )
    text = tr(
        lang,
        "plan_budget",
        root=vp.root,
        cap=format_size(vp.capacity),
        used=format_size(vp.used),
        fit=count_text(lang, vp.fit_items),
        fit_size=format_size(vp.fit_bytes),
    )
    if vp.over_items:
        text += tr(
            lang,
            "clean_capacity_over",
            over=count_text(lang, vp.over_items),
            over_size=format_size(vp.over_bytes),
        )
    return text


# --- execution ----------------------------------------------------------------------------------


def outcome_label(outcome: str, lang: str) -> str:
    """Localized outcome (``recycled`` -> "Moved to the Recycle Bin")."""
    key = f"gui.outcome.{outcome}"
    return tr(lang, key) if key in MESSAGES["en"] else outcome.upper()


@dataclass(frozen=True, slots=True)
class OutcomeRow:
    outcome: str
    label: str
    path: str
    reason: str
    recycle_path: str
    ok: bool
    unfinished: bool = False
    """Did not finish and may have left its folder: check the Recycle Bin."""
    alarm: bool = False
    """A permanent delete was detected."""


@dataclass(slots=True)
class ExecutionView:
    """The live progress and the result page of a move.

    Unfinished items (interrupted or timed out, target not known to be in place) are shown
    as "check the Recycle Bin", never as a permanent delete; only a detected permanent
    delete raises the alarm (the same order of checks as ``stadv clean``). Both are
    computed from the results received so far, so they are shown even when the move
    stopped with an exception.
    """

    lang: str
    total: int
    rows: list[OutcomeRow] = field(default_factory=list)
    results: list[ItemResult] = field(default_factory=list)

    def add(self, r: ItemResult) -> OutcomeRow:
        unfinished = is_unfinished(r)
        reason = reason_text(self.lang, r.reason.value, r.detail) if r.reason else ""
        if unfinished:
            reason = (
                f"{reason}; {tr(self.lang, 'gui.result.check_bin')}"
                if reason
                else (tr(self.lang, "gui.result.check_bin"))
            )
        row = OutcomeRow(
            outcome=r.outcome.value,
            label=outcome_label(r.outcome.value, self.lang),
            path=clean(r.item.path),
            reason=reason,
            recycle_path=clean(r.recycle_path or ""),
            ok=r.outcome is Outcome.RECYCLED,
            unfinished=unfinished,
            alarm=is_alarm(r),
        )
        self.results.append(r)
        self.rows.append(row)
        return row

    @property
    def done(self) -> int:
        return len(self.results)

    def progress_text(self) -> str:
        return tr(self.lang, "gui.execute.progress", done=self.done, total=self.total)

    @property
    def unfinished(self) -> bool:
        return any(is_unfinished(r) for r in self.results)

    @property
    def alarm(self) -> bool:
        return any(is_alarm(r) for r in self.results)

    def banners(self) -> list[Banner]:
        out: list[Banner] = []
        if self.alarm:
            out.append(Banner("error", tr(self.lang, "gui.result.alarm")))
        if self.unfinished:
            out.append(Banner("error", tr(self.lang, "clean_unfinished")))
        return out

    def finish(self, report: ExecutionReport) -> list[OutcomeRow]:
        """Rows for checked items that were not even attempted (left out at the start)."""
        extra: list[OutcomeRow] = []
        for e in report.not_included:
            extra.append(
                OutcomeRow(
                    outcome="not_included",
                    label=outcome_label("not_included", self.lang),
                    path=clean(e.path or e.handle),
                    reason=reason_text(self.lang, e.reason.value, e.detail),
                    recycle_path="",
                    ok=False,
                )
            )
        return extra

    def summary_lines(self, report: ExecutionReport) -> list[str]:
        s = report.summary
        lines = [
            tr(
                self.lang,
                "gui.result.summary",
                ok=s.recycled,
                total=len(s.results) + len(report.not_included),
                size=format_size(s.moved_bytes),
            ),
        ]
        not_moved = len(s.results) - s.recycled + len(report.not_included)
        if not_moved:
            lines.append(tr(self.lang, "gui.result.not_moved", n=not_moved))
        if s.recycled:
            lines.append(tr(self.lang, "gui.result.restore"))
            lines.append(tr(self.lang, "clean_space_note"))
        return lines

    def stopped_lines(self) -> list[str]:
        """Summary when the move stopped with an error (only what was reported so far)."""
        moved = sum(1 for r in self.results if r.outcome is Outcome.RECYCLED)
        lines = [tr(self.lang, "gui.result.stopped", done=self.done, total=self.total)]
        if moved:
            lines.append(tr(self.lang, "gui.result.restore"))
        return lines


# --- history and diagnostics ---------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HistoryRow:
    when: str
    outcome: str
    size: str
    path: str
    bin_path: str
    in_bin: str


def history_rows(history: History, lang: str) -> list[HistoryRow]:
    rows: list[HistoryRow] = []
    for e in history.entries:
        outcome = outcome_label(e.outcome, lang)
        if e.reason:
            known = f"reason.{e.reason}" in MESSAGES["en"]
            outcome += f" ({tr(lang, f'reason.{e.reason}') if known else clean(e.reason)})"
        in_bin = "-" if e.in_bin is None else tr(lang, "yes" if e.in_bin else "no")
        rows.append(
            HistoryRow(
                when=time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(e.time)),
                outcome=outcome,
                size=format_size(e.size),
                path=clean(e.path),
                bin_path=clean(e.recycle_path or "-"),
                in_bin=in_bin,
            )
        )
    return rows


def storage_sense_line(ss: StorageSense | None, lang: str) -> str:
    if ss is None:
        ss = StorageSense(None, None)
    return storage_sense_text(ss, lang)


def diagnostics_rows(report: DoctorReport, lang: str) -> list[tuple[str, list[tuple[str, ...]]]]:
    """``[(section title, [(status, title, value, hint), ...]), ...]`` in doctor order."""
    out: list[tuple[str, list[tuple[str, ...]]]] = []
    for section in SECTIONS:
        checks = [c for c in report.checks if c.section == section]
        if not checks:
            continue
        out.append(
            (
                tr(lang, f"doctor_section.{section}"),
                [
                    (STATUS_LABELS[c.status], clean(c.title), clean(c.value), clean(c.hint))
                    for c in checks
                ],
            )
        )
    return out


def diagnostics_summary(report: DoctorReport, lang: str) -> str:
    c = report.counts()
    return tr(lang, "doctor_summary", ok=c["ok"], warn=c["warn"], fail=c["fail"], info=c["info"])
