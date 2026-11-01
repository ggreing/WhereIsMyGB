"""Read-only probes of the Windows process environment: token elevation and long-path support.

Nothing in this module changes system state. The registry is only opened with ``KEY_READ``.
On non-Windows platforms every probe returns a documented fallback value.
"""

from __future__ import annotations

import sys

__all__ = ["is_elevated", "long_paths_enabled"]

if sys.platform == "win32":
    import ctypes
    import winreg
    from ctypes import wintypes

    _TOKEN_QUERY = 0x0008
    _TOKEN_ELEVATION_CLASS = 20  # TOKEN_INFORMATION_CLASS.TokenElevation
    _FILESYSTEM_KEY = r"SYSTEM\CurrentControlSet\Control\FileSystem"

    # Private WinDLL instances so that setting argtypes/restype does not leak into the
    # process-wide ``ctypes.windll`` objects other libraries may share.
    _advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _GetCurrentProcess = _kernel32.GetCurrentProcess
    _GetCurrentProcess.argtypes = []
    _GetCurrentProcess.restype = wintypes.HANDLE

    _CloseHandle = _kernel32.CloseHandle
    _CloseHandle.argtypes = [wintypes.HANDLE]
    _CloseHandle.restype = wintypes.BOOL

    _OpenProcessToken = _advapi32.OpenProcessToken
    _OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    _OpenProcessToken.restype = wintypes.BOOL

    _GetTokenInformation = _advapi32.GetTokenInformation
    _GetTokenInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _GetTokenInformation.restype = wintypes.BOOL

    def is_elevated() -> bool:
        """Return True if the current process token is elevated (TokenElevation).

        Raises:
            OSError: if the token cannot be queried. Callers that enforce safety policy
                (DESIGN §7.4) must treat this as "elevated" and fail closed.
        """
        token = wintypes.HANDLE()
        if not _OpenProcessToken(_GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(token)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            elevation = wintypes.DWORD()
            returned = wintypes.DWORD()
            ok = _GetTokenInformation(
                token,
                _TOKEN_ELEVATION_CLASS,
                ctypes.byref(elevation),
                ctypes.sizeof(elevation),
                ctypes.byref(returned),
            )
            if not ok:
                raise ctypes.WinError(ctypes.get_last_error())
            return bool(elevation.value)
        finally:
            _CloseHandle(token)

    def long_paths_enabled() -> bool | None:
        """Return the ``LongPathsEnabled`` system policy (registry read only).

        Returns:
            True or False when the value is present and is a DWORD, or None when the
            value is missing, unreadable or of an unexpected type.
        """
        try:
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE, _FILESYSTEM_KEY, 0, winreg.KEY_READ
            ) as key:
                value, value_type = winreg.QueryValueEx(key, "LongPathsEnabled")
        except OSError:
            return None
        if value_type != winreg.REG_DWORD or not isinstance(value, int):
            return None
        return value != 0

else:

    def is_elevated() -> bool:
        """Return False: Windows token elevation does not apply on this platform."""
        return False

    def long_paths_enabled() -> bool | None:
        """Return None: the Windows ``LongPathsEnabled`` policy does not apply here."""
        return None
