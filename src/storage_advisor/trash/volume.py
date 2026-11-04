r"""Volume pre-flight and Recycle Bin capacity (DESIGN §7.1 step 5, §7.3 plan line).

For each canonical target path, in this order (any failure refuses the item):

1. the path is shorter than 260 characters (M0-S1 E4b);
2. ``GetVolumePathNameW`` succeeds and returns a pure drive root ``X:\`` (folder mounts,
   letterless volumes and SUBST directories, whose "volume path" is the directory
   itself, fail here);
3. ``GetVolumeNameForVolumeMountPointW`` of that root succeeds;
4. ``QueryDosDeviceW("X:")`` succeeds and does not start with ``\??\`` (SUBST, also when
   it points to a local folder);
5. the drive is ``DRIVE_FIXED`` and the file system NTFS or ReFS;
6. the ``NoRecycleFiles`` policy is off (HKCU and HKLM); a registry value of the wrong
   type (``NoRecycleFiles``, ``NukeOnDelete``, ``MaxCapacity``, ``RecycleBinSize``) is
   unknown and refuses the volume (``policy_unknown``);
7. the volume's BitBucket ``NukeOnDelete`` is not set and ``MaxCapacity`` is known
   (〔M3 구현 결정〕 a volume without a ``MaxCapacity`` value is refused rather than
   assuming a default);
8. ``SHQueryRecycleBinW`` reports the current usage of that volume's bin (a success says
   nothing about whether an item will really be recycled; it only gives the usage);
9. the item's size, added to everything already admitted on that volume in this run,
   fits into ``effective capacity - usage``, where the effective capacity is
   ``MaxCapacity`` MB, lowered to ``RecycleBinSize`` percent of the volume (the smaller
   of the HKCU and HKLM values) when that policy is set. Otherwise Windows would push
   older bin items out (a permanent delete).

Volume facts are probed once per drive root and cached for the run.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from storage_advisor.core.models import DriveType, FsType, VolumeInfo
from storage_advisor.platform import recycle, volume
from storage_advisor.platform.recycle import BinSettings
from storage_advisor.trash.model import MAX_PATH_CHARS, Reason, utf16_len

__all__ = ["BinState", "VolumeGate", "VolumeProbe"]

_DRIVE_ROOT = re.compile(r"[A-Za-z]:\\")
_MIB = 1024 * 1024


def _disk_total(root: str) -> int:
    return volume.disk_free(root)[1]


@dataclass(frozen=True, slots=True)
class VolumeProbe:
    """System probes used by :class:`VolumeGate` (tests replace every field)."""

    volume_path_name: Callable[[str], str] = volume.volume_path_name
    volume_guid: Callable[[str], str | None] = volume.volume_guid_for_root
    query_dos_device: Callable[[str], str | None] = volume.query_dos_device
    drive_type: Callable[[str], DriveType] = volume.drive_type
    volume_info: Callable[[str], VolumeInfo] = volume.volume_info
    disk_total: Callable[[str], int] = _disk_total
    bin_settings: Callable[[str], BinSettings] = recycle.bin_settings
    no_recycle_files: Callable[[], bool] = recycle.no_recycle_files
    size_policy: Callable[[], int | None] = recycle.recycle_bin_size_policy
    bin_usage: Callable[[str], int | None] = recycle.bin_usage


@dataclass(slots=True)
class BinState:
    """One usable volume: its Recycle Bin capacity, usage and what this run admitted."""

    root: str
    guid: str
    capacity: int
    used: int
    admitted: int = 0

    @property
    def remaining(self) -> int:
        return max(0, self.capacity - self.used - self.admitted)


class _VolumeRefused(Exception):
    def __init__(self, reason: Reason, detail: str = "") -> None:
        super().__init__(reason.value)
        self.reason = reason
        self.detail = detail


@dataclass(slots=True)
class VolumeGate:
    """Step 5 for a batch: :meth:`admit` each item in execution order."""

    probe: VolumeProbe = field(default_factory=VolumeProbe)
    _roots: dict[str, BinState | _VolumeRefused] = field(default_factory=dict)

    def state(self, path: str) -> BinState | tuple[Reason, str]:
        """The bin of the volume holding ``path``, or ``(reason, detail)`` when refused."""
        try:
            root = self.probe.volume_path_name(path)
        except OSError as exc:
            return Reason.VOLUME_UNKNOWN, str(exc)
        if not _DRIVE_ROOT.fullmatch(root):
            return Reason.NOT_DRIVE_ROOT, root
        cached = self._roots.get(root.upper())
        if cached is None:
            try:
                cached = self._probe_root(root)
            except _VolumeRefused as r:
                cached = r
            self._roots[root.upper()] = cached
        if isinstance(cached, _VolumeRefused):
            return cached.reason, cached.detail
        return cached

    def _probe_root(self, root: str) -> BinState:
        p = self.probe
        guid = p.volume_guid(root)
        if guid is None:
            raise _VolumeRefused(Reason.NO_VOLUME_GUID, root)
        device = p.query_dos_device(root[:2])
        if device is None:
            raise _VolumeRefused(Reason.VOLUME_UNKNOWN, f"QueryDosDevice({root[:2]}) failed")
        if device.startswith("\\??\\"):
            raise _VolumeRefused(Reason.SUBST, device)
        kind = p.drive_type(root)
        if kind is not DriveType.FIXED:
            raise _VolumeRefused(Reason.NOT_FIXED, kind.name)
        try:
            info = p.volume_info(root)
        except OSError as exc:
            raise _VolumeRefused(Reason.VOLUME_UNKNOWN, str(exc)) from None
        if info.fs_type not in (FsType.NTFS, FsType.REFS):
            raise _VolumeRefused(Reason.UNSUPPORTED_FS, info.fs_name)
        try:
            no_recycle = p.no_recycle_files()
            settings = p.bin_settings(guid)
            percent = p.size_policy()
        except ValueError as exc:  # a value of the wrong type: unknown, fail closed
            raise _VolumeRefused(Reason.POLICY_UNKNOWN, str(exc)) from None
        if no_recycle:
            raise _VolumeRefused(Reason.NO_RECYCLE_POLICY)
        if settings.nuke_on_delete:
            raise _VolumeRefused(Reason.NUKE_ON_DELETE, root)
        if settings.max_capacity_mb is None:
            raise _VolumeRefused(Reason.CAPACITY_UNKNOWN, f"no MaxCapacity for {root}")
        capacity = settings.max_capacity_mb * _MIB
        if percent is not None:
            try:
                total = p.disk_total(root)
            except OSError as exc:
                raise _VolumeRefused(Reason.CAPACITY_UNKNOWN, str(exc)) from None
            capacity = min(capacity, total * percent // 100)
        used = p.bin_usage(root)
        if used is None:
            raise _VolumeRefused(Reason.CAPACITY_UNKNOWN, f"SHQueryRecycleBinW({root}) failed")
        return BinState(root=root, guid=guid, capacity=capacity, used=used)

    def admit(self, path: str, size: int) -> tuple[Reason, str] | None:
        """Admit ``size`` bytes at ``path``; return ``(reason, detail)`` when refused."""
        if utf16_len(path) >= MAX_PATH_CHARS:
            return Reason.PATH_TOO_LONG, str(utf16_len(path))
        st = self.state(path)
        if not isinstance(st, BinState):
            return st
        if size > st.remaining:
            return Reason.BIN_CAPACITY, f"{size} > {st.remaining} bytes left in {st.root}"
        st.admitted += size
        return None

    def volumes(self) -> list[BinState]:
        """Every usable volume probed so far (for the plan line)."""
        return [v for v in self._roots.values() if isinstance(v, BinState)]
