r"""File identity, on-disk size and root metadata probes (DESIGN §4.3, §4.4).

Owner: platform agent.

Every function here opens a handle with ``FILE_READ_ATTRIBUTES`` only (share R|W|D,
``FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT``), calls an API that does the
equivalent, or reads the parent's directory listing. They never read file contents and never
follow reparse points.

Callers MUST NOT call :func:`file_identity` / :func:`compressed_size` on cloud placeholders
(``attrs.is_cloud_placeholder``) or on SYNC_* entries; the functions also read the entry's
attributes from the parent listing first and return None for placeholders, Cloud Files
tags and (for :func:`compressed_size`) every reparse tag other than WOF and Data Dedup, as a
second line of defence.
"""

from __future__ import annotations

import os
import stat as _stat
import sys
from dataclasses import dataclass

from storage_advisor.core.attrs import (
    FILE_ATTRIBUTE_DIRECTORY,
    is_cloud_placeholder,
    is_cloud_tag,
    is_reparse,
    may_measure_alloc,
)

__all__ = [
    "EntryStat",
    "FileIdentity",
    "compressed_size",
    "entry_stat",
    "file_id",
    "file_identity",
    "nlink",
]


@dataclass(frozen=True, slots=True)
class FileIdentity:
    """``file_id`` string plus hard-link count from one handle."""

    file_id: str
    nlink: int


@dataclass(frozen=True, slots=True)
class EntryStat:
    """The ``os.stat_result`` fields the scanner reads, for one entry read without opening it.

    Field names match ``os.stat_result`` so the scanner's attribute extractors accept it.
    """

    st_mode: int
    st_file_attributes: int
    st_reparse_tag: int
    st_mtime_ns: int | None


def _format_id(serial: int, index: int) -> str:
    return f"{serial:016x}:{index:032x}"


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    from storage_advisor.platform import _win32 as _w

    def _win_identity(path: str) -> FileIdentity | None:
        probed = _w.probe_attributes(path)
        if probed is None or is_cloud_placeholder(probed[0]):
            return None
        attrs, tag = probed
        if is_reparse(attrs) and is_cloud_tag(tag):
            return None  # SYNC_* entry: opening it goes through the Cloud Files filter
        try:
            handle = _w.open_meta(path)
        except OSError:
            return None
        try:
            info = _w.BY_HANDLE_FILE_INFORMATION()
            if not _w.GetFileInformationByHandle(handle, ctypes.byref(info)):
                return None
            id_info = _w.FILE_ID_INFO()
            if _w.GetFileInformationByHandleEx(
                handle, _w.FILE_ID_INFO_CLASS, ctypes.byref(id_info), ctypes.sizeof(id_info)
            ):
                serial = int(id_info.VolumeSerialNumber)
                index = int.from_bytes(bytes(id_info.FileId), "little")
            else:  # FileIdInfo unsupported (e.g. FAT): 32-bit serial, 64-bit index
                serial = int(info.dwVolumeSerialNumber)
                index = (int(info.nFileIndexHigh) << 32) | int(info.nFileIndexLow)
            return FileIdentity(_format_id(serial, index), int(info.nNumberOfLinks))
        finally:
            _w.close(handle)

    def _win_compressed_size(path: str) -> int | None:
        probed = _w.probe_attributes(path)
        if probed is None:
            return None
        attrs, tag = probed
        # GetCompressedFileSizeW opens the file by name and follows reparse points, so only
        # plain files and the WOF / Data Dedup tags (real local data) are measured.
        if not may_measure_alloc(attrs, tag):
            return None
        high = wintypes.DWORD()
        ctypes.set_last_error(0)
        low = int(_w.GetCompressedFileSizeW(_w.api_path(path), ctypes.byref(high)))
        if low == _w.INVALID_FILE_SIZE and ctypes.get_last_error() != 0:
            return None
        return (int(high.value) << 32) | low

    def _win_entry_stat(path: str) -> EntryStat:
        attrs, tag, mtime_ns = _w.entry_metadata(path)
        mode = _stat.S_IFDIR if attrs & FILE_ATTRIBUTE_DIRECTORY else _stat.S_IFREG
        return EntryStat(mode, attrs, tag, mtime_ns)


def entry_stat(path: str) -> EntryStat:
    r"""Return the metadata of ``path`` itself without following a final reparse point and
    without opening a cloud entry (used for scan roots, which have no parent listing in the
    walk).

    Windows: ``platform._win32.entry_metadata`` (parent listing via ``FindFirstFileExW``;
    ``GetFileAttributesW`` plus ``os.stat`` only for drive roots and plain entries whose
    parent cannot be listed). ``path`` may be in ``\\?\`` form; long paths work.
    POSIX: ``os.lstat`` (``st_file_attributes`` / ``st_reparse_tag`` are 0).

    Raises:
        OSError: if the entry does not exist (``FileNotFoundError``) or cannot be examined.
    """
    if sys.platform == "win32":
        return _win_entry_stat(path)
    else:
        st = os.lstat(path)
        return EntryStat(st.st_mode, 0, 0, st.st_mtime_ns)


def file_identity(path: str) -> FileIdentity | None:
    """Return identity and link count of ``path`` (one open), or None on failure/placeholder.

    Entries with a Cloud Files reparse tag (SYNC_*) also return None without being opened.

    ``file_id`` format (fixed, stored in ``dir.file_id`` / ``file.file_id``):
    ``f"{volume_serial:016x}:{file_index:032x}"`` from ``FILE_ID_INFO`` (64-bit serial,
    128-bit id read little-endian; works on NTFS and ReFS). If ``FileIdInfo`` is unsupported
    (FAT), fall back to ``BY_HANDLE_FILE_INFORMATION`` (32-bit serial, 64-bit index) with the
    same formatting. ``nlink`` comes from ``BY_HANDLE_FILE_INFORMATION.nNumberOfLinks``.
    A reparse point (junction, symlink) gets its own identity, never its target's.

    POSIX: ``os.lstat`` -> ``f"{st_dev:016x}:{st_ino:032x}"``, ``st_nlink``.
    """
    if sys.platform == "win32":
        return _win_identity(path)
    else:
        try:
            st = os.lstat(path)
        except (OSError, ValueError):
            return None
        return FileIdentity(_format_id(st.st_dev, st.st_ino), int(st.st_nlink))


def file_id(path: str) -> str | None:
    """Return ``file_identity(path).file_id`` or None."""
    identity = file_identity(path)
    return identity.file_id if identity is not None else None


def nlink(path: str) -> int | None:
    """Return ``file_identity(path).nlink`` or None."""
    identity = file_identity(path)
    return identity.nlink if identity is not None else None


def compressed_size(path: str) -> int | None:
    """Return ``GetCompressedFileSizeW(path)`` (actual allocation of compressed, sparse,
    WOF or dedup files), or None on failure / placeholder.

    ``GetCompressedFileSizeW`` opens the file by name and follows reparse points, so it is
    only called for entries without the reparse bit and for the WOF / Data Dedup tags
    (``core.attrs.may_measure_alloc``, read from the parent listing, never by opening).
    Every other reparse tag (links, Cloud Files, ProjFS, HSM, vendor filters) returns None.

    POSIX: ``os.lstat(path).st_blocks * 512`` when available, else None.
    """
    if sys.platform == "win32":
        return _win_compressed_size(path)
    else:
        try:
            st = os.lstat(path)
        except (OSError, ValueError):
            return None
        blocks = getattr(st, "st_blocks", None)
        return int(blocks) * 512 if blocks is not None else None
