"""View models of the GUI pages, without Qt (DESIGN §10.5, docs/UI-DESIGN.md).

The widgets in :mod:`.window` only display what these classes compute and forward clicks
to them, so every rule about what may be checked lives here and is unit-tested without a
display:

* Grades, sub-categories, ``movable``, ``preselected`` and ``bulk_ok`` come from the space
  view (``session.space``: the stored verdicts and the scan's ``whereismygb clean`` plan);
  nothing here changes them.
* Only movable items can be checked; the initial selection is the plan's (pre-selected
  items). A row of one item is checked by clicking it (a CHECK item only ever this way:
  one by one). Bulk actions (a row grouping several items, "select all safe") only add
  ``bulk_ok`` items; removing works on every item. DANGER items are never movable.
* Commands in the guidance (``powercfg /h off``, ``docker system prune``) are text to
  copy; nothing runs them.
* Advisory AI labels (``ResultsModel.apply_advisory``) replace display rows only; the
  selection, the totals and the confirmation keep reading the rule items, so AI text can
  never change what may be checked or appear in the confirmation (ADR-0001).

All text is localized through ``locales.tr`` (keys ``gui.*`` plus the CLI's ``reason.*``)
and every path or name from the file system goes through ``core.text.clean``. Rule ids,
verdict labels and full paths only appear in the "Details" part of the detail pane.
"""

from __future__ import annotations

import enum
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from whereismygb.core.errors import WhereIsMyGBError
from whereismygb.core.models import Media, ScanProgress
from whereismygb.core.sizes import format_size
from whereismygb.core.text import clean
from whereismygb.doctor.checks import SECTIONS, DoctorReport, Status
from whereismygb.llm.features import is_candidate
from whereismygb.llm.runner import AIResult
from whereismygb.locales import MESSAGES, tr
from whereismygb.platform.recycle import StorageSense
from whereismygb.session.advisory import apply_advisory
from whereismygb.session.clean import Confirmed, is_alarm, is_big_batch, is_unfinished
from whereismygb.session.drives import DriveChoice
from whereismygb.session.explain import Grade, grade_label
from whereismygb.session.findings import RISK_LABELS
from whereismygb.session.history import storage_sense_text
from whereismygb.session.plan import reason_text
from whereismygb.session.space import Inside, SpaceItem, SpaceRow, SpaceView
from whereismygb.trash.history import History
from whereismygb.trash.model import Item, ItemResult, Outcome
from whereismygb.trash.service import DEFAULT_MAX_SCAN_AGE_S, Excluded, VolumePlan

from .backend import CleanStatus, MoveReport, SpaceData, Suggestion
from .icons import icon_for

__all__ = [
    "LOW_SPACE_RATIO",
    "Banner",
    "BinView",
    "ChipView",
    "ConfirmContent",
    "ConfirmRow",
    "DetailView",
    "DriveCard",
    "ExecutionView",
    "FinishView",
    "HistoryRow",
    "InsideView",
    "MemberView",
    "OutcomeRow",
    "ResultsModel",
    "RowView",
    "ScanRunView",
    "ScanTarget",
    "TargetState",
    "count_text",
    "diagnostics_rows",
    "diagnostics_summary",
    "drive_cards",
    "error_text",
    "history_rows",
    "outcome_label",
    "reason_label",
    "start_label",
    "storage_sense_line",
    "suggestion_label",
    "warning_text",
    "basename",
    "check_title",
    "item_labels",
    "state_text",
]

#: A drive is "low on space" from this share of use on (red bar, "공간 부족").
LOW_SPACE_RATIO = 0.9


def count_text(lang: str, n: int) -> str:
    """``1 item`` / ``3 items`` (``1개`` / ``3개``)."""
    return tr(lang, "item") if n == 1 else tr(lang, "items", n=n)


def when_text(ts: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))


def suggestion_label(s: Suggestion, lang: str) -> str:
    return tr(lang, f"gui.suggest.{s.key}")


def warning_text(code: str, message: str, lang: str) -> str:
    """A scan warning (pre-flight notice or data-folder note) in ``lang``: the
    ``gui.warn.<code>`` text when there is one, else the (cleaned) English message."""
    key = f"gui.warn.{code}"
    return tr(lang, key) if key in MESSAGES["en"] else clean(message)


#: ``WhereIsMyGBError.code`` values with a GUI message of their own (``gui.err.<code>``).
_ERROR_CODES = frozenset(
    {
        "lock_busy",
        "remote",
        "sync_root",
        "not_found",
        "not_a_directory",
        "device_path",
        "elevated",
        "not_windows",
        "scan_too_old",
        "scan_not_current",
        "no_scan",
        "executor_unavailable",
        "scan_not_found",
        "not_one_scan",
        "unreadable",
        "bad_name",
        "unc",
        "disk_full",
        "writer_failed",
        "not_owned",
        "protected_folder",
        "drive_root",
        "reparse",
        "root_is_reparse",
        "unresolvable",
        "not_absolute",
    }
)


def error_text(exc: BaseException, lang: str) -> str:
    """A user-facing message for ``exc`` (localized for the known ``WhereIsMyGBError`` codes)."""
    if isinstance(exc, WhereIsMyGBError):
        if exc.code in _ERROR_CODES:
            return tr(lang, f"gui.err.{exc.code}")
        return clean(exc.message)
    detail = getattr(exc, "strerror", None) or str(exc) or type(exc).__name__
    return clean(str(detail))


def reason_label(lang: str, code: str) -> str:
    """A plain-language reason: ``gui.reason.<code>`` when the CLI text is technical
    (``--select``, reparse points...), else the CLI's ``reason.<code>``."""
    key = f"gui.reason.{code}"
    return tr(lang, key) if key in MESSAGES["en"] else reason_text(lang, code)


def basename(path: str) -> str:
    """The last component of ``path`` (cleaned)."""
    text = clean(path)
    name = text.rstrip("\\/").replace("/", "\\").rsplit("\\", 1)[-1]
    return name or text


def item_labels(items: Sequence[SpaceItem]) -> dict[str, str]:
    """``item id -> label``: the title, with `` · <file or folder name>`` added when several
    of ``items`` share a title (three "Temporary files" become distinguishable)."""
    counts = Counter(clean(i.title) for i in items)
    out: dict[str, str] = {}
    for i in items:
        title = clean(i.title)
        name = basename(i.path)
        out[i.id] = f"{title} · {name}" if counts[title] > 1 and name != title else title
    return out


def state_text(state: str, lang: str) -> str:
    """Screen-reader text of a row's check box (``all``, ``some``, ``none``, ``locked``,
    ``pick``)."""
    return tr(lang, f"gui.a11y.{state}")


def _elide_middle(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    keep = max(1, (limit - 3) // 2)
    return f"{text[:keep]}...{text[-keep:]}"


@dataclass(frozen=True, slots=True)
class Banner:
    level: str
    """``error`` (moving is disabled), ``warning`` or ``info``."""
    text: str


def status_banners(status: CleanStatus, lang: str) -> list[Banner]:
    """Platform and elevation banners (moving is disabled under both)."""
    if not status.platform_ok:
        return [Banner("error", tr(lang, "gui.banner.platform"))]
    if status.elevated:
        return [Banner("error", tr(lang, "gui.banner.elevated"))]
    return []


# --- drives page -------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DriveCard:
    """One drive on the home page."""

    root: str
    letter: str
    name: str
    meta: str
    """``SSD · Windows 설치 드라이브``."""
    scannable: bool
    reason: str
    """Why it is not offered ("" when scannable)."""
    free: str
    """``14.6 GB`` ("" when unknown)."""
    low: bool
    ratio: float | None
    """Used share 0..1 (None when unknown)."""
    usage: str
    """``476 GB 중 461 GB 사용``."""
    percent: str
    last_scan: str
    """``마지막 검사 2026-11-09 23:40`` or ""."""
    last_scan_uid: str | None
    is_system: bool
    used_bytes: int | None

    @property
    def preselect(self) -> bool:
        """Checked when the page opens: the Windows drive and drives low on space."""
        return self.scannable and (self.is_system or self.low)

    def accessible(self, lang: str) -> str:
        parts = [self.name, self.meta]
        if self.scannable:
            parts += [tr(lang, "gui.drives.free", size=self.free), self.usage, self.last_scan]
        else:
            parts.append(self.reason)
        return ", ".join(p for p in parts if p)


def _media_text(media: Media) -> str:
    return {Media.SSD: "SSD", Media.HDD: "HDD"}.get(media, "")


def drive_cards(choices: Sequence[DriveChoice], lang: str) -> list[DriveCard]:
    out: list[DriveCard] = []
    for c in choices:
        info = c.info
        meta = [_media_text(info.media)]
        if info.is_system:
            meta.append(tr(lang, "gui.drives.system"))
        if not any(meta) and info.fs_name:
            meta.append(clean(info.fs_name))
        used = info.used_bytes
        total = info.total_bytes
        ratio = used / total if used is not None and total else None
        free = format_size(info.free_bytes) if info.free_bytes is not None else ""
        usage = (
            tr(lang, "gui.drives.usage", total=format_size(total), used=format_size(used))
            if used is not None and total
            else ""
        )
        last = c.last_scan
        when = last.finished_at if last is not None else None
        out.append(
            DriveCard(
                root=info.root,
                letter=info.letter,
                name=c.name,
                meta=" · ".join(m for m in meta if m),
                scannable=c.scannable,
                reason="" if c.scannable else c.status,
                free=free,
                low=ratio is not None and ratio >= LOW_SPACE_RATIO,
                ratio=ratio,
                usage=usage,
                percent=f"{ratio * 100:.0f}%" if ratio is not None else "",
                last_scan=tr(lang, "gui.drives.last_scan", when=when_text(when)) if when else "",
                last_scan_uid=last.scan_uid if last is not None and when else None,
                is_system=info.is_system,
                used_bytes=used,
            )
        )
    return out


def start_label(n: int, lang: str) -> str:
    """The primary button of the drives page."""
    if n == 1:
        return tr(lang, "gui.drives.start_one")
    return tr(lang, "gui.drives.start", n=n) if n else tr(lang, "gui.drives.pick")


# --- scanning ----------------------------------------------------------------------------------


class TargetState(enum.StrEnum):
    WAITING = "waiting"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class ScanTarget:
    """A drive (or one folder) of a scan run."""

    root: str
    name: str
    short: str
    """``C:`` (a drive) or the folder name, for "after C:"."""
    used_bytes: int | None = None
    drive: bool = True
    """A whole drive (else one folder)."""


@dataclass(slots=True)
class ScanRunView:
    """The scanning page: one card per target, scanned one after another."""

    lang: str
    targets: list[ScanTarget]
    states: list[TargetState] = field(default_factory=list)
    progress: list[ScanProgress | None] = field(default_factory=list)
    judging: list[bool] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    uids: list[str | None] = field(default_factory=list)
    finished: bool = False

    def __post_init__(self) -> None:
        n = len(self.targets)
        self.states = [TargetState.WAITING] * n
        self.progress = [None] * n
        self.judging = [False] * n
        self.errors = [""] * n
        self.uids = [None] * n

    def begin(self, i: int) -> None:
        self.states[i] = TargetState.RUNNING

    def update(self, i: int, p: ScanProgress) -> None:
        self.progress[i] = p

    def phase(self, i: int, phase: str) -> None:
        self.judging[i] = phase in ("judging", "loading")

    def done(self, i: int, scan_uid: str) -> None:
        self.states[i] = TargetState.DONE
        self.uids[i] = scan_uid

    def fail(self, i: int, text: str) -> None:
        self.states[i] = TargetState.FAILED
        self.errors[i] = text

    def cancel_from(self, i: int) -> None:
        for j in range(i, len(self.targets)):
            if self.states[j] in (TargetState.WAITING, TargetState.RUNNING):
                self.states[j] = TargetState.CANCELLED

    @property
    def scanned(self) -> list[str]:
        return [u for u in self.uids if u is not None]

    @property
    def failures(self) -> list[int]:
        return [i for i, s in enumerate(self.states) if s is TargetState.FAILED]

    def title(self) -> str:
        if self.finished and self.failures:
            return tr(self.lang, "gui.scan.title_failed")
        if not any(t.drive for t in self.targets):
            return tr(self.lang, "gui.scan.title_folder")
        return tr(self.lang, "gui.scan.title")

    def subtitle(self) -> str:
        if self.finished and self.failures:
            return tr(
                self.lang, "gui.scan.subtitle_failed", n=len(self.failures), ok=len(self.scanned)
            )
        return tr(self.lang, "gui.scan.subtitle")

    def state(self, i: int) -> tuple[str, str]:
        """``(text, tone)``; tone ``run``, ``wait``, ``done`` or ``failed``."""
        s = self.states[i]
        if s is TargetState.RUNNING:
            key = "gui.scan.state.judging" if self.judging[i] else "gui.scan.state.running"
            return tr(self.lang, key), "run"
        if s is TargetState.DONE:
            return tr(self.lang, "gui.scan.state.done"), "done"
        if s is TargetState.FAILED:
            return tr(self.lang, "gui.scan.state.failed"), "failed"
        if s is TargetState.CANCELLED:
            return tr(self.lang, "gui.scan.state.cancelled"), "wait"
        if i == 0:
            return tr(self.lang, "gui.scan.state.queued"), "wait"
        before = self.targets[i - 1].short
        return tr(self.lang, "gui.scan.state.waiting", before=before), "wait"

    def stats(self, i: int) -> list[tuple[str, str]]:
        """Three ``(value, label)`` counters of a running or finished target."""
        p = self.progress[i]
        dirs = f"{p.dirs:,}" if p else "0"
        files = f"{p.files:,}" if p else "0"
        size = format_size(p.alloc_bytes) if p else "0 B"
        used = self.targets[i].used_bytes
        size_label = (
            tr(self.lang, "gui.scan.stat.size_of", used=format_size(used))
            if used
            else tr(self.lang, "gui.scan.stat.size")
        )
        return [
            (dirs, tr(self.lang, "gui.scan.stat.dirs")),
            (files, tr(self.lang, "gui.scan.stat.files")),
            (size, size_label),
        ]

    def current(self, i: int) -> str:
        p = self.progress[i]
        if self.states[i] is not TargetState.RUNNING or p is None or self.judging[i]:
            return ""
        return _elide_middle(clean(p.current), 120) if p.current else ""

    def steps(self, i: int) -> tuple[str, str]:
        """States of "reading the file list" and "grading with the rules": ``done``,
        ``cur`` or ``todo``."""
        s = self.states[i]
        if s is TargetState.DONE:
            return "done", "done"
        if s is TargetState.RUNNING:
            return ("done", "cur") if self.judging[i] else ("cur", "todo")
        return "todo", "todo"


def scan_targets(cards: Iterable[DriveCard]) -> list[ScanTarget]:
    return [ScanTarget(c.root, c.name, f"{c.letter}:", c.used_bytes) for c in cards]


def folder_target(path: str) -> ScanTarget:
    name = clean(path)
    tail = name.rstrip("\\/").replace("/", "\\").rsplit("\\", 1)[-1] or name
    return ScanTarget(path, name, tail, drive=False)


# --- results -----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RowView:
    key: str
    title: str
    description: str
    grade: Grade
    grade_label: str
    chip: str
    """``확인 필요 · 게임 (Steam)``."""
    icon: str
    size: int
    size_text: str
    drive: str
    items: tuple[SpaceItem, ...]
    advisory: str = ""
    """``AI 추정 · 다시 만들어지는 캐시`` of an item the AI described (template text, drawn
    after the grade in the info colour); "" otherwise. Display only."""

    @property
    def movable(self) -> tuple[SpaceItem, ...]:
        return tuple(i for i in self.items if i.movable)

    @property
    def locked(self) -> bool:
        return not self.movable

    @property
    def group(self) -> bool:
        return len(self.items) > 1


@dataclass(frozen=True, slots=True)
class BinView:
    grade: Grade
    label: str
    size: str
    count: str
    meaning: str
    icon: str


@dataclass(frozen=True, slots=True)
class ChipView:
    key: str
    """"" for every drive, else ``C:``."""
    label: str


@dataclass(frozen=True, slots=True)
class MemberView:
    """One item of a grouped row (checked one by one in the detail pane)."""

    item_id: str
    title: str
    path: str
    size: str
    movable: bool
    checked: bool


@dataclass(frozen=True, slots=True)
class DetailView:
    key: str
    title: str
    icon: str
    grade: Grade
    grade_label: str
    chip: str
    size: str
    what: str
    why_title: str
    why: str
    how: str
    command: str
    """A guidance command to copy ("" when there is none)."""
    command_note: str
    note: str
    """Why WhereIsMyGB does not move it ("" when it can)."""
    path: str
    """Cleaned path shown under the buttons."""
    open_path: str | None
    """The path for "Open folder" (None: not offered)."""
    inside: tuple[str, str] | None
    """``(scan_uid, path)`` for "What's inside" (folders only)."""
    details: tuple[tuple[str, str], ...]
    members: tuple[MemberView, ...] = ()
    group_hint: str = ""
    ai_title: str = ""
    """``AI 추정 (참고용)`` when the AI described the item, else ""."""
    ai_label: str = ""
    ai_text: str = ""
    """The advisory description (template, confidence, the model's short reason)."""
    ai_note: str = ""
    """The fixed note: the rules decide, the AI only describes."""


@dataclass(frozen=True, slots=True)
class InsideEntryView:
    name: str
    size: str
    is_dir: bool
    path: str
    listed: bool


@dataclass(frozen=True, slots=True)
class InsideView:
    title: str
    entries: tuple[InsideEntryView, ...]
    empty: str


@dataclass(frozen=True, slots=True)
class ConfirmRow:
    grade: Grade
    grade_label: str
    title: str
    size: str
    path: str = ""
    """The full path (tooltip)."""


@dataclass(frozen=True, slots=True)
class ConfirmContent:
    window_title: str
    title: str
    """``3개를 휴지통으로 옮길까요?``."""
    lead: str
    rows: tuple[ConfirmRow, ...]
    freed: tuple[str, str]
    """("확보 예상", size): the exclusive allocated size, as the results page shows."""
    bin_size: tuple[str, str]
    """("휴지통에 들어갈 크기", size): max(logical, allocated) per item, as ``whereismygb clean``;
    it drives the big-batch and capacity checks."""
    facts: tuple[str, ...]
    problems: tuple[str, ...]
    """Recycle Bin capacity problems per volume."""
    review_note: str
    big_batch: bool
    """An extra explicit acknowledgement is required (10 GB / 1,000 items)."""
    acknowledge: str
    confirm_label: str
    cancel_label: str


_GRADE_ICONS = {Grade.SAFE: "safe", Grade.CHECK: "check", Grade.DANGER: "danger"}


def grade_icon(grade: Grade) -> str:
    return _GRADE_ICONS[grade]


def _sub_label(item: SpaceItem, lang: str) -> str:
    return item.subcategory_label or tr(lang, "space.kind.unknown")


def _advisory(item: SpaceItem) -> str:
    return clean(item.advisory_label) if item.advisory_label else ""


def _chip(item: SpaceItem, grade: Grade, lang: str, *, advised: bool = False) -> str:
    """``확인 필요 · 게임 (Steam)``; only the grade when the AI described the item (its
    label is drawn next to it, in the info colour: :attr:`RowView.advisory`)."""
    if advised:
        return grade_label(grade, lang)
    return f"{grade_label(grade, lang)} · {_sub_label(item, lang)}"


def _drive_list(drives: Sequence[str]) -> str:
    return ", ".join(drives)


class ResultsModel:
    """The results page: rows, filters, the live selection and the confirmation text."""

    def __init__(
        self,
        data: SpaceData,
        lang: str,
        status: CleanStatus,
        *,
        moved: Iterable[str] = (),
        clock: Callable[[], float] = time.time,
    ) -> None:
        """``moved``: ids of items already moved to the Recycle Bin in this session (they
        stay unselectable, also when the same results are opened again)."""
        self.data = data
        self.view = data.view
        self.lang = lang
        self.status = status
        self.clock = clock
        space_rows = self.view.rows()
        self.rows = [self._row(r) for r in space_rows]
        self._by_key = {r.key: r for r in self.rows}
        self._space_rows = {r.key: r for r in space_rows}
        self._row_of_item = {i.id: r.key for r in space_rows for i in r.items}
        self._row_index = {r.key: n for n, r in enumerate(self.rows)}
        self._advised: dict[str, SpaceItem] = {}
        """Items with an advisory label (``session.advisory``), by id: display only. The
        selection, the totals and the confirmation keep reading the rule items
        (``self._items``, ``self.view``), so AI text can never reach them."""
        movable = {i.id: i for i in self.view.items if i.movable}
        self._moved: set[str] = set(moved) & movable.keys()
        self._items = {k: v for k, v in movable.items() if k not in self._moved}
        self._order = {i.id: n for n, i in enumerate(self.view.items)}
        self.initial = frozenset(i.id for i in self._items.values() if i.preselected)
        self._selected: set[str] = set(self.initial)
        self.drive_filter = ""
        self.grade_filter: Grade | None = None
        self._finished = [d.scan.finished_at or d.scan.started_at for d in self.view.drives]
        self.drives = [d.drive for d in self.view.drives]
        # Painting asks for a row's state many times per repaint, and a grouped row can
        # hold thousands of items: both are cached (states until the selection changes,
        # movable items until something is moved).
        self._movable: dict[str, tuple[SpaceItem, ...]] = {}
        self._states: dict[str, str] = {}
        self._visible: tuple[str, Grade | None, list[RowView]] | None = None
        self._member_text: dict[str, tuple[tuple[str, str, str], ...]] = {}

    def _row(self, r: SpaceRow) -> RowView:
        first = r.items[0]
        lang = self.lang
        if len(r.items) > 1:
            description = tr(lang, "gui.results.group_desc", n=len(r.items))
            title = clean(r.title)
        else:
            description = clean(first.description)
            title = clean(first.title)
        advisory = _advisory(first) if len(r.items) == 1 else ""
        return RowView(
            key=r.key,
            title=title,
            description=description,
            grade=r.grade,
            grade_label=grade_label(r.grade, lang),
            chip=_chip(first, r.grade, lang, advised=bool(advisory)),
            icon=icon_for(first.subcategory, first.target_kind),
            size=r.size,
            size_text=format_size(r.size),
            drive=first.drive,
            items=r.items,
            advisory=advisory,
        )

    # -- state ---------------------------------------------------------------------------

    @property
    def scan_age_s(self) -> int:
        """Age of the oldest scan, now (results left open keep ageing)."""
        now = self.clock()
        return int(max((now - f for f in self._finished), default=0))

    @property
    def stale(self) -> bool:
        return self.scan_age_s > DEFAULT_MAX_SCAN_AGE_S

    @property
    def can_clean(self) -> bool:
        """Moving is possible at all (platform, elevation, scan age)."""
        return self.status.can_clean and not self.stale

    @property
    def selected(self) -> frozenset[str]:
        return frozenset(self._selected)

    def row(self, key: str) -> RowView | None:
        return self._by_key.get(key)

    def visible_rows(self) -> list[RowView]:
        cached = self._visible
        if cached is not None and cached[:2] == (self.drive_filter, self.grade_filter):
            return list(cached[2])
        rows = [
            r
            for r in self.rows
            if (not self.drive_filter or r.drive == self.drive_filter)
            and (self.grade_filter is None or r.grade is self.grade_filter)
        ]
        self._visible = (self.drive_filter, self.grade_filter, rows)
        return list(rows)

    def set_drive(self, drive: str) -> None:
        self.drive_filter = drive if drive in self.drives else ""

    def set_grade(self, grade: Grade | None) -> None:
        """Filter by grade; choosing the current grade again shows every grade."""
        self.grade_filter = None if grade is self.grade_filter else grade

    def is_checked(self, item_id: str) -> bool:
        return item_id in self._selected

    def movable(self, row: RowView) -> tuple[SpaceItem, ...]:
        """The items of ``row`` that can still be checked (movable, not moved yet)."""
        found = self._movable.get(row.key)
        if found is None or self._by_key.get(row.key) is not row:
            found = tuple(i for i in row.items if i.id in self._items)
            if self._by_key.get(row.key) is row:
                self._movable[row.key] = found
        return found

    def _selection_changed(self) -> None:
        self._states.clear()

    def mark_moved(self, item_ids: Iterable[str]) -> None:
        """Items just moved to the Recycle Bin (``SpaceItem.id``) can no longer be checked
        and leave the selection and the totals."""
        for item_id in item_ids:
            if item_id in self._items:
                self._moved.add(item_id)
                del self._items[item_id]
                self._selected.discard(item_id)
        self._movable.clear()
        self._selection_changed()

    @property
    def moved(self) -> frozenset[str]:
        return frozenset(self._moved)

    def set_item(self, item_id: str, on: bool) -> bool:
        """Check or uncheck one item (any grade, one by one); False (and no change) when
        it cannot be moved."""
        if item_id not in self._items:
            return False
        if on:
            self._selected.add(item_id)
        else:
            self._selected.discard(item_id)
        self._selection_changed()
        return True

    def row_state(self, key: str) -> str:
        """``locked`` (nothing movable), ``pick`` (a grouped row whose members are only
        picked one by one, none picked yet), else ``all``, ``some`` or ``none`` checked."""
        state = self._states.get(key)
        if state is None:
            state = self._states[key] = self._row_state(key)
        return state

    def _row_state(self, key: str) -> str:
        row = self._by_key.get(key)
        movable = self.movable(row) if row is not None else ()
        if row is None or not movable:
            return "locked"
        hits = sum(1 for i in movable if i.id in self._selected)
        if hits == 0:
            # a grouped row with nothing to add in bulk: its members are picked one by one
            if row.group and not any(i.bulk_ok for i in movable):
                return "pick"
            return "none"
        return "all" if hits == len(movable) else "some"

    def toggle_row(self, key: str) -> bool:
        """A click on a row's check box. A row of one item: toggle it (the explicit,
        one-by-one choice). A grouped row (a bulk action): add its ``bulk_ok`` items only,
        or, when they are all checked already (or there are none and something is
        checked), remove every item of the row. Returns False when nothing could change
        (locked, or a group whose members must be picked one by one, also when a single
        such member is left)."""
        row = self._by_key.get(key)
        movable = self.movable(row) if row is not None else ()
        if row is None or not movable:
            return False
        if not row.group:
            only = movable[0].id
            return self.set_item(only, only not in self._selected)
        bulk = {i.id for i in movable if i.bulk_ok}
        every = {i.id for i in movable}
        if bulk and not bulk <= self._selected:
            self._selected |= bulk
            self._selection_changed()
            return True
        if every & self._selected:
            self._selected -= every
            self._selection_changed()
            return True
        return False

    def select_safe(self) -> int:
        """ "Select all safe" over the visible rows: every ``bulk_ok`` item (never a CHECK
        item). Returns how many were added."""
        added = {
            i.id
            for r in self.visible_rows()
            for i in self.movable(r)
            if i.bulk_ok and i.id not in self._selected
        }
        self._selected |= added
        self._selection_changed()
        return len(added)

    def reset(self) -> None:
        """Back to the plan's default selection (minus what was moved meanwhile)."""
        self._selected = set(self.initial) - self._moved
        self._selection_changed()

    def clear(self) -> None:
        self._selected.clear()
        self._selection_changed()

    def bulk_ok_ids(self) -> frozenset[str]:
        return frozenset(i for i, it in self._items.items() if it.bulk_ok)

    def selected_items(self) -> list[SpaceItem]:
        """The checked items, largest first (the space view's order)."""
        return sorted((self._items[i] for i in self._selected), key=lambda i: self._order[i.id])

    def selected_pool(self) -> list[Item]:
        """The plan's pool items of the selection (Recycle Bin sizes, capacity)."""
        return [i.pool_item for i in self.selected_items() if i.pool_item is not None]

    def confirmed(self) -> list[Confirmed]:
        """The hand-over to ``CleanSession.run_confirmed``."""
        return [c for c in (i.confirmed() for i in self.selected_items()) if c is not None]

    @property
    def selected_bytes(self) -> int:
        """Space expected to be freed: the exclusive allocated sizes shown on the rows
        (not the Recycle Bin size of ``session.clean.total_size``)."""
        return sum(self._items[i].size for i in self._selected)

    # -- advisory AI labels (display only) ---------------------------------------------

    def ai_candidates(self) -> tuple[int, int]:
        """``(count, bytes)`` of the items the AI may describe (``llm.features``), not
        counting what was moved in this session."""
        found = [i for i in self.view.items if is_candidate(i) and i.id not in self._moved]
        return len(found), sum(i.size for i in found)

    def ai_view(self) -> SpaceView:
        """The space view the labeller gets: without the items moved to the Recycle Bin in
        this session (they are gone; nothing about them is sent or labelled)."""
        if not self._moved:
            return self.view
        kept = tuple(i for i in self.view.items if i.id not in self._moved)
        return SpaceView(kept, self.view.drives, self.view.notices)

    def apply_advisory(self, results: Iterable[AIResult]) -> list[str]:
        """Show advisory results (``session.advisory.apply_advisory``) and return the keys
        of the rows that changed (only those need a repaint). Grades, ``movable``, the
        selection, the totals and the confirmation do not change: only the rows' display
        items are replaced."""
        wanted = [r for r in results if r.item_id in self._row_of_item]
        if not wanted:
            return []
        originals = tuple(
            it for it in (self.view.item(r.item_id) for r in wanted) if it is not None
        )
        described = apply_advisory(SpaceView(originals, ()), wanted, self.lang)
        keys: list[str] = []
        for it in described.items:
            if it.advisory_label is None:  # not an item the AI may describe: ignored
                continue
            self._advised[it.id] = it
            keys.append(self._row_of_item[it.id])
        keys = list(dict.fromkeys(keys))
        for key in keys:
            self._rebuild_row(key)
        return keys

    def clear_advisory(self) -> list[str]:
        """Drop every advisory label (AI turned off); returns the rows that changed."""
        keys = list(dict.fromkeys(self._row_of_item[i] for i in self._advised))
        self._advised.clear()
        for key in keys:
            self._rebuild_row(key)
        return keys

    @property
    def advised(self) -> frozenset[str]:
        return frozenset(self._advised)

    def _rebuild_row(self, key: str) -> None:
        base = self._space_rows[key]
        items = tuple(self._advised.get(i.id, i) for i in base.items)
        row = self._row(SpaceRow(base.key, base.title, base.grade, base.size, items))
        self.rows[self._row_index[key]] = row
        self._by_key[key] = row
        self._movable.pop(key, None)
        self._states.pop(key, None)
        self._visible = None

    # -- text ----------------------------------------------------------------------------

    def title(self) -> str:
        """A measurement, not a sentence: ``23개 · 295.5 GB`` (items and their total size
        by grade)."""
        if not self.rows:
            return tr(self.lang, "gui.results.title_none")
        n = len(self.rows)
        size = format_size(sum(self.grade_bytes()))
        key = "gui.results.title_one" if n == 1 else "gui.results.title"
        return tr(self.lang, key, n=n, size=size)

    def subtitle(self) -> str:
        lang = self.lang
        drive_roots = [d for d in self.view.drives if d.is_drive_root]
        if drive_roots and len(drive_roots) == len(self.view.drives):
            where = tr(lang, "gui.results.where_drives", drives=_drive_list(self.drives))
        elif len(self.view.drives) == 1:
            where = tr(
                lang, "gui.results.where_folder", folder=clean(self.view.drives[0].scan.root)
            )
        else:
            where = tr(lang, "gui.results.where_many", n=len(self.view.drives))
        pre = len(self.initial)
        if pre == 1:
            picked = tr(lang, "gui.results.preselected_one")
        elif pre:
            picked = tr(lang, "gui.results.preselected", n=pre)
        else:
            picked = tr(lang, "gui.results.preselected_none")
        finished = [d.scan.finished_at or d.scan.started_at for d in self.view.drives]
        when = tr(lang, "gui.results.scanned_at", when=when_text(min(finished))) if finished else ""
        return " · ".join(p for p in (where, picked, when) if p)

    def chips(self, free: Mapping[str, str] | None = None) -> list[ChipView]:
        """The drive filter (two drives or more); ``free``: ``{"C:": "14.6 GB"}`` from
        the drive list, shown as ``C: · 14.6 GB 남음``."""
        if len(self.view.drives) < 2:
            return []
        free = free or {}
        out = [ChipView("", tr(self.lang, "gui.results.all_drives"))]
        for d in self.view.drives:
            space = free.get(d.drive, "")
            label = (
                tr(self.lang, "gui.results.chip_free", drive=d.drive, free=space)
                if space
                else d.drive
            )
            out.append(ChipView(d.drive, label))
        return out

    def grade_bytes(self) -> list[int]:
        """Bytes per grade (in :class:`Grade` order) for the drive filter, without what
        was moved in this session: the memory map and the legend."""
        drives = [
            d for d in self.view.drives if not self.drive_filter or d.drive == self.drive_filter
        ]
        moved = [
            i
            for i in self.view.items
            if i.id in self._moved and (not self.drive_filter or i.drive == self.drive_filter)
        ]
        out: list[int] = []
        for g in Grade:
            size = sum(d.by_grade.get(g, 0) for d in drives)
            size -= sum(i.own_size for i in moved if i.grade is g)
            out.append(max(0, size))
        return out

    def bins(self) -> list[BinView]:
        out: list[BinView] = []
        for g, size in zip(Grade, self.grade_bytes(), strict=True):
            n = sum(
                1
                for r in self.rows
                if r.grade is g and (not self.drive_filter or r.drive == self.drive_filter)
            )
            out.append(
                BinView(
                    grade=g,
                    label=grade_label(g, self.lang),
                    size=format_size(size),
                    count=count_text(self.lang, n),
                    meaning=tr(self.lang, f"gui.grade.meaning.{g.value}"),
                    icon=grade_icon(g),
                )
            )
        return out

    def list_header(self) -> str:
        n = len(self.visible_rows())
        if self.grade_filter is None:
            return tr(self.lang, "gui.results.list_all", n=n)
        return tr(
            self.lang,
            "gui.results.list_grade",
            grade=grade_label(self.grade_filter, self.lang),
            n=n,
        )

    def empty_text(self) -> str:
        if not self.rows:
            return tr(self.lang, "gui.results.empty")
        return tr(self.lang, "gui.results.empty_filter")

    def selection_text(self) -> tuple[str, str]:
        """``("3개 선택", "확보 예상 6.6 GB")``."""
        return (
            tr(self.lang, "gui.results.selected", n=len(self._selected)),
            tr(self.lang, "gui.results.freed", size=format_size(self.selected_bytes)),
        )

    def banners(self, warnings: Sequence[str] = ()) -> list[Banner]:
        out = status_banners(self.status, self.lang)
        if self.stale:
            out.append(
                Banner("error", tr(self.lang, "gui.banner.stale", hours=self.scan_age_s // 3600))
            )
        out.extend(Banner("warning", clean(w)) for w in (*self.data.warnings, *warnings))
        return out

    def notices(self) -> list[str]:
        """Denied folders, nested scans, items not listed, unusable scans."""
        lang = self.lang
        drive_of = {d.scan.scan_uid: d.drive for d in self.view.drives}
        out: list[str] = []
        for d in self.view.drives:
            if d.denied_dirs:
                out.append(tr(lang, "gui.notice.denied", drive=d.drive, n=d.denied_dirs))
        for n in self.view.notices:
            where = drive_of.get(n.scan_uid, "")
            if n.code in ("nested_scan", "not_listed"):
                text = clean(n.message)
            else:
                key = f"gui.notice.{n.code}"
                text = tr(lang, key) if key in MESSAGES["en"] else tr(lang, "gui.notice.unusable")
            out.append(f"{where} {text}".strip() if where else text)
        return out

    # -- detail pane ---------------------------------------------------------------------

    def detail(self, key: str) -> DetailView | None:
        row = self._by_key.get(key)
        if row is None:
            return None
        lang = self.lang
        first = row.items[0]
        e = first.explanation
        grade = row.grade
        single = not row.group
        note = ""
        movable = self.movable(row)
        if any(i.id in self._moved for i in row.items) and not movable:
            note = tr(lang, "gui.detail.note.moved")
        elif not movable:
            if first.subcategory == "game":
                note = tr(lang, "gui.detail.note.game")
            elif grade is Grade.DANGER:
                note = tr(lang, "gui.detail.note.danger")
            else:
                note = tr(lang, "gui.detail.note.check")
        open_ok = (
            single
            and first.source not in ("protected", "structural")
            and first.block_code != "sync_root"
        )
        details: list[tuple[str, str]] = [(tr(lang, "gui.detail.drive"), first.drive)]
        if first.rule_ids:
            details.append((tr(lang, "gui.detail.rule"), ", ".join(first.rule_ids)))
        if first.risk:
            details.append(
                (tr(lang, "gui.detail.verdict"), RISK_LABELS.get(first.risk, first.risk))
            )
        details.append(
            (
                tr(lang, "gui.detail.source"),
                tr(lang, f"gui.detail.source.{first.subcategory_source}"),
            )
        )
        if first.block_code:
            details.append((tr(lang, "gui.detail.block"), reason_label(lang, first.block_code)))
        details.append((tr(lang, "gui.detail.scan"), first.scan_uid[:6]))
        members: tuple[MemberView, ...] = ()
        hint = ""
        if not single:
            texts = self._member_text.get(key)
            if texts is None:  # labels, paths and sizes never change: once per row
                labels = item_labels(row.items)
                texts = tuple((labels[i.id], clean(i.path), format_size(i.size)) for i in row.items)
                self._member_text[key] = texts
            members = tuple(
                MemberView(
                    item_id=i.id,
                    title=title,
                    path=path,
                    size=size,
                    movable=i.id in self._items,
                    checked=i.id in self._selected,
                )
                for i, (title, path, size) in zip(row.items, texts, strict=True)
            )
            if movable and not any(i.bulk_ok for i in movable):
                hint = tr(lang, "gui.detail.one_by_one")
        ai_title = ai_label = ai_text = ai_note = ""
        if single and first.advisory_description:
            ai_title = tr(lang, "gui.ai.detail.title")
            ai_label = row.advisory
            ai_text = clean(first.advisory_description)
            ai_note = tr(lang, "gui.ai.detail.note")
        return DetailView(
            key=key,
            title=row.title,
            icon=row.icon,
            grade=grade,
            grade_label=row.grade_label,
            chip=row.chip,
            size=row.size_text,
            what=clean(e.what),
            why_title=tr(lang, f"gui.detail.why.{grade.value}"),
            why=clean(e.why),
            how=clean(e.how),
            command=e.guidance.command if e.guidance is not None else "",
            command_note=clean(e.guidance.note) if e.guidance is not None else "",
            note=note,
            path=clean(first.path) if single else "",
            open_path=first.path if open_ok else None,
            inside=(first.scan_uid, first.path) if single and first.target_kind == "dir" else None,
            details=tuple(details),
            members=members,
            group_hint=hint,
            ai_title=ai_title,
            ai_label=ai_label,
            ai_text=ai_text,
            ai_note=ai_note,
        )

    def inside_view(self, inside: Inside | None) -> InsideView:
        lang = self.lang
        if inside is None:
            return InsideView(tr(lang, "gui.inside.title"), (), tr(lang, "gui.inside.gone"))
        entries = [
            InsideEntryView(
                clean(e.name), format_size(e.size), e.is_dir, e.path, e.item_id is not None
            )
            for e in sorted(
                (*inside.folders, *inside.files), key=lambda e: (-e.size, e.name.casefold())
            )
        ]
        return InsideView(
            tr(lang, "gui.inside.of", path=clean(inside.path), size=format_size(inside.size)),
            tuple(entries),
            tr(lang, "gui.inside.empty"),
        )

    # -- confirmation --------------------------------------------------------------------

    def confirm(
        self, volumes: Sequence[VolumePlan], recoverable_days: int | None
    ) -> ConfirmContent:
        """The confirmation dialog for the current selection (titles only, no rule ids)."""
        lang = self.lang
        chosen = self.selected_items()
        pool = self.selected_pool()
        labels = item_labels(chosen)
        n = len(chosen)
        # picked one by one = not bulk_ok (the plan's flag, not the display grade)
        review = sum(1 for i in chosen if not i.bulk_ok)
        lead = (
            tr(lang, "gui.confirm.lead_safe")
            if review == 0
            else tr(lang, "gui.confirm.lead_mixed", n=review)
        )
        drives = list(dict.fromkeys(i.drive for i in chosen))
        facts = [
            tr(lang, "gui.confirm.restore"),
            tr(lang, "gui.confirm.space", drives=_drive_list(drives)),
        ]
        if recoverable_days is not None:
            facts.append(tr(lang, "gui.confirm.storage_sense", days=recoverable_days))
        return ConfirmContent(
            window_title=tr(lang, "gui.confirm.window"),
            title=tr(lang, "gui.confirm.title_one" if n == 1 else "gui.confirm.title", n=n),
            lead=f"{lead} {tr(lang, 'gui.confirm.recheck')}",
            rows=tuple(
                ConfirmRow(
                    i.grade,
                    grade_label(i.grade, lang),
                    labels[i.id],
                    format_size(i.size),
                    clean(i.path),
                )
                for i in chosen
            ),
            freed=(tr(lang, "gui.confirm.freed"), format_size(self.selected_bytes)),
            bin_size=(tr(lang, "gui.confirm.bin_size"), format_size(sum(i.size for i in pool))),
            facts=tuple(facts),
            problems=tuple(p for p in (capacity_problem(v, lang) for v in volumes) if p),
            review_note=tr(lang, "gui.confirm.review", n=review) if review else "",
            big_batch=is_big_batch(pool),
            acknowledge=tr(lang, "gui.confirm.big_batch"),
            confirm_label=tr(lang, "gui.confirm.move"),
            cancel_label=tr(lang, "gui.cancel"),
        )

    def titles(self) -> dict[str, str]:
        """``handle -> label`` of the selection (outcome rows show names, not handles;
        same-titled items get their file or folder name)."""
        chosen = self.selected_items()
        labels = item_labels(chosen)
        out: dict[str, str] = {}
        for i in chosen:
            c = i.confirmed()
            if c is not None:
                out[c.handle] = labels[i.id]
        return out

    def freed_sizes(self) -> dict[str, int]:
        """``handle -> space freed when the Recycle Bin is emptied`` (the exclusive
        allocated size the confirmation and the bottom bar use)."""
        out: dict[str, int] = {}
        for i in self.selected_items():
            c = i.confirmed()
            if c is not None:
                out[c.handle] = i.size
        return out


def capacity_problem(vp: VolumePlan, lang: str) -> str:
    """A Recycle Bin capacity problem of one volume in plain words ("" when it fits)."""
    if vp.root is None:
        return tr(
            lang,
            "gui.confirm.capacity_refused",
            count=count_text(lang, vp.over_items),
            size=format_size(vp.over_bytes),
            reason=reason_label(lang, vp.reason.value if vp.reason else ""),
        )
    if vp.over_items:
        return tr(
            lang,
            "gui.confirm.capacity_over",
            drive=vp.root.rstrip("\\"),
            count=count_text(lang, vp.over_items),
            size=format_size(vp.over_bytes),
        )
    return ""


# --- moving ------------------------------------------------------------------------------------


def outcome_label(outcome: str, lang: str) -> str:
    """Localized outcome (``recycled`` -> "Moved")."""
    key = f"gui.outcome.{outcome}"
    return tr(lang, key) if key in MESSAGES["en"] else outcome.upper()


@dataclass(frozen=True, slots=True)
class OutcomeRow:
    outcome: str
    tone: str
    """``ok``, ``warn`` (not moved) or ``bad`` (alarm, check the Recycle Bin)."""
    label: str
    title: str
    path: str
    reason: str
    detail: str
    """Technical detail (tooltip)."""
    unfinished: bool = False
    """Did not finish and may have left its folder: check the Recycle Bin."""
    alarm: bool = False
    """A permanent delete was detected."""


@dataclass(frozen=True, slots=True)
class FinishView:
    title: str
    tiles: tuple[tuple[str, str], ...]
    lines: tuple[str, ...]


@dataclass(slots=True)
class ExecutionView:
    """The live progress and the result page of a move.

    Unfinished items (interrupted or timed out, target not known to be in place) are shown
    as "check the Recycle Bin", never as a permanent delete; only a detected permanent
    delete raises the alarm (the same order of checks as ``whereismygb clean``). Both are
    computed from the results received so far, so they are shown even when the move
    stopped with an error.
    """

    lang: str
    total: int
    titles: dict[str, str] = field(default_factory=dict)
    sizes: dict[str, int] = field(default_factory=dict)
    """``handle -> space freed when emptied`` (``ResultsModel.freed_sizes``): the moved
    tile uses the same measure as the confirmation's "expected to free"."""
    rows: list[OutcomeRow] = field(default_factory=list)
    results: list[ItemResult] = field(default_factory=list)
    excluded: list[Excluded] = field(default_factory=list)

    def _title(self, handle: str, path: str) -> str:
        if handle in self.titles:
            return self.titles[handle]
        name = clean(path).rstrip("\\/").replace("/", "\\").rsplit("\\", 1)[-1]
        return name or clean(path) or handle

    def add(self, r: ItemResult) -> OutcomeRow:
        unfinished = is_unfinished(r)
        alarm = is_alarm(r)
        reason = reason_label(self.lang, r.reason.value) if r.reason else ""
        if unfinished:
            check = tr(self.lang, "gui.result.check_bin")
            reason = f"{reason} · {check}" if reason else check
        ok = r.outcome is Outcome.RECYCLED
        row = OutcomeRow(
            outcome=r.outcome.value,
            tone="ok" if ok else ("bad" if alarm or unfinished else "warn"),
            label=outcome_label(r.outcome.value, self.lang),
            title=self._title(r.item.handle, r.item.path),
            path=clean(r.item.path),
            reason=reason,
            detail=clean(r.detail or r.recycle_path or ""),
            unfinished=unfinished,
            alarm=alarm,
        )
        self.results.append(r)
        self.rows.append(row)
        return row

    def add_excluded(self, e: Excluded) -> OutcomeRow:
        row = OutcomeRow(
            outcome="not_included",
            tone="warn",
            label=outcome_label("not_included", self.lang),
            title=self._title(e.handle, e.path or ""),
            path=clean(e.path or ""),
            reason=reason_label(self.lang, e.reason.value),
            detail=clean(e.detail or ""),
        )
        self.excluded.append(e)
        self.rows.append(row)
        return row

    @property
    def done(self) -> int:
        return len(self.rows)

    def progress_text(self) -> str:
        return tr(
            self.lang, "gui.execute.progress", done=min(self.done, self.total), total=self.total
        )

    @property
    def unfinished(self) -> bool:
        return any(is_unfinished(r) for r in self.results)

    @property
    def alarm(self) -> bool:
        return any(is_alarm(r) for r in self.results)

    @property
    def recycled(self) -> list[ItemResult]:
        return [r for r in self.results if r.outcome is Outcome.RECYCLED]

    def banners(self) -> list[Banner]:
        out: list[Banner] = []
        if self.alarm:
            out.append(Banner("error", tr(self.lang, "gui.result.alarm")))
        if self.unfinished:
            out.append(Banner("error", tr(self.lang, "gui.result.unfinished")))
        return out

    def finish(self, report: MoveReport | None) -> FinishView:
        """The result page. Without a report, or with a report carrying an error, the
        page says "Not finished". "Not moved" is every confirmed item that was not moved,
        also the ones nothing was reported for (the lock was busy, the run was refused,
        the executor stopped in the middle of a scan)."""
        lang = self.lang
        moved = self.recycled
        moved_bytes = sum(self.sizes.get(r.item.handle, r.item.size) for r in moved)
        not_moved = max(0, self.total - len(moved), self.done - len(moved))
        unreported = max(0, self.total - self.done)
        if report is None or report.error is not None:
            title = tr(lang, "gui.result.not_completed")
        elif not moved:
            title = tr(lang, "gui.result.none")
        elif not_moved:
            title = tr(lang, "gui.result.partial")
        else:
            title = tr(lang, "gui.result.done")
        tiles = [
            (
                tr(lang, "gui.result.moved"),
                f"{count_text(lang, len(moved))} · "
                f"{tr(lang, 'gui.result.freed', size=format_size(moved_bytes))}",
            ),
            (tr(lang, "gui.result.not_moved"), count_text(lang, not_moved)),
        ]
        lines: list[str] = []
        if moved:
            lines.append(tr(lang, "gui.result.restore"))
            lines.append(tr(lang, "gui.result.space"))
        if not_moved > unreported:
            lines.append(tr(lang, "gui.result.see_reasons"))
        if unreported:
            lines.append(tr(lang, "gui.result.unreported", n=unreported))
        return FinishView(title, tuple(tiles), tuple(lines))


# --- history and diagnostics ---------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HistoryRow:
    when: str
    outcome: str
    tone: str
    size: str
    path: str
    bin_path: str
    in_bin: str


def history_rows(history: History, lang: str) -> list[HistoryRow]:
    rows: list[HistoryRow] = []
    for e in history.entries:
        outcome = outcome_label(e.outcome, lang)
        if e.reason:
            outcome += f" · {reason_label(lang, e.reason)}"
        in_bin = "-" if e.in_bin is None else tr(lang, "yes" if e.in_bin else "no")
        tone = (
            "ok"
            if e.outcome == "recycled"
            else (
                "bad"
                if e.outcome in ("permanent", "interrupted", "timeout", "orphaned")
                else "warn"
            )
        )
        rows.append(
            HistoryRow(
                when=time.strftime("%Y-%m-%d %H:%M", time.localtime(e.time)),
                outcome=outcome,
                tone=tone,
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


_STATUS_TONES = {Status.OK: "ok", Status.WARN: "warn", Status.FAIL: "bad", Status.INFO: "info"}


@dataclass(frozen=True, slots=True)
class CheckRow:
    status: str
    tone: str
    title: str
    value: str
    hint: str


def check_title(check_id: str, title: str, lang: str) -> str:
    """A plain title for the window (``gui.doctor.<id>``) instead of the CLI's technical
    one (``LongPathsEnabled``, ``VC++ runtime``); the CLI keeps its own."""
    key = f"gui.doctor.{check_id}"
    return tr(lang, key) if key in MESSAGES["en"] else clean(title)


def diagnostics_rows(report: DoctorReport, lang: str) -> list[tuple[str, list[CheckRow]]]:
    """``[(section title, [CheckRow, ...]), ...]`` in doctor order."""
    out: list[tuple[str, list[CheckRow]]] = []
    for section in SECTIONS:
        checks = [c for c in report.checks if c.section == section]
        if not checks:
            continue
        out.append(
            (
                tr(lang, f"doctor_section.{section}"),
                [
                    CheckRow(
                        tr(lang, f"gui.status.{c.status.value}"),
                        _STATUS_TONES[c.status],
                        check_title(c.id, c.title, lang),
                        clean(c.value),
                        clean(c.hint),
                    )
                    for c in checks
                ],
            )
        )
    return out


def diagnostics_summary(report: DoctorReport, lang: str) -> str:
    c = report.counts()
    return tr(lang, "gui.about.summary", ok=c["ok"], warn=c["warn"], fail=c["fail"], info=c["info"])
