r"""Read-only probes of the Windows environment: token elevation, long-path support, the
per-user environment block, sync roots registered by cloud clients and the UI language.

Nothing in this module changes system state. The registry is only opened with ``KEY_READ``
(tests replace these functions; they never read the real registry). Sync-root paths are
returned as strings only: the folders are never opened. On non-Windows platforms every
probe returns a documented fallback value.
"""

from __future__ import annotations

import sys

__all__ = [
    "is_elevated",
    "long_paths_enabled",
    "registered_sync_roots",
    "ui_language_id",
    "user_environment",
]

#: Upper bound of registry sub keys / values enumerated per key (defensive).
_MAX_REG_ITEMS = 256

if sys.platform == "win32":
    import ctypes
    import winreg
    from ctypes import wintypes

    _TOKEN_QUERY = 0x0008
    _TOKEN_ELEVATION_CLASS = 20  # TOKEN_INFORMATION_CLASS.TokenElevation
    _FILESYSTEM_KEY = r"SYSTEM\CurrentControlSet\Control\FileSystem"
    _USER_ENV_KEY = "Environment"
    _ONEDRIVE_ACCOUNTS_KEY = r"Software\Microsoft\OneDrive\Accounts"
    _SYNC_ROOT_MANAGER_KEY = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\SyncRootManager"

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

    _GetUserDefaultUILanguage = _kernel32.GetUserDefaultUILanguage
    _GetUserDefaultUILanguage.argtypes = []
    _GetUserDefaultUILanguage.restype = wintypes.WORD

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

    def user_environment(name: str) -> str | None:
        r"""Return ``HKCU\Environment\<name>`` (``REG_EXPAND_SZ`` expanded), or None.

        DESIGN §6.3 rule 1: TEMP/TMP come from the per-user environment block, not from
        the process environment (a parent process may have changed it). A blank value is
        returned as ``""`` so callers can treat it as unset.
        """
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _USER_ENV_KEY, 0, winreg.KEY_READ) as key:
                value, value_type = winreg.QueryValueEx(key, name)
        except OSError:
            return None
        if value_type not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ) or not isinstance(value, str):
            return None
        if value_type == winreg.REG_EXPAND_SZ:
            value = winreg.ExpandEnvironmentStrings(value)
        return value.strip()

    def _subkeys(key: winreg.HKEYType) -> list[str]:
        names: list[str] = []
        for i in range(_MAX_REG_ITEMS):
            try:
                names.append(winreg.EnumKey(key, i))
            except OSError:
                break
        return names

    def _string_values(key: winreg.HKEYType) -> list[str]:
        values: list[str] = []
        for i in range(_MAX_REG_ITEMS):
            try:
                _name, data, kind = winreg.EnumValue(key, i)
            except OSError:
                break
            is_text = kind in (winreg.REG_SZ, winreg.REG_EXPAND_SZ) and isinstance(data, str)
            if is_text and data.strip():
                values.append(data.strip())
        return values

    def registered_sync_roots() -> list[str]:
        r"""Sync-root folders registered by cloud clients (strings only, DESIGN §6.5).

        * ``HKCU\Software\Microsoft\OneDrive\Accounts\*\UserFolder``;
        * ``HKLM\...\Explorer\SyncRootManager\*\UserSyncRoots`` values
          (StorageProviderSyncRootManager registrations of every provider).

        Unreadable keys are skipped; the result may be empty. Never raises ``OSError``.
        """
        roots: list[str] = []
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, _ONEDRIVE_ACCOUNTS_KEY, 0, winreg.KEY_READ
            ) as accounts:
                for sub in _subkeys(accounts):
                    try:
                        with winreg.OpenKey(accounts, sub, 0, winreg.KEY_READ) as acct:
                            value, kind = winreg.QueryValueEx(acct, "UserFolder")
                    except OSError:
                        continue
                    is_text = kind in (winreg.REG_SZ, winreg.REG_EXPAND_SZ)
                    if is_text and isinstance(value, str) and value.strip():
                        roots.append(value.strip())
        except OSError:
            pass
        try:
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE, _SYNC_ROOT_MANAGER_KEY, 0, winreg.KEY_READ
            ) as manager:
                for sub in _subkeys(manager):
                    try:
                        with winreg.OpenKey(
                            manager, sub + r"\UserSyncRoots", 0, winreg.KEY_READ
                        ) as user_roots:
                            roots.extend(_string_values(user_roots))
                    except OSError:
                        continue
        except OSError:
            pass
        return list(dict.fromkeys(roots))

    def ui_language_id() -> int | None:
        """The user's UI language id (``GetUserDefaultUILanguage``), or None."""
        value = int(_GetUserDefaultUILanguage())
        return value or None

else:

    def is_elevated() -> bool:
        """Return False: Windows token elevation does not apply on this platform."""
        return False

    def long_paths_enabled() -> bool | None:
        """Return None: the Windows ``LongPathsEnabled`` policy does not apply here."""
        return None

    def user_environment(name: str) -> str | None:
        """Return None: there is no per-user registry environment on this platform."""
        return None

    def registered_sync_roots() -> list[str]:
        """Return an empty list: no registry-registered sync roots on this platform."""
        return []

    def ui_language_id() -> int | None:
        """Return None: callers fall back to the locale environment variables."""
        return None
