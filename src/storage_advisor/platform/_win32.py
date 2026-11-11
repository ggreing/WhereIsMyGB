r"""Private ctypes bindings to kernel32 shared by ``core.paths`` and the ``platform`` probes.

Everything Windows-specific is defined inside ``if sys.platform == "win32"`` so that this
module imports cleanly (and defines nothing but :func:`api_path`) on Linux and macOS.

Rules followed by every helper here:

* Private ``ctypes.WinDLL("kernel32", use_last_error=True)`` instance with explicit
  ``argtypes``/``restype`` for every function (never the shared ``ctypes.windll``).
* Handles are opened with ``FILE_READ_ATTRIBUTES`` (or access 0 for device probes), share
  R|W|D, ``FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT``: no contents are read
  and reparse points are never followed. Every handle is closed in a ``finally`` block.
* Nothing here changes system state.
"""

from __future__ import annotations

import ntpath
import sys
from collections.abc import Callable

__all__ = ["api_path"]


def api_path(p: str) -> str:
    r"""Return the form of ``p`` to hand to a Win32 file API, long-path safe.

    Absolute drive and UNC paths are made absolute (``GetFullPathNameW`` semantics, which
    also turns ``/`` into ``\``) and given the ``\\?\`` / ``\\?\UNC\`` prefix so that paths
    longer than ``MAX_PATH`` work without relying on the ``LongPathsEnabled`` policy.
    Paths already in the ``\\?\`` or ``\\.\`` namespace are returned unchanged. Pure apart
    from ``ntpath.abspath`` consulting the current directory for relative input.
    """
    if p.startswith(("\\\\?\\", "\\\\.\\", "//?/", "//./")):
        return p.replace("/", "\\")
    full = ntpath.abspath(p) if sys.platform == "win32" else p.replace("/", "\\")
    if full.startswith("\\\\"):
        return "\\\\?\\UNC\\" + full[2:]
    if len(full) >= 3 and full[1] == ":" and full[2] == "\\":
        return "\\\\?\\" + full
    return full


if sys.platform == "win32":
    import ctypes
    import os
    from ctypes import wintypes

    from storage_advisor.core.attrs import (
        FILE_ATTRIBUTE_RECALL_ON_OPEN,
        FILE_ATTRIBUTE_REPARSE_POINT,
        is_cloud_placeholder,
        merge_probe_attrs,
    )

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    # --- constants -------------------------------------------------------------------------

    FILE_READ_ATTRIBUTES = 0x0080
    FILE_SHARE_READ = 0x1
    FILE_SHARE_WRITE = 0x2
    FILE_SHARE_DELETE = 0x4
    FILE_SHARE_ALL = FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE
    OPEN_EXISTING = 3
    FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
    FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
    FILE_NAME_NORMALIZED = 0x0
    VOLUME_NAME_DOS = 0x0
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
    INVALID_FILE_ATTRIBUTES = 0xFFFFFFFF
    INVALID_FILE_SIZE = 0xFFFFFFFF

    ERROR_INSUFFICIENT_BUFFER = 122
    ERROR_MORE_DATA = 234

    FIND_EX_INFO_BASIC = 1
    FIND_EX_SEARCH_NAME_MATCH = 0
    FILE_ID_INFO_CLASS = 18  # FILE_INFO_BY_HANDLE_CLASS.FileIdInfo

    # --- structures ------------------------------------------------------------------------

    class BY_HANDLE_FILE_INFORMATION(ctypes.Structure):
        _fields_ = (
            ("dwFileAttributes", wintypes.DWORD),
            ("ftCreationTime", wintypes.FILETIME),
            ("ftLastAccessTime", wintypes.FILETIME),
            ("ftLastWriteTime", wintypes.FILETIME),
            ("dwVolumeSerialNumber", wintypes.DWORD),
            ("nFileSizeHigh", wintypes.DWORD),
            ("nFileSizeLow", wintypes.DWORD),
            ("nNumberOfLinks", wintypes.DWORD),
            ("nFileIndexHigh", wintypes.DWORD),
            ("nFileIndexLow", wintypes.DWORD),
        )

    class FILE_ID_INFO(ctypes.Structure):
        _fields_ = (
            ("VolumeSerialNumber", ctypes.c_ulonglong),
            ("FileId", ctypes.c_ubyte * 16),
        )

    # --- prototypes ------------------------------------------------------------------------

    CreateFileW = kernel32.CreateFileW
    CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    CreateFileW.restype = wintypes.HANDLE

    CloseHandle = kernel32.CloseHandle
    CloseHandle.argtypes = [wintypes.HANDLE]
    CloseHandle.restype = wintypes.BOOL

    GetFinalPathNameByHandleW = kernel32.GetFinalPathNameByHandleW
    GetFinalPathNameByHandleW.argtypes = [
        wintypes.HANDLE,
        wintypes.LPWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
    ]
    GetFinalPathNameByHandleW.restype = wintypes.DWORD

    GetLongPathNameW = kernel32.GetLongPathNameW
    GetLongPathNameW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
    GetLongPathNameW.restype = wintypes.DWORD

    GetShortPathNameW = kernel32.GetShortPathNameW
    GetShortPathNameW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
    GetShortPathNameW.restype = wintypes.DWORD

    GetFileAttributesW = kernel32.GetFileAttributesW
    GetFileAttributesW.argtypes = [wintypes.LPCWSTR]
    GetFileAttributesW.restype = wintypes.DWORD

    FindFirstFileExW = kernel32.FindFirstFileExW
    FindFirstFileExW.argtypes = [
        wintypes.LPCWSTR,
        ctypes.c_int,
        ctypes.POINTER(wintypes.WIN32_FIND_DATAW),
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    ]
    FindFirstFileExW.restype = wintypes.HANDLE

    FindClose = kernel32.FindClose
    FindClose.argtypes = [wintypes.HANDLE]
    FindClose.restype = wintypes.BOOL

    GetFileInformationByHandle = kernel32.GetFileInformationByHandle
    GetFileInformationByHandle.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(BY_HANDLE_FILE_INFORMATION),
    ]
    GetFileInformationByHandle.restype = wintypes.BOOL

    GetFileInformationByHandleEx = kernel32.GetFileInformationByHandleEx
    GetFileInformationByHandleEx.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    ]
    GetFileInformationByHandleEx.restype = wintypes.BOOL

    GetCompressedFileSizeW = kernel32.GetCompressedFileSizeW
    GetCompressedFileSizeW.argtypes = [wintypes.LPCWSTR, wintypes.LPDWORD]
    GetCompressedFileSizeW.restype = wintypes.DWORD

    GetVolumePathNameW = kernel32.GetVolumePathNameW
    GetVolumePathNameW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
    GetVolumePathNameW.restype = wintypes.BOOL

    GetVolumeNameForVolumeMountPointW = kernel32.GetVolumeNameForVolumeMountPointW
    GetVolumeNameForVolumeMountPointW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPWSTR,
        wintypes.DWORD,
    ]
    GetVolumeNameForVolumeMountPointW.restype = wintypes.BOOL

    GetVolumeInformationW = kernel32.GetVolumeInformationW
    GetVolumeInformationW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPWSTR,
        wintypes.DWORD,
        wintypes.LPDWORD,
        wintypes.LPDWORD,
        wintypes.LPDWORD,
        wintypes.LPWSTR,
        wintypes.DWORD,
    ]
    GetVolumeInformationW.restype = wintypes.BOOL

    GetDiskFreeSpaceW = kernel32.GetDiskFreeSpaceW
    GetDiskFreeSpaceW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPDWORD,
        wintypes.LPDWORD,
        wintypes.LPDWORD,
        wintypes.LPDWORD,
    ]
    GetDiskFreeSpaceW.restype = wintypes.BOOL

    GetDriveTypeW = kernel32.GetDriveTypeW
    GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
    GetDriveTypeW.restype = wintypes.UINT

    GetLogicalDrives = kernel32.GetLogicalDrives
    GetLogicalDrives.argtypes = []
    GetLogicalDrives.restype = wintypes.DWORD

    QueryDosDeviceW = kernel32.QueryDosDeviceW
    QueryDosDeviceW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
    QueryDosDeviceW.restype = wintypes.DWORD

    DeviceIoControl = kernel32.DeviceIoControl
    DeviceIoControl.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.LPDWORD,
        wintypes.LPVOID,
    ]
    DeviceIoControl.restype = wintypes.BOOL

    # --- helpers ---------------------------------------------------------------------------

    def last_error() -> OSError:
        """Return an ``OSError`` for ``GetLastError()`` (``winerror`` set)."""
        return ctypes.WinError(ctypes.get_last_error())

    def is_invalid_handle(h: int | None) -> bool:
        """True for NULL and ``INVALID_HANDLE_VALUE`` results of ``CreateFileW``."""
        return h is None or h == INVALID_HANDLE_VALUE

    def open_meta(path: str) -> int:
        """Open ``path`` for attribute queries only, never following a reparse point.

        ``FILE_READ_ATTRIBUTES``, share R|W|D, ``OPEN_EXISTING``,
        ``FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT``. The caller must
        ``CloseHandle`` the result.

        Raises:
            OSError: if the open fails.
        """
        h = CreateFileW(
            api_path(path),
            FILE_READ_ATTRIBUTES,
            FILE_SHARE_ALL,
            None,
            OPEN_EXISTING,
            FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT,
            None,
        )
        if h is None or h == INVALID_HANDLE_VALUE:
            raise last_error()
        return int(h)

    def open_device(device: str) -> int:
        r"""Open a volume or disk device (``\\.\X:``, ``\\.\PhysicalDriveN``) with access 0.

        Access 0 allows only metadata IOCTLs declared ``FILE_ANY_ACCESS`` and needs no
        administrator rights. The caller must ``CloseHandle`` the result.

        Raises:
            OSError: if the open fails.
        """
        h = CreateFileW(
            device,
            0,
            FILE_SHARE_ALL,
            None,
            OPEN_EXISTING,
            0,
            None,
        )
        if h is None or h == INVALID_HANDLE_VALUE:
            raise last_error()
        return int(h)

    def close(h: int) -> None:
        """``CloseHandle`` ignoring failure (used in ``finally`` blocks)."""
        CloseHandle(h)

    def final_path(h: int) -> str:
        r"""``GetFinalPathNameByHandleW(FILE_NAME_NORMALIZED | VOLUME_NAME_DOS)`` (raw, with
        the ``\\?\`` prefix).

        Raises:
            OSError: on failure.
        """
        size = 512
        while True:
            buf = ctypes.create_unicode_buffer(size)
            n = GetFinalPathNameByHandleW(h, buf, size, FILE_NAME_NORMALIZED | VOLUME_NAME_DOS)
            if n == 0:
                raise last_error()
            if n < size:
                return buf.value
            size = n + 1

    def _string_call(fn: Callable[..., int], path: str) -> str:
        """Call a ``(LPCWSTR in, LPWSTR out, DWORD cch) -> DWORD`` API with buffer growth.

        Raises:
            OSError: on failure.
        """
        size = 512
        while True:
            buf = ctypes.create_unicode_buffer(size)
            n = fn(path, buf, size)
            if n == 0:
                raise last_error()
            if n < size:
                return buf.value
            size = n + 1

    def long_path_name(path: str) -> str:
        """``GetLongPathNameW``. Raises OSError on failure."""
        return _string_call(GetLongPathNameW, path)

    def short_path_name(path: str) -> str:
        """``GetShortPathNameW`` (used by tests only). Raises OSError on failure."""
        return _string_call(GetShortPathNameW, path)

    def file_attributes(path: str) -> int | None:
        """``GetFileAttributesW``, or None on failure.

        This is a by-name query (``NtQueryAttributesFile``): no handle is returned and no
        data is read, but file system minifilters still see a create request on the entry.
        Callers avoid it for entries whose listing already shows a cloud placeholder.
        """
        attrs = int(GetFileAttributesW(api_path(path)))
        if attrs == INVALID_FILE_ATTRIBUTES:
            return None
        return attrs

    #: 100 ns ticks between 1601-01-01 (FILETIME epoch) and 1970-01-01.
    _EPOCH_DELTA_100NS = 116_444_736_000_000_000

    def _filetime_ns(ft: wintypes.FILETIME) -> int | None:
        ticks = (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)
        if ticks == 0:
            return None
        return (ticks - _EPOCH_DELTA_100NS) * 100

    def find_entry_info(path: str) -> tuple[str, int, int, int | None] | None:
        """Return ``(on-disk name, attributes, reparse tag, mtime_ns)`` of ``path`` from its
        parent's directory listing (``FindFirstFileExW``), or None on failure.

        The entry itself is never opened, so this is safe on cloud placeholders. Drive roots
        have no listing entry (None). Paths containing wildcard characters return None.
        """
        if "*" in path or "?" in path.removeprefix("\\\\?\\"):
            return None
        data = wintypes.WIN32_FIND_DATAW()
        h = FindFirstFileExW(
            api_path(path),
            FIND_EX_INFO_BASIC,
            ctypes.byref(data),
            FIND_EX_SEARCH_NAME_MATCH,
            None,
            0,
        )
        if is_invalid_handle(h):
            return None
        try:
            attrs = int(data.dwFileAttributes)
            tag = int(data.dwReserved0) if attrs & FILE_ATTRIBUTE_REPARSE_POINT else 0
            return str(data.cFileName), attrs, tag, _filetime_ns(data.ftLastWriteTime)
        finally:
            FindClose(h)

    def find_entry(path: str) -> tuple[str, int, int] | None:
        """Return ``(on-disk name, attributes, reparse tag)`` of ``path`` from its parent's
        directory listing (``FindFirstFileExW``), or None on failure (see
        :func:`find_entry_info`)."""
        info = find_entry_info(path)
        return None if info is None else (info[0], info[1], info[2])

    def probe_attributes(path: str) -> tuple[int, int] | None:
        """Return ``(attributes, reparse tag)`` of ``path`` without opening it, or None.

        The parent listing (``FindFirstFileExW``) comes first. When it already shows a cloud
        placeholder, it is returned as is and ``GetFileAttributesW`` is never issued on the
        entry. Otherwise both are combined with :func:`core.attrs.merge_probe_attrs`: they
        can disagree (measured: the OneDrive root reports the reparse bit only in the
        listing, 0x431 vs 0x31), and 0x40000 from the direct query (FILE_ATTRIBUTE_EA) is
        not taken as RECALL_ON_OPEN. Drive roots have no listing entry and rely on
        ``GetFileAttributesW`` alone (tag 0).
        """
        entry = find_entry(path)
        if entry is not None and is_cloud_placeholder(entry[1]):
            return entry[1], entry[2]
        attrs = merge_probe_attrs(entry[1] if entry is not None else None, file_attributes(path))
        if attrs is None:
            return None
        return attrs, entry[2] if entry is not None else 0

    def entry_metadata(path: str) -> tuple[int, int, int | None]:
        """Return ``(attributes, reparse tag, mtime_ns)`` of one entry for a scan root.

        Never follows a final reparse point and never opens a cloud entry: the parent
        listing (``FindFirstFileExW``) answers for every entry that has one. Only drive roots
        (no listing entry) and entries whose parent cannot be listed fall back to
        ``GetFileAttributesW``; a plain (non-reparse, non-placeholder) result is then
        completed with ``os.stat(follow_symlinks=False)`` for the mtime. A reparse or
        placeholder result is returned with tag 0 and no mtime instead of being opened.

        Raises:
            OSError: the entry does not exist or cannot be examined (``FileNotFoundError``
                for ERROR_FILE_NOT_FOUND / ERROR_PATH_NOT_FOUND).
        """
        info = find_entry_info(path)
        if info is not None:
            return info[1], info[2], info[3]
        ext = api_path(path)
        ctypes.set_last_error(0)
        attrs = int(GetFileAttributesW(ext))
        if attrs == INVALID_FILE_ATTRIBUTES:
            raise last_error()
        attrs &= ~FILE_ATTRIBUTE_RECALL_ON_OPEN  # FILE_ATTRIBUTE_EA outside enumeration
        if attrs & FILE_ATTRIBUTE_REPARSE_POINT or is_cloud_placeholder(attrs):
            return attrs, 0, None
        st = os.stat(ext, follow_symlinks=False)  # noqa: PTH116 - plain entry, no reparse bit
        return st.st_file_attributes, st.st_reparse_tag, st.st_mtime_ns
