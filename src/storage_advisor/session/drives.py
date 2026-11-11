"""The drive picker of the whole-drive flow, UI-neutral (ADR-0011).

:func:`drive_choices` wraps ``platform.drives.list_drives`` with the texts a front end
shows (``"Local Disk (C:)"``, why a drive is not offered) and the current completed scan
of each drive root, if there is one. Same threading and timeout contract as
``platform.drives.list_drives``: it blocks for up to ``timeout_s``, so run it on a worker
thread. Non-Windows: an empty list.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from storage_advisor.core import paths
from storage_advisor.core.models import ScanRow
from storage_advisor.core.text import clean
from storage_advisor.locales import tr
from storage_advisor.platform import drives as _drives
from storage_advisor.platform.drives import DriveApi, DriveInfo, DriveStatus
from storage_advisor.store import queries
from storage_advisor.store.schema import open_scan_db

__all__ = ["DriveChoice", "current_drive_scans", "drive_choices", "drive_name", "status_text"]


@dataclass(frozen=True, slots=True)
class DriveChoice:
    info: DriveInfo
    name: str
    """``"Local Disk (C:)"`` or ``"Games (D:)"``."""
    status: str
    """Localized: "Can be scanned" or why the drive is not offered."""
    last_scan: ScanRow | None = None
    """The current completed scan of this drive root, if any."""

    @property
    def scannable(self) -> bool:
        return self.info.scannable


def drive_name(info: DriveInfo, lang: str) -> str:
    label = clean(info.label) if info.label.strip() else tr(lang, "drives.local_disk")
    return tr(lang, "drives.name", label=label, letter=info.letter)


def status_text(info: DriveInfo, lang: str) -> str:
    key = f"drives.status.{info.status.value}"
    if info.status is DriveStatus.UNSUPPORTED_FS:
        return tr(lang, key, fs=clean(info.fs_name) or "?")
    if info.status is DriveStatus.UNAVAILABLE:
        return tr(lang, key, detail=clean(info.detail) or "?")
    return tr(lang, key)


def current_drive_scans(db_path: Path, roots: Sequence[str]) -> dict[str, ScanRow]:
    """``{root: current completed scan}`` for the drive roots that have one (no lock;
    an absent or unreadable ``scan.db`` gives an empty map)."""
    try:
        conn = open_scan_db(db_path, readonly=True)
    except Exception:  # no scan.db yet, or unusable: nothing scanned
        return {}
    try:
        out: dict[str, ScanRow] = {}
        for root in roots:
            row = queries.current_scan(conn, paths.key_from_canonical(root))
            if row is not None:
                out[root] = row
        return out
    except Exception:
        return {}
    finally:
        conn.close()


def drive_choices(
    lang: str,
    *,
    api: DriveApi | None = None,
    timeout_s: float = _drives.DEFAULT_PROBE_TIMEOUT_S,
    db_path: Path | None = None,
    lister: Callable[..., list[DriveInfo]] | None = None,
) -> list[DriveChoice]:
    """Every fixed drive with its display texts (see module docstring)."""
    listed = (lister or _drives.list_drives)(api, timeout_s=timeout_s)
    scans = current_drive_scans(db_path, [d.root for d in listed]) if db_path else {}
    return [
        DriveChoice(d, drive_name(d, lang), status_text(d, lang), scans.get(d.root)) for d in listed
    ]
