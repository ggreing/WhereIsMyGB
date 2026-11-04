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
    posix_attrs,
)

__all__ = [
    "EntryStat",
    "FileIdentity",
    "ListedEntry",
    "compressed_size",
    "entry_info",
    "entry_stat",
    "file_id",
    "file_identity",
    "is_locked",
    "list_entries",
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


@dataclass(frozen=True, slots=True)
class ListedEntry:
    """One entry of a directory listing, read from the listing itself (nothing opened)."""

    name: str
    attrs: int
    reparse_tag: int
    size: int
    mtime_ns: int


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

    def _win_entry_info(path: str) -> ListedEntry | None:
        if "*" in path or "?" in path.removeprefix("\\\\?\\"):
            return None
        data = wintypes.WIN32_FIND_DATAW()
        h = _w.FindFirstFileExW(
            _w.api_path(path),
            _w.FIND_EX_INFO_BASIC,
            ctypes.byref(data),
            _w.FIND_EX_SEARCH_NAME_MATCH,
            None,
            0,
        )
        if _w.is_invalid_handle(h):
            return None
        try:
            attrs = int(data.dwFileAttributes)
            tag = int(data.dwReserved0) if is_reparse(attrs) else 0
            size = (int(data.nFileSizeHigh) << 32) | int(data.nFileSizeLow)
            ticks = (int(data.ftLastWriteTime.dwHighDateTime) << 32) | int(
                data.ftLastWriteTime.dwLowDateTime
            )
            mtime = (ticks - _EPOCH_DELTA_100NS) * 100
            return ListedEntry(str(data.cFileName), attrs, tag, size, mtime)
        finally:
            _w.FindClose(h)

    _EPOCH_DELTA_100NS = 116_444_736_000_000_000
    _DELETE = 0x00010000
    _ERROR_SHARING_VIOLATION = 32

    def _win_is_locked(path: str) -> bool:
        h = _w.CreateFileW(
            _w.api_path(path),
            _DELETE,
            _w.FILE_SHARE_ALL,
            None,
            _w.OPEN_EXISTING,
            _w.FILE_FLAG_BACKUP_SEMANTICS | _w.FILE_FLAG_OPEN_REPARSE_POINT,
            None,
        )
        if _w.is_invalid_handle(h):
            return True  # sharing violation, or any other failure: treat as in use
        _w.close(int(h))
        return False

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


def list_entries(path: str) -> list[ListedEntry]:
    r"""List one directory without following or opening any entry; the listing handle is
    closed before returning.

    Windows: ``os.scandir`` on the ``\?\`` form of ``path`` (long paths work) and
    ``DirEntry.stat(follow_symlinks=False)``, which on Windows comes from the directory
    listing (attributes, reparse tag, size, last-write time). POSIX: ``lstat`` per entry
    with :func:`core.attrs.posix_attrs`.

    Raises:
        OSError: the directory or one of its entries cannot be read.
    """
    out: list[ListedEntry] = []
    if sys.platform == "win32":
        target = _w.api_path(path)
    else:
        target = path
    with os.scandir(target) as it:
        for entry in it:
            st = entry.stat(follow_symlinks=False)
            if sys.platform == "win32":
                attrs, tag = st.st_file_attributes, st.st_reparse_tag
            else:
                attrs, tag = posix_attrs(st.st_mode, entry.name)
            out.append(ListedEntry(entry.name, attrs, tag, int(st.st_size), st.st_mtime_ns))
    return out


def entry_info(path: str) -> ListedEntry | None:
    """Metadata of ``path`` itself from its parent's listing (``FindFirstFileExW``; the
    entry is never opened and a final reparse point is not followed), or None when it does
    not exist or cannot be listed. Drive roots have no listing entry (None).

    POSIX: ``os.lstat`` with :func:`core.attrs.posix_attrs`.
    """
    if sys.platform == "win32":
        return _win_entry_info(path)
    else:
        try:
            st = os.lstat(path)
        except (OSError, ValueError):
            return None
        attrs, tag = posix_attrs(st.st_mode, os.path.basename(path))  # noqa: PTH119
        return ListedEntry(os.path.basename(path), attrs, tag, int(st.st_size), st.st_mtime_ns)  # noqa: PTH119


def is_locked(path: str) -> bool:
    """True when ``path`` cannot be opened for ``DELETE`` access with full sharing (another
    process holds it without ``FILE_SHARE_DELETE``), or cannot be opened at all.

    The handle (``DELETE`` access, share R|W|D, backup semantics, reparse point not
    followed) is closed immediately; nothing is read or changed. POSIX: always False.
    """
    if sys.platform == "win32":
        return _win_is_locked(path)
    else:
        return False
