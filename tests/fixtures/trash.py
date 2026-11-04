r"""Fakes for the recycle-bin executor tests: nothing here touches the real Recycle Bin,
the registry or any COM object.

* :func:`item` builds an :class:`~storage_advisor.trash.model.Item` without a database.
* :class:`FakeFs` is an in-memory tree for ``trash.guard.FsProbe`` (Windows-style paths).
* :func:`volume_probe` returns a ``trash.volume.VolumeProbe`` describing a healthy C: NTFS
  volume; tests override single fields with ``dataclasses.replace``.
* :class:`FakeRecycler` stands in for ``ShellRecycler`` (records paths, removes them from a
  ``FakeFs`` and reports a ``$R`` path, or replays a scripted ``ShellResult``).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

from storage_advisor.core import paths
from storage_advisor.core.attrs import (
    FILE_ATTRIBUTE_ARCHIVE,
    FILE_ATTRIBUTE_DIRECTORY,
)
from storage_advisor.core.models import DriveType, FsType, VolumeInfo
from storage_advisor.platform.fileid import ListedEntry
from storage_advisor.platform.recycle import BinSettings
from storage_advisor.rules import keys
from storage_advisor.store.queries import FindingRow, TargetRow
from storage_advisor.trash.guard import FsProbe
from storage_advisor.trash.model import Item
from storage_advisor.trash.service import CleanRuntime
from storage_advisor.trash.shellop import ShellResult
from storage_advisor.trash.volume import VolumeProbe

__all__ = [
    "BIN",
    "GUID",
    "NOW_S",
    "OLD_NS",
    "FakeFs",
    "FakeRecycler",
    "item",
    "runtime",
    "volume_probe",
]

#: 2026-11-04 00:00 UTC; scans "started" an hour before.
NOW_S = 1_793_750_400
OLD_NS = (NOW_S - 400 * 86_400) * 1_000_000_000
GUID = "\\\\?\\Volume{11111111-2222-3333-4444-555555555555}\\"
BIN = "C:\\$Recycle.Bin\\S-1-5-21-1-2-3-1001"


def item(
    path: str,
    *,
    kind: str = "dir",
    fid: int = 1,
    rule_ids: tuple[str, ...] = ("dev.pycache",),
    source: str = "rule",
    risk: str = "safe",
    selectable: bool = True,
    default_selected: bool = True,
    sync_root: bool = False,
    bulk_ok: bool = True,
    reclaim: int = 100,
    file_id: str | None = "id-1",
    files: int = 1,
    logical: int = 10,
    alloc: int = 4096,
    newest: int | None = OLD_NS,
    mtime: int | None = OLD_NS,
    started_at: int = NOW_S - 3600,
    action: str = "trash",
    scan_uid: str = "abcdef0123456789",
) -> Item:
    f = FindingRow(
        id=fid,
        target_kind=kind,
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
        block_reason=None,
    )
    t = TargetRow(
        finding=f,
        path_key=paths.key_from_canonical(path),
        file_id=file_id,
        flags=0,
        mtime_ns=mtime,
        agg_files=files,
        agg_logical=logical,
        agg_alloc=alloc,
        newest_mtime_ns=newest,
    )
    return Item(t, scan_uid, started_at)


@dataclass
class FakeFs:
    """In-memory file system. Paths are compared case-insensitively."""

    entries: dict[str, ListedEntry] = field(default_factory=dict)
    kids: dict[str, list[str]] = field(default_factory=dict)
    ids: dict[str, str] = field(default_factory=dict)
    locked: set[str] = field(default_factory=set)
    unreadable: set[str] = field(default_factory=set)
    canon: dict[str, str] = field(default_factory=dict)
    canon_error: set[str] = field(default_factory=set)
    extra: set[str] = field(default_factory=set)
    """Extra paths for ``lexists`` (e.g. protected folders not in the tree)."""
    ticks: list[float] = field(default_factory=lambda: [0.0])
    tick_step: float = 0.0
    now: int = NOW_S * 1_000_000_000

    @staticmethod
    def _k(path: str) -> str:
        return path.casefold().rstrip("\\") or path

    def add(
        self,
        path: str,
        *,
        is_dir: bool = False,
        attrs: int | None = None,
        tag: int = 0,
        size: int = 0,
        mtime: int = OLD_NS,
        file_id: str | None = None,
    ) -> str:
        """Add ``path`` (and its parents as folders)."""
        segs = keys.split_key(path)
        for n in range(2, len(segs)):
            parent = keys.join_key(segs[:n])
            if self._k(parent) not in self.entries:
                self._put(parent, FILE_ATTRIBUTE_DIRECTORY, 0, 0, OLD_NS)
        base = FILE_ATTRIBUTE_DIRECTORY if is_dir else FILE_ATTRIBUTE_ARCHIVE
        self._put(path, base if attrs is None else attrs, tag, size, mtime)
        if file_id is not None:
            self.ids[self._k(path)] = file_id
        return path

    def _put(self, path: str, attrs: int, tag: int, size: int, mtime: int) -> None:
        name = keys.split_key(path)[-1]
        k = self._k(path)
        new = k not in self.entries
        self.entries[k] = ListedEntry(name, attrs, tag, size, mtime)
        parent = keys.parent_key(path)
        if new and parent is not None:
            self.kids.setdefault(self._k(parent), []).append(k)

    def remove(self, path: str) -> None:
        k = self._k(path)
        for child in list(self.kids.get(k, [])):
            self.remove(child)
        self.entries.pop(k, None)
        self.kids.pop(k, None)
        for siblings in self.kids.values():
            if k in siblings:
                siblings.remove(k)

    def entry(self, path: str) -> ListedEntry | None:
        return self.entries.get(self._k(path))

    def listdir(self, path: str) -> list[ListedEntry]:
        k = self._k(path)
        if k in self.unreadable:
            raise PermissionError(5, "Access is denied", path)
        return [self.entries[c] for c in self.kids.get(k, [])]

    def canonical(self, path: str) -> str:
        if self._k(path) in self.canon_error:
            raise FileNotFoundError(2, "not found", path)
        return self.canon.get(self._k(path), path)

    def file_id(self, path: str) -> str | None:
        return self.ids.get(self._k(path))

    def is_locked(self, path: str) -> bool:
        return self._k(path) in self.locked

    def lexists(self, path: str) -> bool:
        k = self._k(path)
        return k in self.entries or k in {self._k(e) for e in self.extra}

    def clock(self) -> float:
        self.ticks[0] += self.tick_step
        return self.ticks[0]

    def probe(self) -> FsProbe:
        return FsProbe(
            entry=self.entry,
            listdir=self.listdir,
            canonical=self.canonical,
            file_id=self.file_id,
            is_locked=self.is_locked,
            lexists=self.lexists,
            clock=self.clock,
            now_ns=lambda: self.now,
        )


def volume_probe(
    *,
    capacity_mb: int | None = 1024,
    used: int | None = 0,
    nuke: bool | None = False,
    no_recycle: bool = False,
    policy: int | None = None,
) -> VolumeProbe:
    """A healthy fixed NTFS ``C:\\`` with a 1 GiB Recycle Bin (overridable)."""
    return VolumeProbe(
        volume_path_name=lambda p: "C:\\",
        volume_guid=lambda r: GUID,
        query_dos_device=lambda d: "\\Device\\HarddiskVolume3",
        drive_type=lambda r: DriveType.FIXED,
        volume_info=lambda r: VolumeInfo("NTFS", FsType.NTFS, 1, 4096),
        disk_total=lambda r: 100 * 1024**3,
        bin_settings=lambda g: BinSettings(capacity_mb, nuke),
        no_recycle_files=lambda: no_recycle,
        size_policy=lambda: policy,
        bin_usage=lambda r: used,
    )


@dataclass
class FakeRecycler:
    """Recycles by removing the path from ``fs`` and adding a ``$R`` entry, unless a
    scripted result is queued for that path."""

    fs: FakeFs
    script: dict[str, ShellResult] = field(default_factory=dict)
    calls: list[str] = field(default_factory=list)
    entered: int = 0
    exited: int = 0

    def recycle(self, path: str) -> ShellResult:
        self.calls.append(path)
        scripted = self.script.get(path)
        if scripted is not None:
            return scripted
        r_path = f"{BIN}\\$R{len(self.calls):06d}"
        self.fs.remove(path)
        self.fs.add(r_path, is_dir=True)
        return ShellResult(performed=True, pre_calls=1, newly_created=r_path)

    @contextmanager
    def context(self) -> Iterator[FakeRecycler]:
        self.entered += 1
        try:
            yield self
        finally:
            self.exited += 1


def runtime(
    fs: FakeFs,
    recycler: FakeRecycler | None = None,
    *,
    volume: VolumeProbe | None = None,
    running: Callable[[], Counter[str]] | None = None,
    elevated: bool = False,
    platform: str = "win32",
) -> CleanRuntime:
    rec = recycler if recycler is not None else FakeRecycler(fs)
    return CleanRuntime(
        fs=fs.probe(),
        volume=volume if volume is not None else volume_probe(),
        recycler=rec.context,
        processes=running if running is not None else Counter,
        elevated=lambda: elevated,
        platform=platform,
    )
