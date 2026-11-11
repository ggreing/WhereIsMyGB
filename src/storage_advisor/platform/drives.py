r"""Local fixed drives offered for a whole-drive scan (ADR-0011, DESIGN §4.1). Read-only.

Two steps with different costs:

* :func:`letter_roots`: the ``GetLogicalDrives`` bitmask, the only call made on the
  caller's thread.
* :func:`probe_drive`, one per letter inside the deadline: ``GetDriveTypeW`` (only
  ``DRIVE_FIXED`` letters are kept: no removable, optical, RAM or network drives; it does
  not contact a network share, but a third-party virtual drive may still answer slowly),
  then ``GetVolumeInformationW`` (label, file system) with ``GetDiskFreeSpaceW``,
  ``GetDiskFreeSpaceExW`` (free and total bytes, through ``shutil.disk_usage``),
  ``QueryDosDeviceW`` (SUBST aliases) and the seek-penalty probe of ``platform.media``.
  These talk to the volume, so a failing disk or a virtual drive can make them slow or
  hang.

Scannable drives are the fixed NTFS / ReFS volumes that are not SUBST aliases. Every
other fixed drive is still reported, with :class:`DriveStatus` saying why it is not
offered (``unsupported_fs`` for e.g. a FAT32 / exFAT partition or a virtual cloud drive
whose file system is not NTFS, ``subst``, ``unavailable`` when the volume cannot be
queried, e.g. a locked BitLocker volume, or when ``QueryDosDeviceW`` fails so a SUBST
alias cannot be ruled out, ``timeout``). Nothing is hidden silently. A letter whose probe
did not finish is reported as ``timeout`` even though its type is unknown then.

**Threading and timeout contract.** :func:`list_drives` blocks its caller for at most
about ``timeout_s`` seconds (plus the cheap enumeration): call it from a worker thread
(the GUI runs it in a ``QThread``), never from the UI thread. Each drive is probed on its
own daemon thread; the probes run concurrently and share one deadline. A drive whose
probe has not finished by then is reported with ``status=timeout``; its thread is
abandoned (it is a daemon, so it never keeps the process alive) and, while it is still
stuck, a later :func:`list_drives` does not start a second probe of the same drive but
reports it as ``timeout`` at once. :func:`probe_drive` itself has no timeout; use it only
on a thread that may block.

Non-Windows platforms have no drive letters: :func:`list_drives` returns an empty list
there (the GUI offers folder scans instead). Every system call goes through a
:class:`DriveApi`, so tests inject fakes and never enumerate the real machine.
"""

from __future__ import annotations

import dataclasses
import enum
import os
import string
import sys
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from storage_advisor.core.models import DriveType, FsType, Media, VolumeInfo

__all__ = [
    "DEFAULT_PROBE_TIMEOUT_S",
    "SCANNABLE_FS",
    "DriveApi",
    "DriveInfo",
    "DriveStatus",
    "letter_roots",
    "list_drives",
    "probe_drive",
    "scannable_drives",
    "system_api",
]

#: Total time :func:`list_drives` waits for the per-drive probes.
DEFAULT_PROBE_TIMEOUT_S = 5.0
#: File systems a whole-drive scan is offered for (the Recycle Bin executor accepts only
#: these too, DESIGN §7.1 step 5).
SCANNABLE_FS: frozenset[FsType] = frozenset({FsType.NTFS, FsType.REFS})


class DriveStatus(enum.StrEnum):
    OK = "ok"
    UNSUPPORTED_FS = "unsupported_fs"
    """Not NTFS / ReFS (FAT32, exFAT, a virtual drive of a cloud client...)."""
    SUBST = "subst"
    """A ``SUBST`` alias of a folder on another drive (scanning it would count twice)."""
    UNAVAILABLE = "unavailable"
    """The volume could not be queried (locked BitLocker volume, failing disk...)."""
    TIMEOUT = "timeout"
    """The probe did not finish in time (see the module docstring)."""


@dataclass(frozen=True, slots=True)
class DriveInfo:
    """One fixed drive letter."""

    root: str
    r"""``"C:\\"``."""
    letter: str
    """``"C"``."""
    status: DriveStatus
    label: str = ""
    fs_name: str = ""
    fs_type: FsType = FsType.UNKNOWN
    total_bytes: int | None = None
    free_bytes: int | None = None
    is_system: bool = False
    """The drive of ``%SystemDrive%`` (where Windows is installed)."""
    media: Media = Media.UNKNOWN
    detail: str = ""
    """The file system name, the SUBST target or the error text behind ``status``."""

    @property
    def scannable(self) -> bool:
        return self.status is DriveStatus.OK

    @property
    def used_bytes(self) -> int | None:
        if self.total_bytes is None or self.free_bytes is None:
            return None
        return max(0, self.total_bytes - self.free_bytes)


@dataclass(frozen=True, slots=True)
class DriveApi:
    """The system calls behind this module (fakes in tests)."""

    logical_drives: Callable[[], int]
    """``GetLogicalDrives``: bit 0 is A:, bit 25 is Z:."""
    drive_type: Callable[[str], DriveType]
    volume_info: Callable[[str], VolumeInfo]
    """Raises ``OSError`` when the volume cannot be queried."""
    disk_free: Callable[[str], tuple[int, int]]
    """``(free, total)`` bytes; raises ``OSError``."""
    dos_device: Callable[[str], str | None]
    r"""``QueryDosDeviceW("X:")`` target (``\??\...`` for SUBST), None on failure."""
    media: Callable[[str], Media]
    """Never raises (``Media.UNKNOWN`` on failure)."""
    system_drive: Callable[[], str | None]
    """``%SystemDrive%`` (``"C:"``) or None."""


def _is_windows() -> bool:
    """``sys.platform == "win32"`` (a call, so tests can stand in another platform)."""
    return sys.platform == "win32"


def _env_system_drive() -> str | None:
    value = os.environ.get("SYSTEMDRIVE", "").strip()
    return value or None


def _sys_logical_drives() -> int:
    if sys.platform == "win32":
        from storage_advisor.platform import _win32

        return int(_win32.GetLogicalDrives())
    else:
        return 0


def _sys_drive_type(root: str) -> DriveType:
    from storage_advisor.platform import volume

    return volume.drive_type(root)


def _sys_volume_info(root: str) -> VolumeInfo:
    from storage_advisor.platform import volume

    return volume.volume_info(root)


def _sys_disk_free(root: str) -> tuple[int, int]:
    from storage_advisor.platform import volume

    return volume.disk_free(root)


def _sys_dos_device(drive: str) -> str | None:
    from storage_advisor.platform import volume

    return volume.query_dos_device(drive)


def _sys_media(root: str) -> Media:
    from storage_advisor.platform import media

    return media.detect_media(root)


def system_api() -> DriveApi:
    """The real Windows calls (``platform._win32``, ``platform.volume``,
    ``platform.media``). Each field looks its ``_sys_*`` function up when it is called, so
    an api built earlier still goes through whatever the module holds then (the test
    suite replaces those functions with ones that fail)."""
    return DriveApi(
        logical_drives=lambda: _sys_logical_drives(),
        drive_type=lambda root: _sys_drive_type(root),
        volume_info=lambda root: _sys_volume_info(root),
        disk_free=lambda root: _sys_disk_free(root),
        dos_device=lambda drive: _sys_dos_device(drive),
        media=lambda root: _sys_media(root),
        system_drive=_env_system_drive,
    )


_SUBST_PREFIX = r"\??" + "\\"


def letter_roots(api: DriveApi) -> list[str]:
    r"""``["C:\\", "D:\\", ...]``: every letter set in ``GetLogicalDrives`` (any drive type),
    in letter order. This is the only call made on the caller's thread."""
    mask = api.logical_drives()
    return [f"{c}:\\" for i, c in enumerate(string.ascii_uppercase) if mask & (1 << i)]


def probe_drive(root: str, api: DriveApi) -> DriveInfo | None:
    """Type, label, file system, sizes, medium and scan status of the drive ``root``;
    None when it is not a fixed drive.

    Synchronous and without a timeout (see the module docstring). Never raises for a probe
    failure: the drive is reported as ``unavailable`` instead. A SUBST check that cannot
    be answered (``QueryDosDeviceW`` fails) also makes the drive ``unavailable``: a drive
    that might be an alias is never offered.
    """
    if api.drive_type(root) is not DriveType.FIXED:
        return None
    letter = root[0].upper()
    system = (api.system_drive() or "").strip().upper()[:1]
    is_system = system == letter
    try:
        info = api.volume_info(root)
    except OSError as exc:
        return DriveInfo(
            root,
            letter,
            DriveStatus.UNAVAILABLE,
            is_system=is_system,
            detail=exc.strerror or str(exc),
        )
    try:
        free, total = api.disk_free(root)
    except OSError:
        free_opt: int | None = None
        total_opt: int | None = None
    else:
        free_opt, total_opt = free, total
    base = DriveInfo(
        root,
        letter,
        DriveStatus.OK,
        label=info.label,
        fs_name=info.fs_name,
        fs_type=info.fs_type,
        total_bytes=total_opt,
        free_bytes=free_opt,
        is_system=is_system,
        detail=info.fs_name,
    )
    device = api.dos_device(root[:2])
    if device is None:
        return dataclasses.replace(
            base, status=DriveStatus.UNAVAILABLE, detail="QueryDosDeviceW failed"
        )
    if device.startswith(_SUBST_PREFIX):
        return dataclasses.replace(base, status=DriveStatus.SUBST, detail=device)
    if info.fs_type not in SCANNABLE_FS:
        return dataclasses.replace(base, status=DriveStatus.UNSUPPORTED_FS)
    return dataclasses.replace(base, media=api.media(root))


# Probes still running after their deadline, by root: never started twice.
_inflight: set[str] = set()
_inflight_lock = threading.Lock()


def _timed_out(root: str) -> DriveInfo:
    return DriveInfo(root, root[0].upper(), DriveStatus.TIMEOUT, detail="probe did not finish")


def list_drives(
    api: DriveApi | None = None,
    *,
    timeout_s: float = DEFAULT_PROBE_TIMEOUT_S,
    clock: Callable[[], float] = time.monotonic,
) -> list[DriveInfo]:
    """Every fixed drive with its probe result, in letter order (see the module docstring
    for the threading and timeout contract).

    ``api`` defaults to :func:`system_api`; without one, non-Windows platforms return an
    empty list.
    """
    if api is None:
        if not _is_windows():
            return []
        api = system_api()
    roots = letter_roots(api)
    results: dict[str, DriveInfo | None] = {}
    threads: list[tuple[str, threading.Thread]] = []

    def run(root: str) -> None:
        try:
            results[root] = probe_drive(root, api)
        except Exception as exc:  # a broken probe never takes the list down
            results[root] = DriveInfo(
                root, root[0].upper(), DriveStatus.UNAVAILABLE, detail=str(exc)
            )
        finally:
            with _inflight_lock:
                _inflight.discard(root)

    for root in roots:
        with _inflight_lock:
            if root in _inflight:
                continue  # a previous probe of this drive is still stuck
            _inflight.add(root)
        t = threading.Thread(target=run, args=(root,), name=f"stadv-drive-{root[0]}", daemon=True)
        threads.append((root, t))
        t.start()
    deadline = clock() + max(0.0, timeout_s)
    for _root, t in threads:
        t.join(max(0.0, deadline - clock()))
    out: list[DriveInfo] = []
    for root in roots:
        if root not in results:
            out.append(_timed_out(root))  # its type is unknown too: still reported
            continue
        found = results[root]
        if found is not None:
            out.append(found)
    return out


def scannable_drives(drives: Sequence[DriveInfo]) -> list[DriveInfo]:
    """The drives a whole-drive scan may be started for."""
    return [d for d in drives if d.scannable]
