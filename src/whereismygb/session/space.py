r"""The space view: where the space of one or more scanned drives went (ADR-0011).

UI-neutral (no Qt, no printing). From completed scans (typically one per drive root) it
builds a list of the biggest items, largest first, each with a stable id, its drive, a
friendly title and the explanation texts of :mod:`.explain`, a display grade (SAFE /
CHECK / DANGER), whether WhereIsMyGB can move it and whether it is pre-selected.

**Single source of truth.** Grades are a display mapping of the stored verdict. An item
is *movable* only when its finding is in the scan's ``whereismygb clean`` pool (the unfiltered
``trash.service.build_plan``), and *pre-selected* only when it is in that plan's initial
selection (``default_selected`` and ``bulk_ok``); a movable item also carries the plan's
``bulk_ok`` and pool ``Item`` (``SpaceItem.bulk_ok``, ``SpaceItem.pool_item``: what a bulk
selection may add, and the Recycle Bin size). Nothing here can make an item selectable;
moving still goes through ``session.clean`` (``open_confirmed`` /
:meth:`~whereismygb.session.clean.CleanSession.run_confirmed`) and ``trash.service``,
with :meth:`SpaceItem.confirmed` as the hand-over.

**What is listed** (per scan):

* every finding the plan pool holds or the engine marked selectable (whatever its size:
  a selection must be able to reach it);
* every other rule, unmatched and protected finding of at least ``list_min_bytes``;
* structural findings of at least ``list_min_bytes`` that are system areas (``Windows``,
  ``Program Files*``, ``ProgramData`` at a drive root). Structural *containers* (the drive
  root, ``Users``, profiles, ``AppData``, known user folders, sync-root tops) are not
  items; what is inside them is;
* *unexplained folders*: the deepest folders of at least ``list_min_bytes`` that no
  finding explains (not a finding, not inside a rule / unmatched / protected folder
  finding or ``Windows`` / ``Program Files``, no finding anywhere below them) and that
  have no such folder below them: the same cut the engine makes for its 1 GiB unmatched
  residue (``rules.engine.UNMATCHED_MIN_ALLOC``), at the listing floor. Display only:
  graded CHECK, sub-category ``unknown``, never movable or pre-selected (only the
  engine's own unmatched findings can be moved). At most ``max_folders`` per scan;
* the largest files of at least ``list_min_bytes`` that no finding covers (not a file
  finding themselves, not inside a rule, unmatched or protected folder finding, nor inside
  ``Windows`` / ``Program Files``, whose whole subtree is protected). Graded CHECK,
  sub-category ``unknown``, never movable. At most ``max_files`` per scan; the cap applies
  after the covered files are left out.

``list_min_bytes`` defaults to :data:`LIST_MIN_BYTES` = 100 MiB (100 x 1024 x 1024 bytes,
the 1024-based units WhereIsMyGB shows everywhere, DESIGN §4.4). It is the owner's
threshold for "worth explaining": a later advisory labeller reuses this constant for the
``unknown`` items it may describe. Both caps are reported, never silent: a drive's
``unlisted_folders`` / ``unlisted_files`` count what the caps left out, with a
``not_listed`` :class:`SpaceNotice` ("N more items not listed"). The CLI is unchanged
(the engine's verdicts and floors are not touched).

**Sizes and the no-double-count rule.** ``size`` is the exclusive allocated size of the
item (the finding's ``reclaim_alloc``; a file's allocation, 0 when hard-linked): for a
movable item it is exactly what moving it frees. Items can nest (a game folder holding a
protected key file, ``Windows`` holding the update cache). Each item's ``own_size`` is its
``size`` minus the ``size`` of its *nearest listed descendants* (``parent_id`` links an
item to its nearest listed ancestor in the same scan). Every total (per grade, per drive)
sums ``own_size``, so each byte is counted once, under the innermost listed item that
holds it. Movable items never contain another listed item (a ``trash`` target swallows
everything below it), so their ``own_size`` equals their ``size``, and the movable and
pre-selected totals sum ``size``. A drive's ``other_bytes`` is what no listed item holds.

Drill-down ("what's inside"): :func:`inside` lists the biggest direct child folders
(``store.queries.subtree_dirs``, one level) and the largest files of a folder (its own
files plus the files of at least ``LIST_MIN_BYTES`` anywhere below it, read from the
partial index ``file_big``).

Sub-category: every item carries ``subcategory`` (``session.explain.KINDS``, label
``space.kind.*`` with the launcher for games: ``게임 (Steam)``) and its
``subcategory_source``: rule first (``rule``), else the structural / protected category
(``protected``), else ``unknown`` (``none``). ``none`` items of at least
``LIST_MIN_BYTES`` may get an AI display label through ``session.advisory`` (ADR-0014).
Display only, like the grade.

Display exception (owner decision): an item whose primary rule is an explain-only
launcher game rule (``game.steam``...) is graded CHECK wherever it is, also inside
``Program Files`` where its verdict is protected / never. Nothing else changes: it is
never movable or pre-selected, and nesting is as usual (the game is subtracted from the
``Program Files`` item that holds it).
"""

from __future__ import annotations

import sqlite3
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from whereismygb.core import paths
from whereismygb.core.models import (
    FileFlags,
    FindingAction,
    FindingSource,
    ScanRow,
    ScanStatus,
)
from whereismygb.locales import tr
from whereismygb.platform import processes as _processes
from whereismygb.rules import keys
from whereismygb.rules.model import Rule, Target
from whereismygb.session.clean import Confirmed
from whereismygb.session.explain import (
    SUBTREE_CATEGORIES,
    Explanation,
    Grade,
    Subcategory,
    block_text,
    category_of,
    display_grade,
    explain_file,
    explain_finding,
    explain_folder,
    grade_for,
    is_launcher_game,
    strictest_grade,
    subcategory_of,
    unknown_subcategory,
)
from whereismygb.session.plan import ANY_AGE_S, reason_text
from whereismygb.store import queries
from whereismygb.store.queries import FindingRow
from whereismygb.store.schema import BIG_FILE_MIN, open_scan_db
from whereismygb.trash.model import Item
from whereismygb.trash.service import (
    CleanRefusedError,
    CleanRequest,
    Excluded,
    Plan,
    PoolItem,
    build_plan,
)

__all__ = [
    "GROUP_BELOW_BYTES",
    "LIST_MIN_BYTES",
    "MAX_FILES",
    "MAX_FOLDERS",
    "DriveSpace",
    "Inside",
    "InsideEntry",
    "SpaceItem",
    "SpaceNotice",
    "SpaceRow",
    "SpaceView",
    "build_space",
    "inside",
    "load_inside",
    "load_space",
]

_MIB = 1024 * 1024
#: The listing floor (100 MiB): non-movable findings, unexplained folders and loose files
#: smaller than this are not listed (module docstring). The partial index ``file_big`` of
#: scan.db has the same bound, so the loose-file query never reads the whole file table.
LIST_MIN_BYTES = BIG_FILE_MIN
#: At most this many loose files per scan (after covered files are left out).
MAX_FILES = 500
#: At most this many unexplained folders per scan.
MAX_FOLDERS = 500
#: :meth:`SpaceView.rows` folds rule items of one rule smaller than this into one row.
GROUP_BELOW_BYTES = 64 * _MIB
_GRADES = tuple(Grade)


@dataclass(frozen=True, slots=True)
class SpaceItem:
    """One listed item (see module docstring)."""

    id: str
    """``<scan_uid>:<finding id>`` for a finding, ``<scan_uid>:file:<path key>`` for a
    loose file. Stable for the scan."""
    scan_uid: str
    drive: str
    """``"C:"`` (the scan root's drive; the scan root itself when it has no letter)."""
    path: str
    path_key: str
    target_kind: str
    """``"dir"`` or ``"file"``."""
    size: int
    own_size: int
    grade: Grade
    source: str
    """The finding's source, or ``"file"`` for a loose file."""
    risk: str | None
    rule_ids: tuple[str, ...]
    finding_id: int | None
    movable: bool
    """In the scan's clean pool: it can be checked and moved."""
    preselected: bool
    """In the plan's initial selection (``default_selected`` and ``bulk_ok``)."""
    block_code: str | None
    """Why a finding that could be moved is not movable now (plan exclusion reason or
    engine ``block_reason``); None when movable or never movable by nature."""
    explanation: Explanation
    subcategory: str = "unknown"
    """Machine-readable sub-category within the grade (``session.explain.KINDS``: game,
    browser_cache, dev_build, windows, system_file...; ``unknown`` for unexplained items)."""
    subcategory_label: str = ""
    """Localized, e.g. ``게임 (Steam)``; shown as ``확인 필요 · 게임 (Steam)``."""
    subcategory_source: str = "none"
    """``rule``, ``protected`` or ``none`` (``session.explain.SUBCATEGORY_SOURCES``)."""
    advisory_label: str | None = None
    """The advisory labeller's display label of a ``none`` item (``AI 추정 · <label>``,
    template text only; set by ``session.advisory.apply_advisory``). Display only: it
    never changes the grade, ``movable``, ``preselected`` or ``bulk_ok``."""
    advisory_description: str | None = None
    """The labeller's description: the label's ko/en template, plus the model's short
    reason when it gave one. Never shown in the confirm / move dialog."""
    advisory_code: str | None = None
    """The machine-readable label (``llm.contract.Label``) behind ``advisory_label``."""
    bulk_ok: bool = False
    """The plan lets a bulk selection add it (``Choice.bulk_ok``: SAFE / LIKELY SAFE pool
    items). Always False when not movable; a REVIEW item is only ever checked by hand."""
    pool_item: Item | None = field(default=None, compare=False, repr=False)
    """The plan's pool ``Item`` of a movable item (sizes for the Recycle Bin and the
    capacity preview); None when not movable. Moving still re-plans from :meth:`confirmed`."""
    parent_id: str | None = None
    """The nearest listed ancestor in the same scan."""
    group: str | None = None
    """Rows key (see :meth:`SpaceView.rows`)."""
    group_title: str | None = None

    @property
    def title(self) -> str:
        return self.explanation.title

    @property
    def description(self) -> str:
        return self.explanation.description

    def confirmed(self) -> Confirmed | None:
        """The ``session.clean`` hand-over for a checked item (None when not movable)."""
        if not self.movable or self.finding_id is None:
            return None
        return Confirmed(self.scan_uid, self.finding_id, self.path_key, self.path)


@dataclass(frozen=True, slots=True)
class SpaceRow:
    """A display row: one item, or a group of items of one rule (``title`` counts them)."""

    key: str
    title: str
    grade: Grade
    size: int
    """Sum of the items' ``size`` (they are disjoint siblings)."""
    items: tuple[SpaceItem, ...]

    @property
    def movable(self) -> tuple[SpaceItem, ...]:
        return tuple(i for i in self.items if i.movable)

    @property
    def preselected(self) -> tuple[SpaceItem, ...]:
        return tuple(i for i in self.items if i.preselected)


@dataclass(frozen=True, slots=True)
class DriveSpace:
    """Per-scan summary (one per drive in the drive flow)."""

    scan: ScanRow
    drive: str
    is_drive_root: bool
    scanned_bytes: int
    """Exclusive allocated size of the scan root."""
    by_grade: Mapping[Grade, int]
    """Sum of ``own_size`` per grade (no double count)."""
    other_bytes: int
    """Scanned bytes no listed item holds."""
    movable_bytes: int
    preselected_bytes: int
    denied_dirs: int
    excluded_dirs: int
    unlisted_folders: int = 0
    """Unexplained folders above the floor left out by ``max_folders``."""
    unlisted_files: int = 0
    """Uncovered files above the floor left out by ``max_files``."""


@dataclass(frozen=True, slots=True)
class SpaceNotice:
    scan_uid: str
    code: str
    """``scan_not_found``, ``not_completed``, ``nested_scan``, ``not_listed`` (a cap left
    items out) or a ``CleanRefusedError`` code."""
    message: str


@dataclass(frozen=True, slots=True)
class SpaceView:
    items: tuple[SpaceItem, ...]
    """Largest ``size`` first."""
    drives: tuple[DriveSpace, ...]
    notices: tuple[SpaceNotice, ...] = ()
    _by_id: dict[str, SpaceItem] = field(default_factory=dict, repr=False, compare=False)

    def item(self, item_id: str) -> SpaceItem | None:
        if not self._by_id:
            self._by_id.update((i.id, i) for i in self.items)
        return self._by_id.get(item_id)

    @property
    def by_grade(self) -> dict[Grade, int]:
        out = dict.fromkeys(_GRADES, 0)
        for d in self.drives:
            for g, n in d.by_grade.items():
                out[g] += n
        return out

    @property
    def movable_bytes(self) -> int:
        return sum(d.movable_bytes for d in self.drives)

    @property
    def preselected_bytes(self) -> int:
        return sum(d.preselected_bytes for d in self.drives)

    def preselected(self) -> list[SpaceItem]:
        return [i for i in self.items if i.preselected]

    def rows(self) -> list[SpaceRow]:
        """Display rows, largest first: items sharing a ``group`` (the children of one
        ``target: contents`` folder such as ``%TEMP%``, or the small items of one rule)
        become one row with the strictest grade of its members; every other item is its
        own row."""
        grouped: dict[str, list[SpaceItem]] = defaultdict(list)
        rows: list[SpaceRow] = []
        for it in self.items:
            if it.group is None:
                rows.append(SpaceRow(it.id, it.title, it.grade, it.size, (it,)))
            else:
                grouped[it.group].append(it)
        for key, members in grouped.items():
            first = members[0]
            if len(members) == 1:
                rows.append(SpaceRow(first.id, first.title, first.grade, first.size, (first,)))
                continue
            rows.append(
                SpaceRow(
                    key,
                    first.group_title or first.title,
                    strictest_grade(m.grade for m in members),
                    sum(m.size for m in members),
                    tuple(members),
                )
            )
        rows.sort(key=lambda r: (-r.size, r.key))
        return rows


# --- building --------------------------------------------------------------------------------


def _drive_of(scan: ScanRow) -> str:
    root = scan.root
    if len(root) >= 2 and root[1] == ":" and root[0].isalpha():
        return root[0].upper() + ":"
    return root


@dataclass(slots=True)
class _Draft:
    id: str
    path: str
    key: str
    target_kind: str
    size: int
    grade: Grade
    source: str
    risk: str | None
    rule_ids: tuple[str, ...]
    finding_id: int | None
    movable: bool
    preselected: bool
    block_code: str | None
    explanation: Explanation
    subcategory: Subcategory | None = None
    pool: PoolItem | None = None
    group: str | None = None
    group_title: str | None = None
    parent: str | None = None


def _pool(plan: Plan) -> dict[int, PoolItem]:
    return {p.choice.finding_id: p for g in plan.groups for p in g.items}


def _exclusions(plan: Plan) -> dict[int, Excluded]:
    out: dict[int, Excluded] = {}
    prefix = plan.scan.scan_uid[:6] + ":"
    for e in plan.excluded:
        if e.handle.startswith(prefix):
            try:
                out[int(e.handle[len(prefix) :])] = e
            except ValueError:
                continue
    return out


def _covers_subtree(f: FindingRow, key: str) -> bool:
    """Files below this folder finding belong to it (not listed as loose files)."""
    if f.target_kind != "dir":
        return False
    if f.source == FindingSource.STRUCTURAL:
        return category_of(f, key) in SUBTREE_CATEGORIES
    return True


def _group_for(
    f: FindingRow, key: str, rule: Rule | None, scan_uid: str, size: int, lang: str
) -> tuple[str | None, str | None]:
    if rule is None or f.source != FindingSource.RULE:
        return None, None
    name = rule.name.get(lang)
    if rule.target is Target.CONTENTS:
        parent = keys.parent_key(key) or key
        return f"{scan_uid}:{rule.id}:{parent}", name
    if size < GROUP_BELOW_BYTES:
        grade = grade_for(f.source, f.risk).value
        return f"{scan_uid}:{rule.id}:small:{grade}", name
    return None, None


def _scan_items(
    conn: sqlite3.Connection,
    scan: ScanRow,
    plan: Plan,
    *,
    rules: Mapping[str, Rule],
    lang: str,
    list_min_bytes: int,
    max_files: int,
    max_folders: int,
) -> tuple[list[_Draft], int, int, int]:
    uid = scan.scan_uid
    pool = _pool(plan)
    exclusions = _exclusions(plan)
    findings = queries.findings(conn, scan.id)
    drafts: list[_Draft] = []
    covering: set[str] = set()
    file_targets: set[str] = set()
    finding_keys: set[str] = set()
    dirty: set[str] = set()  # folders with a finding strictly below them
    for f in findings:
        pooled = pool.get(f.id)
        it = pooled.item if pooled is not None else None
        key = it.target.path_key if it is not None else paths.key_from_canonical(f.path)
        finding_keys.add(key)
        dirty.update(keys.ancestor_keys(key))
        if f.target_kind == "file":
            file_targets.add(key)
        elif _covers_subtree(f, key):
            covering.add(key)
        if f.source == FindingSource.STRUCTURAL and category_of(f, key) is None:
            continue  # a container: what is inside it is listed instead
        # A launcher game is shown as CHECK (display_grade) but never moves: it is never
        # in the pool (explain-only), and this keeps it so even if that changed.
        movable = it is not None and not is_launcher_game(f, rules)
        if not (movable or f.selectable or f.reclaim_alloc >= list_min_bytes):
            continue
        block_code: str | None = None
        block: str | None = None
        excl = exclusions.get(f.id)
        if not movable and excl is not None:
            block_code = excl.reason.value
            block = reason_text(lang, excl.reason.value, excl.detail)
        elif not movable and f.action == FindingAction.TRASH and f.block_reason:
            # A trash finding the engine blocked (structural and protected findings are
            # explain_only, so this is a rule or unmatched item).
            block_code = f.block_reason
            block = block_text(f.block_reason, lang)
        rule = rules.get(f.rule_ids[0]) if f.rule_ids else None
        group, group_title = _group_for(f, key, rule, uid, f.reclaim_alloc, lang)
        drafts.append(
            _Draft(
                id=f"{uid}:{f.id}",
                path=f.path,
                key=key,
                target_kind=f.target_kind,
                size=f.reclaim_alloc,
                grade=display_grade(f, rules),
                source=f.source,
                risk=f.risk,
                rule_ids=f.rule_ids,
                finding_id=f.id,
                movable=movable,
                preselected=movable and f.id in plan.initial,
                block_code=block_code,
                explanation=explain_finding(
                    f, key=key, rules=rules, lang=lang, movable=movable, block=block
                ),
                subcategory=subcategory_of(f, key, rules, lang),
                pool=pooled if movable else None,
                group=group,
                group_title=group_title,
            )
        )
    folders, unlisted_folders = _unexplained_folders(
        conn, scan, list_min_bytes, max_folders, finding_keys, covering, dirty
    )
    for d in folders:
        drafts.append(
            _Draft(
                id=f"{uid}:dir:{d.key}",
                path=d.path,
                key=d.key,
                target_kind="dir",
                size=d.size,
                grade=Grade.CHECK,
                source="folder",
                risk=None,
                rule_ids=(),
                finding_id=None,
                movable=False,
                preselected=False,
                block_code=None,
                explanation=explain_folder(d.path, lang),
            )
        )
    loose, unlisted_files = _loose_files(
        conn, scan.id, list_min_bytes, max_files, file_targets, covering
    )
    for lf, key in loose:
        drafts.append(
            _Draft(
                id=f"{uid}:file:{key}",
                path=lf.path,
                key=key,
                target_kind="file",
                size=lf.alloc_est,
                grade=Grade.CHECK,
                source="file",
                risk=None,
                rule_ids=(),
                finding_id=None,
                movable=False,
                preselected=False,
                block_code=None,
                explanation=explain_file(lf.path, lang),
            )
        )
    root = queries.root_dir(conn, scan.id)  # a completed scan always has its root row
    return drafts, max(0, root.alloc - root.shared_alloc), unlisted_folders, unlisted_files


#: Rows fetched per page while looking for loose files.
_FILE_PAGE = 500


def _loose_files(
    conn: sqlite3.Connection,
    scan_id: int,
    min_alloc: int,
    limit: int,
    file_targets: set[str],
    covering: set[str],
) -> tuple[list[tuple[queries.LargeFile, str]], int]:
    """The ``limit`` largest files of at least ``min_alloc`` bytes that no finding covers,
    and how many more uncovered ones there are. Pages through ``large_files`` (largest
    first, partial index ``file_big``), so covered big files (a game's archives, a VM
    disk) never crowd out the rest; the work is bounded by the number of files above the
    floor, not by the size of the scan."""
    out: list[tuple[queries.LargeFile, str]] = []
    more = 0
    offset = 0
    while True:
        page = queries.large_files(
            conn, scan_id, min_alloc=min_alloc, limit=_FILE_PAGE, offset=offset
        )
        for lf in page:
            if lf.flags & (FileFlags.HARDLINKED | FileFlags.CLOUD):
                continue
            key = paths.key_from_canonical(lf.path)
            if key in file_targets or any(a in covering for a in keys.ancestor_keys(key)):
                continue
            if len(out) < limit:
                out.append((lf, key))
            else:
                more += 1
        if len(page) < _FILE_PAGE:
            return out, more
        offset += _FILE_PAGE


@dataclass(frozen=True, slots=True)
class _Folder:
    path: str
    key: str
    size: int


def _unexplained_folders(
    conn: sqlite3.Connection,
    scan: ScanRow,
    min_alloc: int,
    limit: int,
    finding_keys: set[str],
    covering: set[str],
    dirty: set[str],
) -> tuple[list[_Folder], int]:
    """The deepest unexplained folders of at least ``min_alloc`` bytes, largest first (at
    most ``limit``), and how many more there are (see the module docstring). One pass over
    the folders above the floor (``queries.dirs_at_least``), no recursion."""
    eligible: dict[str, _Folder] = {}
    for d in queries.dirs_at_least(conn, scan.id, min_alloc):
        key = paths.key_from_canonical(d.path)
        if key == scan.root_key or key in finding_keys or key in dirty:
            continue
        if any(a in covering for a in keys.ancestor_keys(key)):
            continue
        eligible[key] = _Folder(d.path, key, max(0, d.alloc - d.shared_alloc))
    parents = {keys.parent_key(k) for k in eligible}
    leaves = sorted(
        (f for k, f in eligible.items() if k not in parents), key=lambda f: (-f.size, f.key)
    )
    return leaves[:limit], max(0, len(leaves) - limit)


def _nest(drafts: list[_Draft]) -> dict[str, int]:
    """Set each draft's nearest listed ancestor; return ``own_size`` by id."""
    dir_items = {d.key: d for d in drafts if d.target_kind == "dir"}
    child_sizes: dict[str, int] = defaultdict(int)
    for d in drafts:
        for anc in keys.ancestor_keys(d.key):
            host = dir_items.get(anc)
            if host is not None:
                d.parent = host.id
                child_sizes[host.id] += d.size
                break
    return {d.id: max(0, d.size - child_sizes.get(d.id, 0)) for d in drafts}


def build_space(
    conn: sqlite3.Connection,
    scans: Sequence[tuple[ScanRow, Plan]],
    *,
    rules: Mapping[str, Rule],
    lang: str,
    list_min_bytes: int = LIST_MIN_BYTES,
    max_files: int = MAX_FILES,
    max_folders: int = MAX_FOLDERS,
    notices: Iterable[SpaceNotice] = (),
) -> SpaceView:
    """The space view of ``scans`` (each with its clean plan) from a read-only
    ``scan.db`` connection. Pure apart from reading ``conn``."""
    items: list[SpaceItem] = []
    drives: list[DriveSpace] = []
    all_notices = list(notices)
    for scan, plan in scans:
        drafts, scanned, unlisted_folders, unlisted_files = _scan_items(
            conn,
            scan,
            plan,
            rules=rules,
            lang=lang,
            list_min_bytes=list_min_bytes,
            max_files=max_files,
            max_folders=max_folders,
        )
        own = _nest(drafts)
        drive = _drive_of(scan)
        by_grade = dict.fromkeys(_GRADES, 0)
        for d in drafts:
            by_grade[d.grade] += own[d.id]
            sub = d.subcategory or unknown_subcategory(lang)
            items.append(
                SpaceItem(
                    id=d.id,
                    scan_uid=scan.scan_uid,
                    drive=drive,
                    path=d.path,
                    path_key=d.key,
                    target_kind=d.target_kind,
                    size=d.size,
                    own_size=own[d.id],
                    grade=d.grade,
                    source=d.source,
                    risk=d.risk,
                    rule_ids=d.rule_ids,
                    finding_id=d.finding_id,
                    movable=d.movable,
                    preselected=d.preselected,
                    block_code=d.block_code,
                    explanation=d.explanation,
                    subcategory=sub.key,
                    subcategory_label=sub.label,
                    subcategory_source=sub.source,
                    bulk_ok=d.pool is not None and d.pool.choice.bulk_ok,
                    pool_item=d.pool.item if d.pool is not None else None,
                    parent_id=d.parent,
                    group=d.group,
                    group_title=d.group_title,
                )
            )
        denied, excluded = queries.dir_flag_counts(conn, scan.id)
        drives.append(
            DriveSpace(
                scan=scan,
                drive=drive,
                is_drive_root=keys.is_drive_root_key(scan.root_key),
                scanned_bytes=scanned,
                by_grade=by_grade,
                other_bytes=max(0, scanned - sum(own.values())),
                movable_bytes=sum(d.size for d in drafts if d.movable),
                preselected_bytes=sum(d.size for d in drafts if d.preselected),
                denied_dirs=denied,
                excluded_dirs=excluded,
                unlisted_folders=unlisted_folders,
                unlisted_files=unlisted_files,
            )
        )
        if unlisted_folders or unlisted_files:
            n = unlisted_folders + unlisted_files
            all_notices.append(
                SpaceNotice(scan.scan_uid, "not_listed", tr(lang, "space.notice.not_listed", n=n))
            )
    items.sort(key=lambda i: (-i.size, i.drive, i.path_key))
    return SpaceView(tuple(items), tuple(drives), tuple(all_notices))


def load_space(
    db_path: Path,
    scan_uids: Sequence[str],
    *,
    rules: Mapping[str, Rule],
    lang: str,
    processes: Callable[[], Counter[str]] = _processes.running_executables,
    max_scan_age_s: int = ANY_AGE_S,
    now: float | None = None,
    list_min_bytes: int = LIST_MIN_BYTES,
    max_files: int = MAX_FILES,
    max_folders: int = MAX_FOLDERS,
) -> SpaceView:
    """Open ``scan.db`` read-only, build each scan's clean plan (``build_plan`` without
    filters, like the results page and ``report --plan``: ``max_scan_age_s`` defaults to
    any age; the move itself re-checks the 24-hour gate) and return the space view.

    Scans that are gone, not completed or no longer current are skipped with a
    :class:`SpaceNotice` instead of failing the whole view. Overlapping scans are counted
    once: a scan whose root lies inside another listed scan's root (a folder scan of a
    profile next to a scan of its drive) is dropped in favour of the outer one, with a
    ``nested_scan`` notice. Holds no lock.
    """
    conn = open_scan_db(db_path, readonly=True)
    try:
        planned: list[tuple[ScanRow, Plan]] = []
        notices: list[SpaceNotice] = []
        for uid in dict.fromkeys(scan_uids):
            row = queries.scan_by_uid(conn, uid)
            if row is None:
                notices.append(SpaceNotice(uid, "scan_not_found", uid[:6]))
                continue
            if row.status is not ScanStatus.COMPLETED:
                notices.append(SpaceNotice(uid, "not_completed", row.status.value))
                continue
            try:
                plan = build_plan(
                    conn,
                    CleanRequest(max_scan_age_s=max_scan_age_s),
                    rules=rules,
                    processes=processes,
                    now=now,
                    scan=row,
                )
            except CleanRefusedError as exc:
                notices.append(SpaceNotice(uid, exc.code, exc.message))
                continue
            planned.append((row, plan))
        planned, nested = _drop_nested(planned, lang)
        notices.extend(nested)
        return build_space(
            conn,
            planned,
            rules=rules,
            lang=lang,
            list_min_bytes=list_min_bytes,
            max_files=max_files,
            max_folders=max_folders,
            notices=notices,
        )
    finally:
        conn.close()


def _drop_nested(
    planned: list[tuple[ScanRow, Plan]], lang: str
) -> tuple[list[tuple[ScanRow, Plan]], list[SpaceNotice]]:
    """Keep the outermost of overlapping scans (see :func:`load_space`)."""
    kept: list[tuple[ScanRow, Plan]] = []
    notices: list[SpaceNotice] = []
    for row, plan in planned:
        outer = next(
            (
                o
                for o, _ in planned
                if o.scan_uid != row.scan_uid
                and paths.is_same_or_ancestor(o.root_key, row.root_key)
                and (o.root_key != row.root_key or o.scan_uid < row.scan_uid)
            ),
            None,
        )
        if outer is None:
            kept.append((row, plan))
        else:
            message = tr(lang, "space.notice.nested_scan", outer=outer.root)
            notices.append(SpaceNotice(row.scan_uid, "nested_scan", message))
    return kept, notices


# --- drill-down --------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class InsideEntry:
    path: str
    name: str
    is_dir: bool
    size: int
    """Exclusive allocated bytes (a folder: its whole subtree)."""
    files: int
    """Files in the subtree (1 for a file)."""
    item_id: str | None = None
    """The listed :class:`SpaceItem` at this path, if any."""


@dataclass(frozen=True, slots=True)
class Inside:
    path: str
    size: int
    folders: tuple[InsideEntry, ...]
    """Biggest direct child folders."""
    files: tuple[InsideEntry, ...]
    """The largest files directly in the folder plus files of at least ``LIST_MIN_BYTES``
    anywhere below it, largest first (``name`` is relative to the folder)."""


def _relative(base: str, path: str) -> str:
    if path.casefold().startswith(base.casefold()):
        return path[len(base) :].lstrip("\\/") or path
    return path


def inside(
    conn: sqlite3.Connection,
    scan: ScanRow,
    path: str,
    *,
    limit: int = 20,
    view: SpaceView | None = None,
) -> Inside | None:
    """What is inside the folder ``path`` of ``scan`` (None when the scan has no such
    folder). ``view`` annotates entries that are listed items.

    Bounded work, also for the Windows folder: the child folders come from their stored
    aggregates (one level, index ``dir_parent``), the files from the folder's own rows
    (index ``file_dir``) and the partial index ``file_big``; nothing walks the subtree."""
    d = queries.find_dir(conn, scan.id, paths.key_from_canonical(path))
    if d is None:
        return None
    ids: dict[str, str] = {}
    if view is not None:
        ids = {i.path_key: i.id for i in view.items if i.scan_uid == scan.scan_uid}
    folders = [
        InsideEntry(
            path=c.path,
            name=_relative(d.path, c.path),
            is_dir=True,
            size=max(0, c.alloc - c.shared_alloc),
            files=c.files,
            item_id=ids.get(paths.key_from_canonical(c.path)),
        )
        for _depth, c in queries.subtree_dirs(conn, d.id, max_depth=1)[:limit]
    ]
    found = {f.id: f for f in queries.direct_files(conn, d.id, limit=limit)}
    for f in queries.large_files_under(
        conn, scan.id, paths.key_from_canonical(d.path), min_alloc=LIST_MIN_BYTES, limit=limit
    ):
        found.setdefault(f.id, f)
    ranked = sorted(found.values(), key=lambda f: (-f.alloc_est, -f.size, f.id))[:limit]
    files = [
        InsideEntry(
            path=f.path,
            name=_relative(d.path, f.path),
            is_dir=False,
            size=0 if f.flags & FileFlags.HARDLINKED else f.alloc_est,
            files=1,
            item_id=ids.get(paths.key_from_canonical(f.path)),
        )
        for f in ranked
    ]
    return Inside(d.path, max(0, d.alloc - d.shared_alloc), tuple(folders), tuple(files))


def load_inside(
    db_path: Path,
    scan_uid: str,
    path: str,
    *,
    limit: int = 20,
    view: SpaceView | None = None,
) -> Inside | None:
    """:func:`inside` on a read-only ``scan.db`` (None when the scan or folder is gone)."""
    conn = open_scan_db(db_path, readonly=True)
    try:
        scan = queries.scan_by_uid(conn, scan_uid)
        if scan is None:
            return None
        return inside(conn, scan, path, limit=limit, view=view)
    finally:
        conn.close()
