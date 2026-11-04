r"""Storage medium detection (DESIGN §4.1). Owner: platform agent.

Windows method (no admin needed): open the volume (``\\?\Volume{GUID}`` or ``\\.\X:``) with
access 0 -> ``IOCTL_VOLUME_GET_VOLUME_DISK_EXTENTS`` -> for each ``\\.\PhysicalDriveN``
(access 0) ``IOCTL_STORAGE_QUERY_PROPERTY(StorageDeviceSeekPenaltyProperty)``. All extents
without seek penalty -> SSD; any with seek penalty -> HDD; anything else -> UNKNOWN. M1 never
shells out to PowerShell (the ``Get-PhysicalDisk`` fallback of DESIGN §4.1 is not used).
"""

from __future__ import annotations

import os
import struct
import sys
from pathlib import Path

from storage_advisor.core.models import DriveType, Media
from storage_advisor.core.paths import canonical, is_unc
from storage_advisor.platform.volume import (
    _drive_letter,
    drive_type,
    volume_guid_for_root,
    volume_path_name,
)

__all__ = ["detect_media"]

# VOLUME_DISK_EXTENTS: DWORD count, 4 bytes padding, then DISK_EXTENT[] of
# {DWORD DiskNumber; (pad) LARGE_INTEGER StartingOffset; LARGE_INTEGER ExtentLength}.
_EXTENTS_HEADER = 8
_EXTENT_SIZE = 24
# DEVICE_SEEK_PENALTY_DESCRIPTOR: DWORD Version, DWORD Size, BOOLEAN IncursSeekPenalty.
_SEEK_PENALTY_OFFSET = 8


def _parse_disk_extents(raw: bytes, returned: int) -> list[int] | None:
    """Disk numbers from a ``VOLUME_DISK_EXTENTS`` buffer of which ``returned`` bytes are valid.

    Pure (tested on every OS). Returns None for a truncated buffer: fewer than 4 valid bytes,
    or a count that claims more extents than were actually written.
    """
    valid = min(returned, len(raw))
    if valid < 4:
        return None
    (count,) = struct.unpack_from("<I", raw, 0)
    disks: list[int] = []
    for i in range(count):
        offset = _EXTENTS_HEADER + _EXTENT_SIZE * i
        if offset + _EXTENT_SIZE > valid:
            return None
        disks.append(struct.unpack_from("<I", raw, offset)[0])
    return disks


def _parse_seek_penalty(raw: bytes, returned: int) -> bool | None:
    """``IncursSeekPenalty`` from a ``DEVICE_SEEK_PENALTY_DESCRIPTOR`` buffer, or None when
    fewer than 9 valid bytes were returned. Pure (tested on every OS)."""
    if min(returned, len(raw)) < _SEEK_PENALTY_OFFSET + 1:
        return None
    return bool(raw[_SEEK_PENALTY_OFFSET])


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    from storage_advisor.platform import _win32 as _w

    _IOCTL_VOLUME_GET_VOLUME_DISK_EXTENTS = 0x00560000
    _IOCTL_STORAGE_QUERY_PROPERTY = 0x002D1400
    _STORAGE_DEVICE_SEEK_PENALTY_PROPERTY = 7
    _PROPERTY_STANDARD_QUERY = 0
    _ERROR_MORE_DATA = 234

    def _disk_numbers(device: str) -> list[int] | None:
        handle = _w.open_device(device)
        try:
            size = _EXTENTS_HEADER + _EXTENT_SIZE * 8
            while True:
                buf = ctypes.create_string_buffer(size)
                returned = wintypes.DWORD()
                ok = _w.DeviceIoControl(
                    handle,
                    _IOCTL_VOLUME_GET_VOLUME_DISK_EXTENTS,
                    None,
                    0,
                    buf,
                    size,
                    ctypes.byref(returned),
                    None,
                )
                if ok:
                    break
                if ctypes.get_last_error() != _ERROR_MORE_DATA or size > 1 << 20:
                    return None
                size *= 4
        finally:
            _w.close(handle)
        return _parse_disk_extents(buf.raw, int(returned.value))

    def _seek_penalty(disk: int) -> bool | None:
        try:
            handle = _w.open_device(f"\\\\.\\PhysicalDrive{disk}")
        except OSError:
            return None
        try:
            query = ctypes.create_string_buffer(
                struct.pack(
                    "<II4x", _STORAGE_DEVICE_SEEK_PENALTY_PROPERTY, _PROPERTY_STANDARD_QUERY
                ),
                12,
            )
            out = ctypes.create_string_buffer(12)
            returned = wintypes.DWORD()
            ok = _w.DeviceIoControl(
                handle,
                _IOCTL_STORAGE_QUERY_PROPERTY,
                query,
                12,
                out,
                12,
                ctypes.byref(returned),
                None,
            )
        finally:
            _w.close(handle)
        if not ok:
            return None
        return _parse_seek_penalty(out.raw, int(returned.value))

    def _win_detect(path: str) -> Media:
        if is_unc(path):
            return Media.REMOTE
        try:
            target = canonical(path)
        except OSError:
            target = os.path.abspath(path)  # noqa: PTH100
        if is_unc(target):  # mapped network drives canonicalize to UNC
            return Media.REMOTE
        root = volume_path_name(target)
        if is_unc(root) or drive_type(root) is DriveType.REMOTE:
            return Media.REMOTE
        guid = volume_guid_for_root(root)
        if guid:
            device = guid.rstrip("\\")
        elif (letter := _drive_letter(root)) is not None and len(root) == 3:
            device = "\\\\.\\" + letter
        else:
            return Media.UNKNOWN
        disks = _disk_numbers(device)
        if not disks:
            return Media.UNKNOWN
        penalties = [_seek_penalty(d) for d in sorted(set(disks))]
        if any(p is True for p in penalties):
            return Media.HDD
        if all(p is False for p in penalties):
            return Media.SSD
        return Media.UNKNOWN


if sys.platform.startswith("linux"):

    def _linux_detect(path: str) -> Media:
        st = Path(path).stat()
        base = Path(f"/sys/dev/block/{os.major(st.st_dev)}:{os.minor(st.st_dev)}").resolve()
        # Partitions have no queue/ of their own; their parent (the whole disk) does.
        for candidate in (base / "queue" / "rotational", base.parent / "queue" / "rotational"):
            if candidate.is_file():
                value = candidate.read_text(encoding="ascii").strip()
                if value == "0":
                    return Media.SSD
                if value == "1":
                    return Media.HDD
                return Media.UNKNOWN
        return Media.UNKNOWN


def detect_media(path: str) -> Media:
    """Return the medium of the volume holding ``path``.

    Returns ``Media.REMOTE`` for UNC paths (checked before any I/O), paths that canonicalize
    to UNC (mapped network drives) and DRIVE_REMOTE volumes, ``Media.UNKNOWN`` when any
    probe fails (never raises). POSIX: ``REMOTE`` for network mounts (Linux), otherwise
    Linux reads ``/sys/dev/block/<maj>:<min>/queue/rotational`` (or the parent disk's),
    elsewhere ``Media.UNKNOWN``.
    """
    try:
        if sys.platform == "win32":
            return _win_detect(path)
        elif sys.platform.startswith("linux"):
            if drive_type(path) is DriveType.REMOTE:
                return Media.REMOTE
            return _linux_detect(path)
        else:
            if drive_type(path) is DriveType.REMOTE:
                return Media.REMOTE
            return Media.UNKNOWN
    except Exception:  # documented as never raising
        return Media.UNKNOWN
