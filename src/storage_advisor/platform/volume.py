r"""Read-only volume probes (DESIGN §4.1, §7.1 step 5). Owner: platform agent.

Windows: ``ctypes`` bindings from the private :mod:`storage_advisor.platform._win32`
module (own ``WinDLL`` instance, explicit prototypes), not pywin32. Every function
documents its non-Windows fallback and the module imports cleanly on Linux/macOS. Nothing
here changes system state.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

from storage_advisor.core.models import DriveType, FsType, VolumeInfo
from storage_advisor.core.paths import from_extended

__all__ = [
    "disk_free",
    "drive_type",
    "is_subst_drive",
    "query_dos_device",
    "volume_guid_for_root",
    "volume_info",
    "volume_path_name",
]

_MAX_PATH = 260

# File systems treated as remote by the POSIX fallbacks (``/proc/self/mounts`` type field).
_REMOTE_FS_TYPES = frozenset(
    {
        "9p",
        "afs",
        "ceph",
        "cifs",
        "davfs",
        "fuse.rclone",
        "fuse.sshfs",
        "glusterfs",
        "ncpfs",
        "nfs",
        "nfs4",
        "smb3",
        "smbfs",
        "sshfs",
    }
)


def _with_sep(root: str) -> str:
    return root if root.endswith(("\\", "/")) else root + "\\"


def _drive_letter(drive: str) -> str | None:
    """Return ``"X:"`` for ``"x:"``, ``"X:\\"`` or ``"X:\\any\\path"``; None otherwise."""
    if len(drive) >= 2 and drive[0].isascii() and drive[0].isalpha() and drive[1] == ":":
        return drive[0].upper() + ":"
    return None


def _posix_mount_fstype(path: str) -> str | None:
    """Return the ``/proc/self/mounts`` file system type of the mount holding ``path``.

    Linux only (None elsewhere or on any failure). Picks the longest mount point that is
    the path itself or one of its ancestors.
    """
    try:
        target = os.path.realpath(path)
        text = Path("/proc/self/mounts").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    best: tuple[int, str] | None = None
    for line in text.splitlines():
        fields = line.split()
        if len(fields) < 3:
            continue
        mount = fields[1].replace("\\040", " ")
        prefix = mount if mount.endswith("/") else mount + "/"
        if (target == mount or target.startswith(prefix)) and (
            best is None or len(mount) > best[0]
        ):
            best = (len(mount), fields[2])
    return best[1] if best else None


def _posix_is_remote(path: str) -> bool:
    fstype = _posix_mount_fstype(path)
    return fstype is not None and fstype.casefold() in _REMOTE_FS_TYPES


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    from storage_advisor.platform import _win32 as _w

    _ERROR_INSUFFICIENT_BUFFER = 122

    def _win_volume_path_name(path: str) -> str:
        # Short paths are passed as given (M0-S1 facts were measured that way); long ones
        # need the \\?\ form, which is stripped again from the result.
        query = _w.api_path(path) if len(path) >= _MAX_PATH else path
        extended = query != path
        size = max(len(query) + 64, _MAX_PATH + 1)
        buf = ctypes.create_unicode_buffer(size)
        if not _w.GetVolumePathNameW(query, buf, size):
            raise _w.last_error()
        out = buf.value
        if extended:
            out = from_extended(out)
        out = _with_sep(out)
        if len(out) == 3 and _drive_letter(out) is not None:
            out = out[0].upper() + out[1:]  # the API echoes the caller's drive-letter case
        return out

    def _win_volume_guid(root: str) -> str | None:
        buf = ctypes.create_unicode_buffer(64)
        if not _w.GetVolumeNameForVolumeMountPointW(_with_sep(root), buf, 64):
            return None
        return buf.value or None

    def _win_volume_info(root: str) -> VolumeInfo:
        r = _with_sep(root)
        label = ctypes.create_unicode_buffer(_MAX_PATH + 1)
        fs_name = ctypes.create_unicode_buffer(_MAX_PATH + 1)
        serial = wintypes.DWORD()
        max_component = wintypes.DWORD()
        flags = wintypes.DWORD()
        ok = _w.GetVolumeInformationW(
            r,
            label,
            _MAX_PATH + 1,
            ctypes.byref(serial),
            ctypes.byref(max_component),
            ctypes.byref(flags),
            fs_name,
            _MAX_PATH + 1,
        )
        if not ok:
            raise _w.last_error()
        sectors = wintypes.DWORD()
        bytes_per_sector = wintypes.DWORD()
        free_clusters = wintypes.DWORD()
        total_clusters = wintypes.DWORD()
        ok = _w.GetDiskFreeSpaceW(
            r,
            ctypes.byref(sectors),
            ctypes.byref(bytes_per_sector),
            ctypes.byref(free_clusters),
            ctypes.byref(total_clusters),
        )
        if not ok:
            raise _w.last_error()
        return VolumeInfo(
            fs_name=fs_name.value,
            fs_type=FsType.from_name(fs_name.value),
            serial=int(serial.value),
            cluster_size=int(sectors.value) * int(bytes_per_sector.value),
            fs_flags=int(flags.value),
            label=label.value,
        )

    def _win_query_dos_device(name: str) -> str | None:
        size = 1024
        while size <= 65536:
            buf = ctypes.create_unicode_buffer(size)
            n = _w.QueryDosDeviceW(name, buf, size)
            if n:
                return buf.value or None  # first NUL-terminated target
            if ctypes.get_last_error() != _ERROR_INSUFFICIENT_BUFFER:
                return None
            size *= 4
        return None


def volume_path_name(path: str) -> str:
    r"""Return ``GetVolumePathNameW(path)`` with a trailing separator (e.g. ``C:\``).

    M0-S1 facts: fails with ERROR_INVALID_PARAMETER (87) for SUBST drive roots and SUBST
    file paths, and returns the directory itself for SUBST directory paths. Callers decide
    what a non-drive-root result means; this function only reports it. A drive-root result
    has its letter upper-cased (the API echoes the input's case). Paths of
    ``MAX_PATH`` characters or more are queried in ``\\?\`` form and the prefix is removed
    from the result.

    POSIX: the nearest ancestor for which ``os.path.ismount`` is true (with a trailing
    ``/``).

    Raises:
        OSError: if the API fails (``winerror`` preserved).
    """
    if sys.platform == "win32":
        return _win_volume_path_name(path)
    else:
        cur = os.path.abspath(path)  # noqa: PTH100
        while not os.path.ismount(cur):
            parent = os.path.dirname(cur)  # noqa: PTH120
            if parent == cur:
                break
            cur = parent
        return cur if cur.endswith("/") else cur + "/"


def volume_guid_for_root(root: str) -> str | None:
    r"""Return ``GetVolumeNameForVolumeMountPointW(root)`` (``\\?\Volume{GUID}\``) or None.

    ``root`` should end with a separator (one is appended if missing). Returns None on any
    failure (SUBST roots fail with 87). POSIX: always None.
    """
    if sys.platform == "win32":
        return _win_volume_guid(root)
    else:
        return None


def volume_info(root: str) -> VolumeInfo:
    """Return file system name/type, serial, flags, label and cluster size of a volume root.

    Windows: ``GetVolumeInformationW`` + ``GetDiskFreeSpaceW`` (sectors per cluster x bytes
    per sector). POSIX: ``fs_name`` from ``/proc/self/mounts`` on Linux (else
    ``"unknown"``), ``fs_type=FsType.UNKNOWN`` unless the name maps to a known family,
    ``serial=None``, ``cluster_size=os.statvfs(root).f_frsize`` (or ``f_bsize``).

    Raises:
        OSError: if the volume cannot be queried.
    """
    if sys.platform == "win32":
        return _win_volume_info(root)
    else:
        st = os.statvfs(root)
        cluster = int(st.f_frsize or st.f_bsize)
        name = _posix_mount_fstype(root) or "unknown"
        fs_type = FsType.from_name(name)
        if fs_type is FsType.OTHER and name == "unknown":
            fs_type = FsType.UNKNOWN
        return VolumeInfo(fs_name=name, fs_type=fs_type, serial=None, cluster_size=cluster)


def drive_type(root: str) -> DriveType:
    """Return ``GetDriveTypeW(root)``. A missing trailing separator is added.

    POSIX: ``DriveType.REMOTE`` for network file systems listed in ``/proc/self/mounts``
    (Linux), ``DriveType.FIXED`` for other existing local mounts (best effort),
    ``DriveType.UNKNOWN`` if unsure. Never raises.
    """
    if sys.platform == "win32":
        try:
            value = int(_w.GetDriveTypeW(_with_sep(root)))
            return DriveType(value)
        except (ValueError, OSError, ctypes.ArgumentError):
            return DriveType.UNKNOWN
    else:
        try:
            if _posix_is_remote(root):
                return DriveType.REMOTE
            os.statvfs(root)
        except (OSError, ValueError):
            return DriveType.UNKNOWN
        return DriveType.FIXED


def query_dos_device(drive: str) -> str | None:
    r"""Return the first target of ``QueryDosDeviceW(drive)`` for ``"X:"``.

    Examples: ``\Device\HarddiskVolume3``; SUBST drives give ``\??\C:\some\dir``. Input
    with a trailing separator or a longer path is reduced to its ``X:`` drive. Returns None
    on failure, for non-drive input and on POSIX.
    """
    letter = _drive_letter(drive)
    if letter is None:
        return None
    if sys.platform == "win32":
        return _win_query_dos_device(letter)
    else:
        return None


def is_subst_drive(drive: str) -> bool:
    r"""Return True if ``query_dos_device(drive)`` starts with ``\??\`` (SUBST, M0-S1 A4).

    Accepts ``"X:"``, ``"X:\\"`` or any path starting with a drive letter. False for UNC,
    on failure, and on POSIX.
    """
    target = query_dos_device(drive)
    return target is not None and target.startswith("\\??\\")


def disk_free(path: str) -> tuple[int, int]:
    """Return ``(free_bytes, total_bytes)`` for the volume holding ``path``.

    Uses ``shutil.disk_usage`` (free = bytes available to the caller) on every platform.

    Raises:
        OSError: if the path cannot be queried.
    """
    usage = shutil.disk_usage(path)
    return int(usage.free), int(usage.total)
