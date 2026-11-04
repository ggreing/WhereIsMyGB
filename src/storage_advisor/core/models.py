"""Shared domain types for scanning and storage (DESIGN §4, §5.3).

Rules for these types:

* Flag bit values are persisted in ``scan.db`` (``dir.flags`` / ``file.flags``). Never
  renumber an existing bit; only append new ones.
* :class:`DirRecord` and :class:`FileRecord` are ``NamedTuple`` (immutable, cheap to create
  for millions of rows, and directly usable as ``executemany`` parameter tuples).
  Everything else is a frozen dataclass.
* This module has no I/O and imports nothing from other ``storage_advisor`` modules.
"""

from __future__ import annotations

import enum
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import NamedTuple, Protocol

__all__ = [
    "DirFlags",
    "DirRecord",
    "DriveType",
    "FileFlags",
    "FileRecord",
    "FindingAction",
    "FindingRecord",
    "FindingSource",
    "FsType",
    "Media",
    "Notice",
    "Preflight",
    "ProgressCallback",
    "RecordSink",
    "Risk",
    "ScanContext",
    "ScanError",
    "ScanPlan",
    "ScanProgress",
    "ScanRow",
    "ScanStats",
    "ScanStatus",
    "ScanStrategy",
    "VolumeInfo",
    "ext_of",
]


# --- flags ------------------------------------------------------------------------------------
# Bits 0-11 have the same meaning in DirFlags and FileFlags. Bits >= 16 are kind specific.


class DirFlags(enum.IntFlag):
    """``dir.flags`` bits."""

    NONE = 0
    REPARSE = 1 << 0
    """Reparse directory (LINK_DIR): recorded as a zero-size leaf, never descended."""
    CLOUD = 1 << 1
    """Cloud placeholder directory: never descended or opened."""
    CLOUD_DESCENDANT = 1 << 2
    """Some descendant (dir or file) is a cloud placeholder. Set by ``store.aggregate``."""
    SYNC_ROOT = 1 << 3
    """Inside/at a sync root (§6.5). Reserved: set by sync-root detection (post-M1)."""
    DENIED = 1 << 4
    """Listing the directory failed (access denied or other OSError); children unknown."""
    COLLAPSED = 1 << 5
    """Subtree collapsed: no child rows; ``agg_*`` were supplied by the scanner (post-M1)."""
    STRUCTURAL = 1 << 6
    """Structural root (§6.1 [0]). Reserved for the rule engine."""
    PROTECTED = 1 << 7
    """Protected list match (§6.2). Reserved for the rule engine."""
    SYSTEM = 1 << 8
    """FILE_ATTRIBUTE_SYSTEM (mirrors ``attrs`` for cheap SQL filtering)."""
    HIDDEN = 1 << 9
    """FILE_ATTRIBUTE_HIDDEN (mirrors ``attrs``)."""
    LOCKED = 1 << 10
    """Reserved (files only in practice)."""
    CLOUD_TAGGED = 1 << 11
    """Directory has a Cloud Files reparse tag but is not a placeholder (SYNC_DIR). Recorded
    as an EXCLUDED leaf unless the plan opts in to descending sync folders (ADR-0009)."""
    EXCLUDED = 1 << 16
    """Matched a scan exclude (ScanPlan) or a sync folder: recorded as a leaf, not descended."""
    PARTIAL = 1 << 17
    """Listing started but failed midway, or some children were skipped (a sibling name
    collision or an unstorable name): children are incomplete."""
    SCAN_ROOT = 1 << 18
    """The scan root directory (``parent_id`` is NULL)."""
    NAME_LOSSY = 1 << 19
    """The on-disk name is not valid Unicode (lone UTF-16 surrogate): ``path`` holds a
    display form, the folder is a leaf that was never listed, and it is never actionable."""


class FileFlags(enum.IntFlag):
    """``file.flags`` bits."""

    NONE = 0
    REPARSE = 1 << 0
    """Link file (LINK_FILE: name surrogate or AppExecLink): size 0, alloc 0."""
    CLOUD = 1 << 1
    """Cloud placeholder: ``size`` is the logical size, ``alloc_est`` is 0."""
    CLOUD_DESCENDANT = 1 << 2
    """Unused for files (kept for bit alignment with DirFlags)."""
    SYNC_ROOT = 1 << 3
    """Reserved: set by sync-root detection (post-M1)."""
    DENIED = 1 << 4
    """Reserved: metadata could not be read completely."""
    COLLAPSED = 1 << 5
    """Unused for files (kept for bit alignment)."""
    STRUCTURAL = 1 << 6
    """Reserved for the rule engine."""
    PROTECTED = 1 << 7
    """Reserved for the rule engine."""
    SYSTEM = 1 << 8
    """FILE_ATTRIBUTE_SYSTEM."""
    HIDDEN = 1 << 9
    """FILE_ATTRIBUTE_HIDDEN."""
    LOCKED = 1 << 10
    """Reserved: file is locked (never set by the M1 scanner, which opens nothing)."""
    CLOUD_TAGGED = 1 << 11
    """Hydrated cloud file (SYNC_FILE): local, sized by cluster rounding, never opened."""
    REPARSE_NONLINK = 1 << 16
    """Real file behind a non-link reparse tag (WOF/CompactOS, Data Dedup)."""
    COMPRESSED = 1 << 17
    """FILE_ATTRIBUTE_COMPRESSED."""
    SPARSE = 1 << 18
    """FILE_ATTRIBUTE_SPARSE_FILE."""
    HARDLINKED = 1 << 19
    """nlink > 1 is known (only when the scanner actually measured nlink)."""
    ALLOC_EXACT = 1 << 20
    """``alloc_est`` came from GetCompressedFileSizeW rather than cluster rounding."""
    NAME_LOSSY = 1 << 21
    """The on-disk name is not valid Unicode (lone UTF-16 surrogate): ``name`` holds a
    display form that does not name the file on disk; never actionable."""


# --- enums ------------------------------------------------------------------------------------


class Media(enum.StrEnum):
    """Storage medium of the scanned volume. Values match the ``scan.media`` CHECK."""

    SSD = "ssd"
    HDD = "hdd"
    UNKNOWN = "unknown"
    REMOTE = "remote"


class FsType(enum.StrEnum):
    """File system family. The value is stored in ``scan.fs_type``."""

    NTFS = "NTFS"
    REFS = "ReFS"
    FAT32 = "FAT32"
    EXFAT = "exFAT"
    FAT = "FAT"
    OTHER = "other"
    UNKNOWN = "unknown"

    @classmethod
    def from_name(cls, name: str | None) -> FsType:
        """Map a ``GetVolumeInformationW`` file system name (any case) to a member."""
        if not name:
            return cls.UNKNOWN
        folded = name.strip().casefold()
        for member in (cls.NTFS, cls.REFS, cls.FAT32, cls.EXFAT, cls.FAT):
            if member.value.casefold() == folded:
                return member
        return cls.OTHER


class DriveType(enum.IntEnum):
    """``GetDriveTypeW`` return values."""

    UNKNOWN = 0
    NO_ROOT_DIR = 1
    REMOVABLE = 2
    FIXED = 3
    REMOTE = 4
    CDROM = 5
    RAMDISK = 6


class ScanStrategy(enum.StrEnum):
    """Walker strategy chosen by the router. The value is stored in ``scan.strategy``."""

    SCANDIR_PARALLEL = "scandir-parallel"
    SCANDIR_SEQUENTIAL = "scandir-sequential"


class ScanStatus(enum.StrEnum):
    """``scan.status`` values."""

    RUNNING = "running"
    COMPLETED = "completed"
    ABORTED = "aborted"


class Risk(enum.StrEnum):
    """Verdict risk (DESIGN §6.1). Values match the ``finding.risk`` CHECK."""

    SAFE = "safe"
    LIKELY_SAFE = "likely_safe"
    REVIEW = "review"
    NEVER = "never"

    @property
    def strictness(self) -> int:
        """Merge order: ``never > review > likely_safe > safe`` (larger is stricter)."""
        return _RISK_ORDER[self]

    @classmethod
    def strictest(cls, risks: Iterable[Risk]) -> Risk:
        """The strictest of ``risks`` (``SAFE`` for an empty iterable)."""
        return max(risks, key=_RISK_ORDER.__getitem__, default=cls.SAFE)


_RISK_ORDER: dict[Risk, int] = {Risk.SAFE: 0, Risk.LIKELY_SAFE: 1, Risk.REVIEW: 2, Risk.NEVER: 3}


class FindingAction(enum.StrEnum):
    """``finding.action`` values."""

    TRASH = "trash"
    NATIVE_COMMAND = "native_command"
    EXPLAIN_ONLY = "explain_only"


class FindingSource(enum.StrEnum):
    """``finding.source`` values (judgement layer that produced the verdict)."""

    STRUCTURAL = "structural"
    PROTECTED = "protected"
    RULE = "rule"
    DUPLICATE = "duplicate"
    UNMATCHED = "unmatched"


# --- records written by the scanner ------------------------------------------------------------


class DirRecord(NamedTuple):
    """One ``dir`` row. ``id`` is pre-assigned by the scanner (DESIGN §4.2).

    Invariants the scanner guarantees:

    * ``id`` values are allocated from ``ScanContext.dir_id_base`` upward; the root gets
      ``dir_id_base`` and every child's id is greater than its parent's id.
    * A record is passed to the sink before any child dir/file record that references it.
    * ``path`` is canonical display form without ``\\\\?\\``; ``path_key`` is
      ``paths.key_from_canonical(path)``.
    * ``agg_*`` are None except for COLLAPSED records (aggregate() fills the rest).
    """

    id: int
    scan_id: int
    parent_id: int | None
    path: str
    path_key: str
    attrs: int
    mtime_ns: int | None
    flags: int
    file_id: str | None = None
    agg_files: int | None = None
    agg_logical: int | None = None
    agg_alloc: int | None = None
    agg_shared_alloc: int | None = None
    agg_newest_mtime_ns: int | None = None


class FileRecord(NamedTuple):
    """One ``file`` row (the row id is assigned by SQLite).

    * ``name`` is the on-disk entry name; ``ext`` is :func:`ext_of` ``(name)``.
    * ``size`` is the logical size (``st_size``); 0 for LINK_FILE.
    * ``alloc_est`` is the estimated on-disk allocation; 0 for CLOUD and LINK files.
    """

    dir_id: int
    name: str
    ext: str | None
    size: int
    alloc_est: int
    mtime_ns: int | None
    btime_ns: int | None
    attrs: int
    flags: int
    file_id: str | None = None


class FindingRecord(NamedTuple):
    """One ``finding`` row (the row id is assigned by SQLite). Booleans are stored as 0/1.

    The ``finding`` CHECK constraints (DESIGN §5.3) reject inconsistent combinations;
    ``rules.engine`` only produces rows that satisfy them.
    """

    scan_id: int
    target_kind: str
    """``"dir"`` or ``"file"``."""
    target_id: int
    source: str
    rule_ids: str | None
    """JSON array of every matched rule id (primary rule first), or None."""
    risk: str
    action: str
    selectable: int
    default_selected: int
    sync_root: int
    bulk_ok: int
    reclaim_alloc: int
    shared_alloc: int
    block_reason: str | None = None


@dataclass(frozen=True, slots=True)
class ScanError:
    """A per-directory or per-entry error. Counted in ``scan.errors``; not stored as rows."""

    path: str
    winerror: int | None
    message: str
    op: str = "scandir"
    """What failed: ``"scandir"`` (listing), ``"stat"`` (entry metadata), ``"name"`` (a name
    that cannot be stored: lone surrogate) or ``"other"`` (e.g. a sibling key collision)."""


def ext_of(name: str) -> str | None:
    """Return the casefolded extension of ``name`` without the dot, or None.

    ``"a.TXT"`` -> ``"txt"``, ``"a.tar.gz"`` -> ``"gz"``, ``".gitignore"`` -> None,
    ``"name."`` -> None, ``"noext"`` -> None.
    """
    dot = name.rfind(".")
    if dot <= 0 or dot == len(name) - 1:
        return None
    # A leading run of dots (".", "..x") is not an extension separator.
    if name[:dot].strip(".") == "":
        return None
    return name[dot + 1 :].casefold()


# --- pre-flight / plan --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Notice:
    """A machine-readable warning with a default English message (i18n keys off ``code``)."""

    code: str
    message: str


@dataclass(frozen=True, slots=True)
class VolumeInfo:
    """``GetVolumeInformationW`` + ``GetDiskFreeSpaceW`` for one volume root."""

    fs_name: str
    fs_type: FsType
    serial: int | None
    cluster_size: int
    fs_flags: int = 0
    label: str = ""


@dataclass(frozen=True, slots=True)
class Preflight:
    """Result of ``scan.preflight.run_preflight`` (DESIGN §4.1). Facts only, no decisions."""

    root_input: str
    """The path as the user gave it."""
    root: str
    """``paths.canonical(root_input)``."""
    root_key: str
    """``paths.path_key`` of ``root``."""
    volume_root: str | None
    """``GetVolumePathNameW(root)`` (e.g. ``C:\\``), None if it failed."""
    volume_guid: str | None
    """``\\\\?\\Volume{...}\\`` for ``volume_root``, None if it failed (SUBST, folder mount)."""
    fs_type: FsType
    fs_name: str
    drive_type: DriveType
    media: Media
    cluster_size: int
    volume_serial: int | None
    free_bytes: int
    total_bytes: int
    is_remote: bool
    """UNC path or DRIVE_REMOTE."""
    is_subst: bool
    """The input's drive letter is a SUBST drive (``QueryDosDeviceW`` starts with ``\\??\\``)."""
    elevated: bool | None
    """Token elevation; None if the probe failed."""
    warnings: tuple[Notice, ...] = ()
    root_sync: bool = False
    """The root itself carries a Cloud Files reparse tag but is no placeholder (SYNC_DIR,
    e.g. the OneDrive folder). The router refuses it unless sync folders are opted in."""


@dataclass(frozen=True, slots=True)
class ScanPlan:
    """Router decision (DESIGN §4.1)."""

    strategy: ScanStrategy
    workers: int
    """Worker threads (1 for sequential)."""
    exclude_keys: tuple[str, ...] = ()
    """Path keys never descended (segment-wise match: the key itself and everything below).
    The scanner still records the excluded directory itself with ``DirFlags.EXCLUDED``."""
    exclude_names: frozenset[str] = field(default_factory=frozenset)
    """Casefolded directory names never descended anywhere (e.g. ``"$recycle.bin"``,
    ``"system volume information"``)."""
    reason: str = ""
    """Human-readable explanation of the choice (shown with ``--plain``/``doctor``)."""
    descend_sync_dirs: bool = False
    """Descend SYNC_DIR entries (Cloud Files tag, no recall bits). Off by default: they are
    recorded as EXCLUDED leaves (DESIGN §4.2, ADR-0009). Placeholders are never descended."""


# --- scan lifecycle -----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ScanContext:
    """Returned by ``Writer.start``: identity of the running scan and the dir id base."""

    scan_id: int
    scan_uid: str
    root: str
    root_key: str
    dir_id_base: int
    """First free ``dir.id``; the scanner assigns ``dir_id_base``, ``dir_id_base + 1``, ..."""
    started_at: int
    """Epoch seconds."""


@dataclass(frozen=True, slots=True)
class ScanProgress:
    """Throttled progress snapshot (the scanner emits at most ~10 per second)."""

    dirs: int
    files: int
    logical_bytes: int
    alloc_bytes: int
    errors: int
    elapsed_s: float
    current: str | None = None
    """A recently visited directory path (display only)."""


@dataclass(frozen=True, slots=True)
class ScanStats:
    """Final scanner totals. ``finish_scan`` stores ``entries`` and ``errors`` in ``scan``."""

    dirs: int
    files: int
    logical_bytes: int
    alloc_bytes: int
    cloud_bytes: int
    """Logical size of cloud placeholder files (local alloc 0)."""
    errors: int
    """Every recorded error: failed listings plus per-entry metadata/name problems."""
    denied_dirs: int
    """Dirs whose listing failed outright (``DirFlags.DENIED``)."""
    reparse_skipped: int
    """LINK_DIR + LINK_FILE entries not followed."""
    excluded_dirs: int
    elapsed_s: float
    cancelled: bool = False
    partial_dirs: int = 0
    """Dirs listed only in part (``DirFlags.PARTIAL``) plus never-listed dirs with an
    unstorable name (``DirFlags.NAME_LOSSY``)."""

    @property
    def entries(self) -> int:
        """``dirs + files`` (stored in ``scan.entries``)."""
        return self.dirs + self.files


@dataclass(frozen=True, slots=True)
class ScanRow:
    """One ``scan`` table row."""

    id: int
    scan_uid: str
    root: str
    root_key: str
    started_at: int
    finished_at: int | None
    status: ScanStatus
    strategy: str
    media: Media
    fs_type: str | None
    volume_serial: int | None
    cluster_size: int | None
    entries: int
    errors: int


ProgressCallback = Callable[[ScanProgress], None]


class RecordSink(Protocol):
    """Where the scanner sends records. ``store.writer.Writer`` implements it.

    The caller hands over ownership of each list (it must not mutate it afterwards).
    Calls may block for backpressure. They raise ``core.errors.WriterError`` once the
    writer has failed; ``cancel_event`` is set at that moment too.
    """

    cancel_event: threading.Event

    def put_dirs(self, records: list[DirRecord]) -> None: ...

    def put_files(self, records: list[FileRecord]) -> None: ...

    def put_errors(self, errors: list[ScanError]) -> None: ...
