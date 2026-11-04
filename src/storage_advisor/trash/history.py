r"""``stadv history``: what ``clean`` moved and where it is now (DESIGN §7.3).

Built from ``audit.jsonl``, newest first:

* every ``after`` record is one entry;
* a ``before`` record without its ``after`` (same ``batch`` and ``seq``: the process was
  killed or the machine stopped mid-item) is shown as ``interrupted`` with the reason
  ``orphaned`` ("interrupted - check the Recycle Bin").

For recycled items the ``$R`` path is probed again (is it still in the Recycle Bin?), but
only when it has the exact shape ``X:\$Recycle.Bin\<SID>\$R...`` on a local fixed drive;
anything else in the file (a UNC path, another folder) is never touched and shows as
unknown. Lines that are not JSON objects, or whose time, size or path is malformed
(non-finite or out-of-range numbers included), are skipped and counted. Nothing is opened
or changed.
"""

from __future__ import annotations

import dataclasses
import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from storage_advisor.core.models import DriveType
from storage_advisor.platform import volume
from storage_advisor.trash.audit import read_audit
from storage_advisor.trash.guard import path_lexists

__all__ = ["ORPHANED", "History", "HistoryEntry", "is_bin_item_path", "load_history"]

#: ``reason`` of a ``before`` record that never got its ``after``.
ORPHANED = "orphaned"
#: Upper bound for audit times (year 3000; ``time.localtime`` handles it on Windows).
_MAX_TIME = 32_503_680_000.0
_MAX_SIZE = 1 << 62
_BIN_ITEM = re.compile(r"[A-Za-z]:\\\$Recycle\.Bin\\S-1-[0-9-]+\\\$R[^\\/:*?\"<>|]*", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class HistoryEntry:
    time: float
    handle: str
    path: str
    outcome: str
    reason: str | None
    size: int
    rule_ids: tuple[str, ...]
    recycle_path: str | None
    in_bin: bool | None
    """True/False for recycled items whose ``$R`` path could be probed, None otherwise."""


@dataclass(frozen=True, slots=True)
class History:
    entries: list[HistoryEntry]
    skipped: int
    """Malformed lines left out."""


def _drive_fixed(root: str) -> bool:
    return volume.drive_type(root) is DriveType.FIXED


def is_bin_item_path(path: str, drive_fixed: Callable[[str], bool] = _drive_fixed) -> bool:
    r"""``X:\$Recycle.Bin\<SID>\$R...`` on a local fixed drive (pure shape check first)."""
    return _BIN_ITEM.fullmatch(path) is not None and drive_fixed(path[:3])


def _entry(rec: dict[str, Any]) -> HistoryEntry | None:
    t = rec.get("time")
    size = rec.get("size", 0)
    path = rec.get("path")
    if isinstance(t, bool) or not isinstance(t, (int, float)) or not math.isfinite(t):
        return None
    if not 0 <= t <= _MAX_TIME:
        return None
    if isinstance(size, bool) or not isinstance(size, int) or not 0 <= size <= _MAX_SIZE:
        return None
    if not isinstance(path, str) or not path:
        return None
    rp = rec.get("recycle_path")
    reason = rec.get("reason")
    rules = rec.get("rule_ids")
    outcome = rec.get("outcome")
    return HistoryEntry(
        time=float(t),
        handle=str(rec.get("handle", "")),
        path=path,
        outcome=outcome if isinstance(outcome, str) else "",
        reason=reason if isinstance(reason, str) else None,
        size=size,
        rule_ids=tuple(str(r) for r in rules) if isinstance(rules, list) else (),
        recycle_path=rp if isinstance(rp, str) and rp else None,
        in_bin=None,
    )


def load_history(
    data_dir: Path,
    *,
    lexists: Callable[[str], bool] = path_lexists,
    drive_fixed: Callable[[str], bool] = _drive_fixed,
    limit: int | None = None,
) -> History:
    """Entries of ``data_dir/audit.jsonl``, newest first (at most ``limit``)."""
    records, skipped = read_audit(data_dir)
    open_items: dict[tuple[object, object], HistoryEntry] = {}
    out: list[HistoryEntry] = []
    for rec in records:
        event = rec.get("event")
        if event not in ("before", "after"):
            skipped += 1
            continue
        entry = _entry(rec)
        if entry is None:
            skipped += 1
            continue
        key = (rec.get("batch"), rec.get("seq"))
        if event == "before":
            open_items[key] = entry
            continue
        open_items.pop(key, None)
        in_bin = None
        if (
            entry.outcome == "recycled"
            and entry.recycle_path is not None
            and is_bin_item_path(entry.recycle_path, drive_fixed)
        ):
            in_bin = lexists(entry.recycle_path)
        out.append(dataclasses.replace(entry, in_bin=in_bin))
    for entry in open_items.values():
        out.append(dataclasses.replace(entry, outcome="interrupted", reason=ORPHANED))
    out.reverse()  # newest first; equal times keep the reverse file order
    out.sort(key=lambda e: e.time, reverse=True)
    return History(out if limit is None else out[:limit], skipped)
