"""Shared types of the recycle-bin executor (DESIGN §7).

Reason codes (:class:`Reason`) are stable machine-readable strings: they are written to
``audit.jsonl``, shown by ``clean`` and used as message keys by ``locales``.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass

from storage_advisor.store.queries import TargetRow

__all__ = [
    "BIG_BATCH_BYTES",
    "BIG_BATCH_ITEMS",
    "MAX_PATH_CHARS",
    "Budget",
    "Item",
    "ItemResult",
    "Outcome",
    "Reason",
    "WalkStats",
    "utf16_len",
]

#: Paths (target or any descendant) of this many UTF-16 code units or more are refused:
#: the shell silently deletes them permanently instead of recycling (M0-S1 E4, E5).
#: Always compare with :func:`utf16_len`, never ``len()``.
MAX_PATH_CHARS = 260


def utf16_len(s: str) -> int:
    """Length of ``s`` in UTF-16 code units, which is what ``MAX_PATH`` counts (a
    character outside the BMP, such as an emoji, counts twice)."""
    return len(s.encode("utf-16-le", "surrogatepass")) // 2


#: Above these totals the interactive confirmation requires typing ``yes`` and the
#: non-interactive mode requires explicit ``--max-bytes`` / ``--max-items`` (DESIGN §7.3).
BIG_BATCH_BYTES = 10 * 1024**3
BIG_BATCH_ITEMS = 1000


class Reason(enum.StrEnum):
    """Why an item is excluded, refused or skipped."""

    # step 1: handle and gates
    BAD_HANDLE = "bad_handle"
    SCAN_NOT_FOUND = "scan_not_found"
    SCAN_NOT_CURRENT = "scan_not_current"
    SCAN_TOO_OLD = "scan_too_old"
    FINDING_NOT_FOUND = "finding_not_found"
    NOT_SELECTABLE = "not_selectable"
    NOT_BULK = "not_bulk"
    SYNC_ROOT = "sync_root"
    APP_RUNNING = "app_running"
    NOT_CONFIRMED = "not_confirmed"
    """The planned finding is not the item the user confirmed (``session.clean``)."""
    # step 2: identity
    MISSING = "missing"
    PATH_CHANGED = "path_changed"
    KIND_CHANGED = "kind_changed"
    IDENTITY_UNKNOWN = "identity_unknown"
    IDENTITY_CHANGED = "identity_changed"
    REPARSE = "reparse"
    ANCESTOR_REPARSE = "ancestor_reparse"
    CLOUD = "cloud"
    # step 3: protection
    DRIVE_ROOT = "drive_root"
    STRUCTURAL = "structural"
    PROTECTED = "protected"
    CONTAINS_PROTECTED = "contains_protected"
    SYNC_ROOT_CHANGED = "sync_root_changed"
    # step 4: bounded re-walk and rule conditions
    CHANGED = "changed"
    LINK_INSIDE = "link_inside"
    PLACEHOLDER_INSIDE = "placeholder_inside"
    GIT_INSIDE = "git_inside"
    PATH_TOO_LONG = "path_too_long"
    BUDGET_EXCEEDED = "budget_exceeded"
    UNREADABLE = "unreadable"
    RULE_UNKNOWN = "rule_unknown"
    TOO_RECENT = "too_recent"
    PROJECT_ACTIVE = "project_active"
    LOCKED = "locked"
    # step 5: volume pre-flight
    VOLUME_UNKNOWN = "volume_unknown"
    NOT_DRIVE_ROOT = "not_drive_root"
    NO_VOLUME_GUID = "no_volume_guid"
    SUBST = "subst"
    NOT_FIXED = "not_fixed"
    UNSUPPORTED_FS = "unsupported_fs"
    NO_RECYCLE_POLICY = "no_recycle_policy"
    NUKE_ON_DELETE = "nuke_on_delete"
    CAPACITY_UNKNOWN = "capacity_unknown"
    BIN_CAPACITY = "bin_capacity"
    POLICY_UNKNOWN = "policy_unknown"
    # step 7: execution
    SHELL_REFUSED = "shell_refused"
    PERMANENT_DELETE = "permanent_delete"
    BATCH_ABORTED = "batch_aborted"
    EXECUTOR_ERROR = "executor_error"
    INTERRUPTED = "interrupted"
    TIMEOUT = "timeout"


class Outcome(enum.StrEnum):
    """Result of one item (``audit.jsonl`` ``outcome``)."""

    RECYCLED = "recycled"
    """PerformOperations succeeded, the target is gone and its ``$R`` exists."""
    REFUSED = "refused"
    """Nothing was moved: a check refused it, or the shell refused and the target is intact."""
    SKIPPED = "skipped"
    """Changed since the scan and not reconfirmed (always under ``--yes``), or a
    ``target: contents`` child that is too recent or in use (DESIGN §7.1 step 4)."""
    PERMANENT = "permanent"
    """ALARM: the target is gone without a ``$R`` in the Recycle Bin."""
    ERROR = "error"
    """The executor failed unexpectedly; the target is still there."""
    INTERRUPTED = "interrupted"
    """Ctrl+C or an exception arrived while the shell operation ran; ``detail`` holds the
    state observed afterwards (check the Recycle Bin)."""
    TIMEOUT = "timeout"
    """The shell operation did not return in time; the batch was stopped."""


@dataclass(frozen=True, slots=True)
class Item:
    """One selected finding of the current scan, ready for the per-item protocol."""

    target: TargetRow
    scan_uid: str
    scan_started_at: int
    """``scan.started_at`` (epoch s): entries modified after it need reconfirmation."""

    @property
    def handle(self) -> str:
        return f"{self.scan_uid[:6]}:{self.target.finding.id}"

    @property
    def path(self) -> str:
        return self.target.finding.path

    @property
    def size(self) -> int:
        """Bytes this item adds to the Recycle Bin (the larger of logical and allocated)."""
        return max(self.target.agg_logical, self.target.agg_alloc)


@dataclass(frozen=True, slots=True)
class Budget:
    """Re-walk limits per item (DESIGN §7.1 step 4: exceeding them refuses the item)."""

    max_entries: int = 200_000
    max_seconds: float = 60.0


@dataclass(frozen=True, slots=True)
class WalkStats:
    """What the re-walk saw (directories: the whole subtree; files: the file itself)."""

    files: int
    logical: int
    newest_mtime_ns: int | None
    entries: int
    longest_path: int


@dataclass(frozen=True, slots=True)
class ItemResult:
    """Final state of one item of a ``clean`` run."""

    item: Item
    outcome: Outcome
    reason: Reason | None = None
    detail: str = ""
    recycle_path: str | None = None
    """The ``$R`` path reported by ``psiNewlyCreated`` (recycled items only)."""
    hresult: int | None = None
    target_present: bool | None = None
    """For ``interrupted`` / ``timeout``: whether the target was still there afterwards."""

    @property
    def alarm(self) -> bool:
        """A permanent delete, or an unfinished operation after which the target is gone
        (it may or may not be in the Recycle Bin)."""
        if self.outcome is Outcome.PERMANENT:
            return True
        unfinished = self.outcome in (Outcome.INTERRUPTED, Outcome.TIMEOUT)
        return unfinished and self.target_present is False
