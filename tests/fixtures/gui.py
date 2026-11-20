r"""A synthetic space view, drives and a fake backend for the GUI tests (no scan, no Qt).

:func:`space_data` builds a ``SpaceData`` over two scans (``C:`` and ``D:``) whose items
cover every case the results page must handle, largest first:

* ``D:`` a Steam game (CHECK, explain-only: locked, with a launcher note);
* ``C:\Windows`` (DANGER, structural, Disk Cleanup guidance; locked);
* ``C:`` the hibernation file (DANGER, a ``powercfg /h off`` command to copy; locked);
* ``C:`` a big folder no rule explains (CHECK, unknown; locked);
* ``C:`` an old ``venv`` (CHECK, review: movable, not ``bulk_ok``);
* ``C:`` ``node_modules`` (SAFE, likely safe: movable, ``bulk_ok``, not pre-selected);
* ``C:`` two ``%TEMP%`` children in one row (SAFE, pre-selected);
* ``C:`` the Chrome cache (SAFE, pre-selected);
* ``C:`` two small REVIEW items of one rule in one row (CHECK, movable, not ``bulk_ok``);
* ``D:`` an item in a sync folder (CHECK, excluded ``sync_root``: locked, never opened).

:func:`drive_choices` gives a nearly full ``C:`` (system SSD), ``D:`` (HDD), an exFAT
``E:`` and a ``Z:`` that timed out. :class:`FakeBackend` implements ``gui.backend.Backend``
from these and records what the window asks it to do; ``execute`` "recycles" every
confirmed item.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from fixtures.trash import NOW_S, item
from whereismygb.core.models import (
    Media,
    ProgressCallback,
    ScanProgress,
    ScanRow,
    ScanStats,
    ScanStatus,
)
from whereismygb.doctor.checks import Check, DoctorReport, Status
from whereismygb.gui.aiservice import ConsentRequest, ModelStatus, Prepared
from whereismygb.gui.backend import CleanStatus, MoveReport, SpaceData, Suggestion
from whereismygb.llm.contract import Classification, Confidence, Label
from whereismygb.llm.models import DEFAULT_MODEL
from whereismygb.llm.pricing import PriceTable, load_price_table
from whereismygb.llm.runner import AIResult, RunStatus
from whereismygb.llm.settings import AISettings
from whereismygb.platform.drives import DriveInfo, DriveStatus
from whereismygb.platform.recycle import StorageSense
from whereismygb.scan.service import PhaseCallback, ScanOutcome
from whereismygb.session.clean import CleanSummary, Confirmed, MultiSummary, ScanRun
from whereismygb.session.drives import DriveChoice
from whereismygb.session.explain import Explanation, Grade, Guidance
from whereismygb.session.space import DriveSpace, Inside, InsideEntry, SpaceItem, SpaceView
from whereismygb.store.queries import FindingRow
from whereismygb.trash.history import History, HistoryEntry
from whereismygb.trash.model import Item, ItemResult, Outcome
from whereismygb.trash.service import Excluded, VolumePlan

__all__ = [
    "AI_ITEM",
    "BIG_GROUPS",
    "UID_C",
    "UID_D",
    "FakeAIService",
    "FakeBackend",
    "ai_result",
    "consent_request",
    "big_space_data",
    "drive_choices",
    "scan_row",
    "space_data",
]

UID_C = "abcdef0123456789abcdef0123456789"
UID_D = "fedcba9876543210fedcba9876543210"
GB = 1024**3
MB = 1024**2


def scan_row(uid: str = UID_C, root: str = "C:\\", *, age_s: int = 60) -> ScanRow:
    finished = int(time.time()) - age_s
    return ScanRow(
        id=1 if uid == UID_C else 2,
        scan_uid=uid,
        root=root,
        root_key=root.casefold(),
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
    """A ``FindingRow`` for helper tests."""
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


def _explain(title: str, desc: str, *, command: str = "") -> Explanation:
    guidance = Guidance("cmd", command, "Run it yourself.") if command else None
    return Explanation(title, desc, f"What {title} is.", f"Why {title}.", f"How {title}.", guidance)


@dataclass
class _Spec:
    fid: int
    path: str
    title: str
    size: int
    grade: Grade
    sub: str = "unknown"
    sub_label: str = "Unknown"
    source: str = "rule"
    risk: str | None = "safe"
    rule: str = "dev.pycache"
    movable: bool = False
    bulk_ok: bool = False
    preselected: bool = False
    kind: str = "dir"
    group: str | None = None
    block: str | None = None
    command: str = ""
    uid: str = UID_C


def _specs(big: bool) -> list[_Spec]:
    temp = 6 * GB if big else 300 * MB
    return [
        _Spec(
            1,
            "D:\\SteamLibrary\\steamapps\\common\\Cyberpunk 2077",
            "Cyberpunk 2077",
            70 * GB,
            Grade.CHECK,
            "game",
            "Game (Steam)",
            risk="review",
            rule="game.steam",
            uid=UID_D,
        ),
        _Spec(
            2,
            "C:\\Windows",
            "Windows system folder",
            28 * GB,
            Grade.DANGER,
            "windows",
            "Windows",
            source="structural",
            risk="never",
            rule="",
            command="cleanmgr",
        ),
        _Spec(
            3,
            "C:\\hiberfil.sys",
            "Hibernation file",
            12 * GB,
            Grade.DANGER,
            "system_file",
            "System file",
            source="protected",
            risk="never",
            rule="",
            kind="file",
            command="powercfg /h off",
        ),
        _Spec(
            4,
            "C:\\data\\old-builds",
            "old-builds",
            9 * GB,
            Grade.CHECK,
            source="folder",
            risk=None,
            rule="",
        ),
        _Spec(
            5,
            "C:\\dev\\old-script\\venv",
            "Python virtual environment · old-script",
            5 * GB,
            Grade.CHECK,
            "dev_build",
            "Development build output",
            risk="review",
            rule="dev.venv",
            movable=True,
        ),
        _Spec(
            6,
            "C:\\dev\\web-shop\\node_modules",
            "Node.js packages · web-shop",
            4 * GB,
            Grade.SAFE,
            "dev_build",
            "Development build output",
            risk="likely_safe",
            rule="dev.node_modules",
            movable=True,
            bulk_ok=True,
        ),
        _Spec(
            7,
            "C:\\Users\\me\\AppData\\Local\\Temp\\a",
            "Temporary files",
            temp,
            Grade.SAFE,
            "windows_cache",
            "Windows temporary files",
            rule="system.temp",
            movable=True,
            bulk_ok=True,
            preselected=True,
            group="temp",
        ),
        _Spec(
            8,
            "C:\\Users\\me\\AppData\\Local\\Temp\\b",
            "Temporary files",
            temp,
            Grade.SAFE,
            "windows_cache",
            "Windows temporary files",
            rule="system.temp",
            movable=True,
            bulk_ok=True,
            preselected=True,
            group="temp",
        ),
        _Spec(
            9,
            "C:\\Users\\me\\AppData\\Local\\Google\\Chrome\\Cache",
            "Chrome cache",
            GB,
            Grade.SAFE,
            "browser_cache",
            "Browser cache",
            rule="browser.chrome_cache",
            movable=True,
            bulk_ok=True,
            preselected=True,
        ),
        _Spec(
            10,
            "C:\\dev\\a\\.tox",
            "Tox environments",
            30 * MB,
            Grade.CHECK,
            "dev_cache",
            "Development tool cache",
            risk="review",
            rule="dev.tox",
            movable=True,
            group="small",
        ),
        _Spec(
            11,
            "C:\\dev\\b\\.tox",
            "Tox environments",
            20 * MB,
            Grade.CHECK,
            "dev_cache",
            "Development tool cache",
            risk="review",
            rule="dev.tox",
            movable=True,
            group="small",
        ),
        _Spec(
            12,
            "D:\\Users\\me\\Sync\\cache",
            "cache",
            200 * MB,
            Grade.CHECK,
            "app_cache",
            "App cache",
            risk="review",
            rule="app.cache",
            block="sync_root",
            uid=UID_D,
        ),
    ]


def _item(s: _Spec) -> SpaceItem:
    pool: Item | None = None
    if s.movable:
        pool = item(
            s.path,
            fid=s.fid,
            rule_ids=(s.rule,),
            risk=s.risk or "review",
            bulk_ok=s.bulk_ok,
            default_selected=s.preselected,
            reclaim=s.size,
            alloc=s.size,
            logical=s.size,
            scan_uid=s.uid,
        )
    drive = s.path[:2]
    return SpaceItem(
        id=f"{s.uid}:{s.fid}",
        scan_uid=s.uid,
        drive=drive,
        path=s.path,
        path_key=s.path.casefold(),
        target_kind=s.kind,
        size=s.size,
        own_size=s.size,
        grade=s.grade,
        source=s.source,
        risk=s.risk,
        rule_ids=(s.rule,) if s.rule else (),
        finding_id=s.fid if s.source != "folder" else None,
        movable=s.movable,
        preselected=s.preselected,
        block_code=s.block,
        explanation=_explain(s.title, f"{s.title} description", command=s.command),
        subcategory=s.sub,
        subcategory_label=s.sub_label,
        subcategory_source="rule" if s.rule else ("protected" if s.sub != "unknown" else "none"),
        bulk_ok=s.bulk_ok,
        pool_item=pool,
        group=f"{s.uid}:{s.group}" if s.group else None,
        group_title=s.title if s.group else None,
    )


def space_data(*, age_s: int = 60, big: bool = False, single: bool = False) -> SpaceData:
    """The synthetic view (``single``: the ``C:`` scan only)."""
    items = [_item(s) for s in _specs(big)]
    if single:
        items = [i for i in items if i.scan_uid == UID_C]
    items.sort(key=lambda i: (-i.size, i.drive, i.path_key))
    drives = []
    for uid, root in ((UID_C, "C:\\"), (UID_D, "D:\\")):
        if single and uid == UID_D:
            continue
        mine = [i for i in items if i.scan_uid == uid]
        by_grade = dict.fromkeys(Grade, 0)
        for i in mine:
            by_grade[i.grade] += i.own_size
        drives.append(
            DriveSpace(
                scan=scan_row(uid, root, age_s=age_s),
                drive=root[:2],
                is_drive_root=True,
                scanned_bytes=sum(i.size for i in mine) + GB,
                by_grade=by_grade,
                other_bytes=GB,
                movable_bytes=sum(i.size for i in mine if i.movable),
                preselected_bytes=sum(i.size for i in mine if i.preselected),
                denied_dirs=3 if uid == UID_C else 0,
                excluded_dirs=0,
            )
        )
    return SpaceData(SpaceView(tuple(items), tuple(drives)))


#: ``(group, members, grade, movable, bulk_ok)`` of :func:`big_space_data`'s grouped rows.
BIG_GROUPS: tuple[tuple[str, int, Grade, bool, bool], ...] = (
    ("pycache", 300, Grade.CHECK, True, False),  # picked one by one
    ("temp", 150, Grade.SAFE, True, True),
    ("logs", 40, Grade.SAFE, True, True),
    ("thumbs", 10, Grade.CHECK, False, False),
)


def big_space_data(
    n: int = 1000,
    *,
    age_s: int = 60,
    groups: Sequence[tuple[str, int, Grade, bool, bool]] = BIG_GROUPS,
) -> SpaceData:
    """A realistic large view for the GUI performance tests: ``n`` items (half folders,
    half files) over ``C:`` and ``D:``, every grade, and a few grouped rows with many
    members (default 300, 150, 40 and 10; a whole drive's ``__pycache__`` folders are one
    row of thousands) next to single-item rows. Pure data: nothing is read."""
    items: list[SpaceItem] = []
    grouped = [(g, k, grade, mov, bulk) for g, m, grade, mov, bulk in groups for k in range(m)]
    n = max(n, len(grouped) + 500)  # always 500 single-item rows besides the groups
    grades = (Grade.SAFE, Grade.CHECK, Grade.DANGER)
    for k in range(n):
        uid = UID_C if k % 5 < 3 else UID_D
        drive = "C:" if uid == UID_C else "D:"
        kind = "dir" if k % 2 == 0 else "file"
        fid = 1000 + k
        if k < len(grouped):
            gname, member, grade, movable, bulk_ok = grouped[k]
            uid, drive = UID_C, "C:"
            path = f"C:\\big\\{gname}\\{member:04d}"
            title, sub, sub_label = f"{gname} files", "dev_cache", "Development tool cache"
            size = 4 * MB + (k * 7919) % (8 * MB)
            group: str | None = f"{uid}:{gname}"
        else:
            grade = grades[k % 3]
            movable = grade is not Grade.DANGER and k % 4 != 1
            bulk_ok = movable and grade is Grade.SAFE
            path = f"{drive}\\data\\{'folder' if kind == 'dir' else 'file'}-{k:04d}"
            title = f"{'Folder' if kind == 'dir' else 'File'} {k:04d}"
            sub, sub_label = ("app_cache", "App cache") if movable else ("unknown", "Unknown")
            size = 64 * MB + (k * 104729) % (4 * GB)
            group = None
        pool = (
            item(
                path,
                kind=kind,
                fid=fid,
                rule_ids=("app.cache",),
                risk="safe" if bulk_ok else "review",
                bulk_ok=bulk_ok,
                default_selected=bulk_ok and k % 3 == 0,
                reclaim=size,
                alloc=size,
                logical=size,
                scan_uid=uid,
            )
            if movable
            else None
        )
        items.append(
            SpaceItem(
                id=f"{uid}:{fid}",
                scan_uid=uid,
                drive=drive,
                path=path,
                path_key=path.casefold(),
                target_kind=kind,
                size=size,
                own_size=size,
                grade=grade,
                source="rule" if movable else "folder",
                risk="safe" if bulk_ok else ("review" if movable else None),
                rule_ids=("app.cache",) if movable else (),
                finding_id=fid if movable else None,
                movable=movable,
                preselected=bulk_ok and k % 3 == 0,
                block_code=None,
                explanation=_explain(title, f"{title} description"),
                subcategory=sub,
                subcategory_label=sub_label,
                subcategory_source="rule" if movable else "none",
                bulk_ok=bulk_ok,
                pool_item=pool,
                group=group,
                group_title=title if group else None,
            )
        )
    items.sort(key=lambda i: (-i.size, i.drive, i.path_key))
    drives = []
    for uid, root in ((UID_C, "C:\\"), (UID_D, "D:\\")):
        mine = [i for i in items if i.scan_uid == uid]
        by_grade = dict.fromkeys(Grade, 0)
        for i in mine:
            by_grade[i.grade] += i.own_size
        drives.append(
            DriveSpace(
                scan=scan_row(uid, root, age_s=age_s),
                drive=root[:2],
                is_drive_root=True,
                scanned_bytes=sum(i.size for i in mine) + GB,
                by_grade=by_grade,
                other_bytes=GB,
                movable_bytes=sum(i.size for i in mine if i.movable),
                preselected_bytes=sum(i.size for i in mine if i.preselected),
                denied_dirs=0,
                excluded_dirs=0,
            )
        )
    return SpaceData(SpaceView(tuple(items), tuple(drives)))


def drive_choices(*, last: bool = False) -> list[DriveChoice]:
    c = DriveInfo(
        "C:\\",
        "C",
        DriveStatus.OK,
        fs_name="NTFS",
        total_bytes=476 * GB,
        free_bytes=int(14.6 * GB),
        is_system=True,
        media=Media.SSD,
    )
    d = DriveInfo(
        "D:\\",
        "D",
        DriveStatus.OK,
        label="Games",
        fs_name="NTFS",
        total_bytes=931 * GB,
        free_bytes=212 * GB,
        media=Media.HDD,
    )
    e = DriveInfo("E:\\", "E", DriveStatus.UNSUPPORTED_FS, label="USB", fs_name="exFAT")
    z = DriveInfo("Z:\\", "Z", DriveStatus.TIMEOUT, detail="probe did not finish")
    return [
        DriveChoice(c, "Local Disk (C:)", "Can be scanned", scan_row() if last else None),
        DriveChoice(d, "Games (D:)", "Can be scanned"),
        DriveChoice(e, "USB (E:)", "Not scanned: its file system (exFAT) has no reliable bin"),
        DriveChoice(z, "Local Disk (Z:)", "Not scanned: the drive did not answer in time"),
    ]


@dataclass
class FakeBackend:
    """A recording ``gui.backend.Backend`` over :func:`space_data`."""

    lang: str = "en"
    data: SpaceData = field(default_factory=space_data)
    choices: list[DriveChoice] = field(default_factory=drive_choices)
    status: CleanStatus = field(default_factory=lambda: CleanStatus(True, False))
    days: int | None = None
    problems: dict[str, str] = field(default_factory=dict)
    """``path -> gui.err code`` returned by ``check_location``."""
    scans: list[str] = field(default_factory=list)
    loaded: list[list[str]] = field(default_factory=list)
    executed: list[list[str]] = field(default_factory=list)
    refuse: Exception | None = None
    """Returned as the run's error before any item (the whole run is refused)."""
    fail_execute: BaseException | None = None
    """Raised after the scripted results were reported (an interrupted move)."""
    outcomes: dict[str, Callable[[Item], ItemResult]] = field(default_factory=dict)
    """``handle -> result factory``; default: recycled."""
    excluded: list[Excluded] = field(default_factory=list)
    fail_scan: dict[str, BaseException] = field(default_factory=dict)
    """``root -> error`` raised by ``scan``."""
    fail_drives: BaseException | None = None
    calls: list[str] = field(default_factory=list)
    inside_of: list[tuple[str, str]] = field(default_factory=list)

    def drives(self) -> list[DriveChoice]:
        self.calls.append("drives")
        if self.fail_drives is not None:
            raise self.fail_drives
        return self.choices

    def suggestions(self) -> list[Suggestion]:
        return [Suggestion("downloads", "C:\\Users\\me\\Downloads"), Suggestion("dev", "C:\\dev")]

    def check_location(self, path: str) -> str | None:
        return self.problems.get(path)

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
        progress(ScanProgress(3, 7, 100, 4096, 0, 0.5, current=f"{root}sub"))
        on_phase("judging")
        if root in self.fail_scan:
            raise self.fail_scan[root]
        uid = UID_D if root.upper().startswith("D:") else UID_C
        stats = ScanStats(3, 7, 100, 4096, 0, 0, 0, 0, 0, 0.5)
        # The window only reads .scan and .preflight.warnings of the outcome.
        return _FakeOutcome(scan=scan_row(uid, root), stats=stats)  # type: ignore[return-value]

    def load_space(self, scan_uids: Sequence[str]) -> SpaceData:
        self.loaded.append(list(scan_uids))
        return self.data

    def inside(self, scan_uid: str, path: str, view: SpaceView | None) -> Inside | None:
        self.inside_of.append((scan_uid, path))
        if path.endswith("gone"):
            return None
        return Inside(
            path,
            9 * GB,
            (InsideEntry(f"{path}\\cache", "cache", True, 6 * GB, 10),),
            (InsideEntry(f"{path}\\big.iso", "big.iso", False, 3 * GB, 1),),
        )

    def capacity(self, items: Sequence[Item]) -> list[VolumePlan]:
        n = len(items)
        return [VolumePlan("C:\\", 1024**4, 0, n, sum(i.size for i in items))]

    def recoverable_days(self) -> int | None:
        return self.days

    def execute(
        self,
        confirmed: Sequence[Confirmed],
        on_result: Callable[[ItemResult], None],
        on_excluded: Callable[[Excluded], None],
    ) -> MoveReport:
        self.executed.append([c.handle for c in confirmed])
        if self.refuse is not None:
            return MoveReport(MultiSummary(()), self.refuse)
        by_handle = {i.pool_item.handle: i.pool_item for i in self.data.view.items if i.pool_item}
        results: list[ItemResult] = []
        for c in confirmed:
            it = by_handle[c.handle]
            make = self.outcomes.get(it.handle)
            r = (
                make(it)
                if make is not None
                else ItemResult(it, Outcome.RECYCLED, recycle_path="C:\\$Recycle.Bin\\S-1\\$R1")
            )
            on_result(r)
            results.append(r)
        for e in self.excluded:
            on_excluded(e)
        if self.fail_execute is not None:
            raise self.fail_execute
        run = ScanRun(UID_C, CleanSummary(tuple(results)), tuple(self.excluded))
        return MoveReport(MultiSummary((run,)))

    def history(self, limit: int = 500) -> History:
        self.calls.append("history")
        entry = HistoryEntry(
            NOW_S,
            f"{UID_C[:6]}:9",
            "C:\\Users\\me\\AppData\\Local\\Google\\Chrome\\Cache",
            "recycled",
            None,
            GB,
            ("browser.chrome_cache",),
            "C:\\$Recycle.Bin\\S-1\\$R1",
            True,
        )
        refused = HistoryEntry(
            NOW_S, f"{UID_C[:6]}:5", "C:\\dev\\x", "refused", "app_running", MB, (), None, None
        )
        return History([entry, refused], skipped=1)

    def storage_sense(self) -> StorageSense | None:
        return StorageSense(True, 30)

    def diagnostics(self) -> DoctorReport:
        self.calls.append("diagnostics")
        return DoctorReport(
            [
                Check("os", "system", Status.OK, "Operating system", "Windows 11"),
                Check("elevation", "system", Status.WARN, "Elevation", "elevated", "hint"),
                Check("bin", "recycle", Status.INFO, "Recycle Bin", "C: 10 GB"),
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


# --- the AI labeller -------------------------------------------------------------------------

#: The one item of :func:`space_data` the AI may describe (``C:\data\old-builds``).
AI_ITEM = f"{UID_C}:4"


def ai_result(
    item_id: str = AI_ITEM,
    label: str = "regenerable_cache",
    confidence: str = "high",
    reason: str = "build cache",
) -> AIResult:
    c = Classification(Label(label), Confidence(confidence), reason)
    return AIResult(item_id, c, reason, "model")


def consent_request(**kw: object) -> ConsentRequest:
    base: dict[str, object] = {
        "provider": "anthropic",
        "host": "api.anthropic.com",
        "privacy": "balanced",
        "endpoint_class": "remote",
        "payload": "SYSTEM PROMPT\n\nItem:\nkind: folder\n"
        "path: %USERPROFILE%\\<D:1a2b3c4d>\\<D:5e6f7a8b>",
        "items": 1,
        "requests": 1,
        "estimate_usd": 0.0123,
        "cost_cap_usd": 1.0,
    }
    base.update(kw)
    return ConsentRequest(**base)  # type: ignore[arg-type]


@dataclass
class FakeAIService:
    """A recording ``gui.aiservice.AIService``: nothing is downloaded, started or sent.

    ``run`` reports :attr:`results` one by one (stopping when cancelled); with
    :attr:`gate` set it waits for that event (or the cancel event) before each result.
    It refuses to "send" (``RunStatus("no_consent")``) when the prepared run asked for
    consent and :meth:`grant_consent` was not called, like the real runner."""

    current: AISettings = field(default_factory=AISettings)
    keys: dict[str, str] = field(default_factory=dict)
    installed: bool = False
    partial: int = 0
    free: int | None = 200 * GB
    consent: ConsentRequest | None = None
    results: list[AIResult] = field(default_factory=lambda: [ai_result()])
    status: RunStatus = field(default_factory=lambda: RunStatus("done"))
    prepare_error: BaseException | None = None
    download_error: BaseException | None = None
    gate: threading.Event | None = None
    calls: list[str] = field(default_factory=list)
    granted: bool = False
    sent: list[str] = field(default_factory=list)
    """Item ids "sent" to the AI (only after consent where one is needed)."""
    views: list[SpaceView] = field(default_factory=list)
    """The views ``prepare`` got."""
    cancels: list[threading.Event | None] = field(default_factory=list)

    def settings(self) -> AISettings:
        return self.current

    def save_settings(self, settings: AISettings) -> None:
        self.calls.append("save")
        self.current = settings

    def price_table(self) -> PriceTable:
        return load_price_table(None)

    @staticmethod
    def _target(provider: str, origin: str | None) -> str:
        return f"{provider}/{origin}" if origin else provider

    def has_key(self, provider: str, origin: str | None = None) -> bool:
        return self._target(provider, origin) in self.keys

    def set_key(self, provider: str, key: str, origin: str | None = None) -> None:
        if " " in key.strip() or not key.strip():
            raise ValueError("that does not look like an API key")
        target = self._target(provider, origin)
        self.calls.append(f"set_key:{target}")
        self.keys[target] = key.strip()

    def delete_key(self, provider: str, origin: str | None = None) -> bool:
        target = self._target(provider, origin)
        self.calls.append(f"delete_key:{target}")
        return self.keys.pop(target, None) is not None

    def sdk_available(self) -> bool:
        return True

    def model_status(self, settings: AISettings | None = None) -> ModelStatus:
        return ModelStatus(
            spec=DEFAULT_MODEL,
            installed=self.installed,
            folder="C:\\Users\\me\\AppData\\Local\\WhereIsMyGB\\models",
            on_disk=DEFAULT_MODEL.size if self.installed else self.partial,
            partial=self.partial,
            free_bytes=self.free,
            engine_found=True,
        )

    def check_model_folder(self, folder: str) -> str | None:
        return None if folder.startswith("C:\\") else "ai.model.unsafe_location"

    def download_model(self, progress: Callable[[int, int], None], cancel: threading.Event) -> None:
        self.calls.append("download")
        size = DEFAULT_MODEL.size
        progress(size // 2, size)
        if self.download_error is not None:
            raise self.download_error
        progress(size, size)
        self.installed = True

    def remove_model(self) -> int:
        self.calls.append("remove")
        freed = DEFAULT_MODEL.size if self.installed else self.partial
        self.installed, self.partial = False, 0
        return freed

    def prepare(
        self, view: SpaceView, lang: str, cancel: threading.Event | None = None
    ) -> Prepared:
        self.calls.append("prepare")
        self.views.append(view)
        self.cancels.append(cancel)
        if self.prepare_error is not None:
            raise self.prepare_error
        return Prepared(self.current, object(), self.consent, len(self.results))

    def grant_consent(self, prepared: Prepared) -> None:
        self.calls.append("grant")
        self.granted = True

    def run(
        self,
        prepared: Prepared,
        view: SpaceView,
        lang: str,
        on_result: Callable[[AIResult], None],
        cancel: threading.Event,
    ) -> RunStatus:
        self.calls.append("run")
        if prepared.consent is not None and not self.granted:
            return RunStatus("no_consent")
        for r in self.results:
            if self.gate is not None:
                while not self.gate.wait(0.01):
                    if cancel.is_set():
                        break
            if cancel.is_set():
                return RunStatus("cancelled")
            self.sent.append(r.item_id)
            on_result(r)
        return self.status

    def check_idle(self) -> None:
        self.calls.append("idle")

    def shutdown(self) -> None:
        self.calls.append("shutdown")
