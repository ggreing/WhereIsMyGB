"""Read-only process list for ``requires_closed`` rules (DESIGN §6.3, §7.3).

Windows: one ``CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS)`` walked with
``Process32FirstW``/``Process32NextW`` (no process is opened, nothing is changed). On
other platforms the list is empty (``clean`` is disabled there, ADR-0004).
"""

from __future__ import annotations

import sys
from collections import Counter

__all__ = ["running_executables"]

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _TH32CS_SNAPPROCESS = 0x00000002
    _INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    class _PROCESSENTRY32W(ctypes.Structure):
        _fields_ = (
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        )

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _CreateToolhelp32Snapshot = _kernel32.CreateToolhelp32Snapshot
    _CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    _CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _Process32FirstW = _kernel32.Process32FirstW
    _Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    _Process32FirstW.restype = wintypes.BOOL
    _Process32NextW = _kernel32.Process32NextW
    _Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    _Process32NextW.restype = wintypes.BOOL
    _CloseHandle = _kernel32.CloseHandle
    _CloseHandle.argtypes = [wintypes.HANDLE]
    _CloseHandle.restype = wintypes.BOOL

    def _snapshot() -> Counter[str]:
        snap = _CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
        if snap is None or snap == _INVALID_HANDLE_VALUE:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            names: Counter[str] = Counter()
            entry = _PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
            ok = _Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                names[entry.szExeFile.casefold()] += 1
                ok = _Process32NextW(snap, ctypes.byref(entry))
            return names
        finally:
            _CloseHandle(snap)

else:

    def _snapshot() -> Counter[str]:
        return Counter()


def running_executables() -> Counter[str]:
    """Case-folded executable names of the running processes with their counts.

    Raises:
        OSError: the snapshot cannot be taken (callers treat every ``requires_closed``
            item as blocked, fail closed).
    """
    return _snapshot()
