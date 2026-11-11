r"""Read-only Recycle Bin probes for the clean executor (DESIGN §7.1 step 5, §7.3).

* :func:`bin_settings`: the per-volume BitBucket values ``MaxCapacity`` (MB) and
  ``NukeOnDelete`` under ``HKCU\...\Explorer\BitBucket\Volume\{GUID}``.
* :func:`no_recycle_files`: the ``NoRecycleFiles`` policy (HKCU or HKLM
  ``...\Policies\Explorer``).
* :func:`recycle_bin_size_policy`: the ``RecycleBinSize`` policy (percent of the volume),
  which overrides ``MaxCapacity`` when set.
* :func:`bin_usage`: ``SHQueryRecycleBinW(root)`` bytes currently in that volume's bin.
* :func:`storage_sense`: whether Storage Sense runs and after how many days it empties the
  Recycle Bin (``HKCU\...\StorageSense\Parameters\StoragePolicy`` values ``01``/``08``).
* :func:`current_user_sid`: the string SID of the process token user (the
  ``$Recycle.Bin\<SID>`` folder name).

Nothing here changes system state: the registry is opened with ``KEY_READ`` only (tests
replace :data:`registry_reader`; they never read the real registry). On non-Windows
platforms every probe returns its documented fallback.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass

__all__ = [
    "BinSettings",
    "StorageSense",
    "bin_settings",
    "bin_usage",
    "current_user_sid",
    "guid_of_volume",
    "no_recycle_files",
    "recycle_bin_size_policy",
    "registry_reader",
    "storage_sense",
]

HKCU = "HKCU"
HKLM = "HKLM"
BITBUCKET_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume"
POLICY_KEY = r"Software\Microsoft\Windows\CurrentVersion\Policies\Explorer"
STORAGE_SENSE_POLICY_KEY = r"SOFTWARE\Policies\Microsoft\Windows\StorageSense"
STORAGE_SENSE_KEY = (
    r"Software\Microsoft\Windows\CurrentVersion\StorageSense\Parameters\StoragePolicy"
)


@dataclass(frozen=True, slots=True)
class BinSettings:
    """Per-volume Recycle Bin settings (None: value missing or unreadable)."""

    max_capacity_mb: int | None
    nuke_on_delete: bool | None


@dataclass(frozen=True, slots=True)
class StorageSense:
    """Storage Sense state from the machine policy or HKCU (None: not configured)."""

    enabled: bool | None
    recycle_bin_days: int | None
    """Days after which Storage Sense empties the Recycle Bin (0: never)."""

    @property
    def recoverable_days(self) -> int | None:
        """Days a recycled item stays recoverable before Storage Sense empties it, or None
        when Storage Sense will not empty the Recycle Bin (or nothing is known)."""
        if self.enabled and self.recycle_bin_days:
            return self.recycle_bin_days
        return None


def guid_of_volume(volume_name: str) -> str | None:
    r"""``\\?\Volume{xxxx}\`` -> ``{xxxx}`` (the BitBucket sub key name); None otherwise."""
    start = volume_name.find("{")
    end = volume_name.find("}", start)
    if start < 0 or end < 0:
        return None
    return volume_name[start : end + 1]


if sys.platform == "win32":
    import ctypes
    import winreg
    from ctypes import wintypes

    _HIVES = {HKCU: winreg.HKEY_CURRENT_USER, HKLM: winreg.HKEY_LOCAL_MACHINE}

    def _read_registry(hive: str, subkey: str, name: str) -> object | None:
        """``QueryValueEx`` with ``KEY_READ``; None when the key or value is missing."""
        try:
            with winreg.OpenKey(_HIVES[hive], subkey, 0, winreg.KEY_READ) as key:
                value, _kind = winreg.QueryValueEx(key, name)
        except OSError:
            return None
        return value  # type: ignore[no-any-return]

    class _SHQUERYRBINFO(ctypes.Structure):
        _fields_ = (
            ("cbSize", wintypes.DWORD),
            ("i64Size", ctypes.c_longlong),
            ("i64NumItems", ctypes.c_longlong),
        )

    _shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    _SHQueryRecycleBinW = _shell32.SHQueryRecycleBinW
    _SHQueryRecycleBinW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(_SHQUERYRBINFO)]
    _SHQueryRecycleBinW.restype = ctypes.c_long

    _advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _GetCurrentProcess = _kernel32.GetCurrentProcess
    _GetCurrentProcess.argtypes = []
    _GetCurrentProcess.restype = wintypes.HANDLE
    _CloseHandle = _kernel32.CloseHandle
    _CloseHandle.argtypes = [wintypes.HANDLE]
    _CloseHandle.restype = wintypes.BOOL
    _LocalFree = _kernel32.LocalFree
    _LocalFree.argtypes = [wintypes.HLOCAL]
    _LocalFree.restype = wintypes.HLOCAL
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
    _ConvertSidToStringSidW = _advapi32.ConvertSidToStringSidW
    _ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
    _ConvertSidToStringSidW.restype = wintypes.BOOL
    _TOKEN_QUERY = 0x0008
    _TOKEN_USER_CLASS = 1

    def _bin_usage(root: str) -> int | None:
        info = _SHQUERYRBINFO()
        info.cbSize = ctypes.sizeof(_SHQUERYRBINFO)
        hr = int(_SHQueryRecycleBinW(root, ctypes.byref(info)))
        if hr != 0:
            return None
        return int(info.i64Size)

    def _current_user_sid() -> str | None:
        token = wintypes.HANDLE()
        if not _OpenProcessToken(_GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(token)):
            return None
        try:
            needed = wintypes.DWORD()
            _GetTokenInformation(token, _TOKEN_USER_CLASS, None, 0, ctypes.byref(needed))
            buf = ctypes.create_string_buffer(max(int(needed.value), 64))
            if not _GetTokenInformation(
                token, _TOKEN_USER_CLASS, buf, ctypes.sizeof(buf), ctypes.byref(needed)
            ):
                return None
            psid = ctypes.c_void_p.from_buffer(buf).value  # TOKEN_USER.User.Sid
            text = wintypes.LPWSTR()
            if not _ConvertSidToStringSidW(psid, ctypes.byref(text)):
                return None
            try:
                return text.value
            finally:
                _LocalFree(ctypes.cast(text, wintypes.HLOCAL))
        finally:
            _CloseHandle(token)

else:

    def _read_registry(hive: str, subkey: str, name: str) -> object | None:
        return None

    def _bin_usage(root: str) -> int | None:
        return None

    def _current_user_sid() -> str | None:
        return None


#: ``(hive, subkey, value name) -> value or None``. Tests replace it.
registry_reader: Callable[[str, str, str], object | None] = _read_registry


def _int_value(value: object | None) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _dword(hive: str, subkey: str, name: str) -> int | None:
    """An integer registry value, None when missing.

    Raises:
        ValueError: the value exists but is not an integer (REG_SZ, binary, ...): the
            setting is unknown and callers must fail closed.
    """
    value = registry_reader(hive, subkey, name)
    if value is None:
        return None
    number = _int_value(value)
    if number is None:
        raise ValueError(f"{hive}\\{subkey}\\{name} is not an integer: {value!r}")
    return number


def bin_settings(volume_name: str) -> BinSettings:
    r"""``MaxCapacity`` (MB) and ``NukeOnDelete`` of the volume ``\\?\Volume{GUID}\``.

    Missing key or values give None (callers fail closed on an unknown capacity).

    Raises:
        ValueError: a value exists but is not an integer.
    """
    guid = guid_of_volume(volume_name)
    if guid is None:
        return BinSettings(None, None)
    sub = BITBUCKET_KEY + "\\" + guid
    cap = _dword(HKCU, sub, "MaxCapacity")
    nuke = _dword(HKCU, sub, "NukeOnDelete")
    return BinSettings(cap, None if nuke is None else nuke != 0)


def no_recycle_files() -> bool:
    """True when the ``NoRecycleFiles`` policy is set to a non-zero value in HKCU or HKLM.

    Raises:
        ValueError: a value exists but is not an integer.
    """
    return any(_dword(hive, POLICY_KEY, "NoRecycleFiles") for hive in (HKCU, HKLM))


def recycle_bin_size_policy() -> int | None:
    """The ``RecycleBinSize`` policy in percent: the smaller of the HKCU and HKLM values,
    or None when neither is set.

    Raises:
        ValueError: a value exists but is not an integer.
    """
    values = [
        v for v in (_dword(h, POLICY_KEY, "RecycleBinSize") for h in (HKCU, HKLM)) if v is not None
    ]
    return min(values) if values else None


def bin_usage(root: str) -> int | None:
    r"""Bytes in the Recycle Bin of the volume ``root`` (``X:\``) per
    ``SHQueryRecycleBinW``, or None on failure (POSIX: None)."""
    return _bin_usage(root)


def storage_sense() -> StorageSense:
    r"""Storage Sense switch and Recycle Bin cleanup days.

    The machine policy (``HKLM\SOFTWARE\Policies\Microsoft\Windows\StorageSense``:
    ``ConfigStorageSenseGlobal``, ``ConfigStorageSenseRecycleBinCleanupThreshold``)
    overrides the per-user values (``HKCU\...\StoragePolicy`` ``01`` / ``08``) field by
    field. Values that are not integers count as not set.
    """
    enabled = _int_value(
        registry_reader(HKLM, STORAGE_SENSE_POLICY_KEY, "ConfigStorageSenseGlobal")
    )
    if enabled is None:
        enabled = _int_value(registry_reader(HKCU, STORAGE_SENSE_KEY, "01"))
    days = _int_value(
        registry_reader(
            HKLM, STORAGE_SENSE_POLICY_KEY, "ConfigStorageSenseRecycleBinCleanupThreshold"
        )
    )
    if days is None:
        days = _int_value(registry_reader(HKCU, STORAGE_SENSE_KEY, "08"))
    return StorageSense(None if enabled is None else enabled != 0, days)


def current_user_sid() -> str | None:
    """String SID of the process token user (``S-1-5-21-...``), or None (POSIX: None)."""
    return _current_user_sid()
