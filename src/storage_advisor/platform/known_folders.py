r"""Known folder lookup with ``SHGetKnownFolderPath`` (DESIGN §6.1 [0], §6.3 rule 1).

Known folders are resolved through the shell API, never through environment variables, so
Known Folder Move redirections (e.g. Desktop moved into OneDrive) are seen. The lookup uses
``KF_FLAG_DONT_VERIFY``: the shell returns the configured path without checking, creating
or opening the folder, so no file system call reaches a (possibly cloud-backed) folder.

Only path strings are returned. Callers compare them as path keys; nothing here opens,
lists or stats a folder. On non-Windows platforms every lookup returns None.
"""

from __future__ import annotations

import sys
import uuid

__all__ = ["KNOWN_FOLDER_IDS", "all_known_folders", "known_folder_path"]

#: Known folder names used by the rule templates (``${KNOWN:<name>}``) -> FOLDERID GUID.
KNOWN_FOLDER_IDS: dict[str, str] = {
    "Profile": "5E6C858F-0E22-4760-9AFE-EA3317B67173",
    "UserProfiles": "0762D272-C50A-4BB0-A382-697DCD729B80",
    "Public": "DFDF76A2-C82A-4D63-906A-5644AC457385",
    "Desktop": "B4BFCC3A-DB2C-424C-B029-7FE99A87C641",
    "Documents": "FDD39AD0-238F-46AF-ADB4-6C85480369C7",
    "Downloads": "374DE290-123F-4565-9164-39C4925E467B",
    "Music": "4BD8D571-6D19-48D3-BE97-422220080E43",
    "Pictures": "33E28130-4E1E-4676-835A-98395C3BC3BB",
    "Videos": "18989B1D-99B5-455B-841C-AB7C74E4DDFC",
    "SavedGames": "4C5C32FF-BB9D-43B0-B5B4-2D72E54EAAA4",
    "Favorites": "1777F761-68AD-4D8A-87BD-30B759FA33DD",
    "Contacts": "56784854-C6CB-462B-8169-88E350ACB882",
    "Links": "BFB9D5E0-C6A9-404C-B2B2-AE6DB6AF4968",
    "Searches": "7D1D3A04-DEBB-4115-95CF-2F29DA2920DA",
    "OneDrive": "A52BBA46-E9E1-435F-B3D9-28DAA648C0F6",
    "RoamingAppData": "3EB685DB-65F9-4CF6-A03A-E3EF65729F3D",
    "LocalAppData": "F1B32785-6FBA-4FCF-9D55-7B8E7F157091",
    "LocalAppDataLow": "A520A1A4-1780-4FF6-BD18-167343C5AF16",
    "UserProgramFiles": "5CD7AEE2-2219-4A67-B85D-6C9CE15660CB",
    "ProgramFiles": "905E63B6-C1BF-494E-B29C-65B732D3D21A",
    "ProgramFilesX86": "7C5A40EF-A0FB-4BFC-874A-C0F2E0B9FA8E",
    "ProgramData": "62AB5D82-FDC1-4DC3-A9DD-070D1D495D97",
    "Windows": "F38BF404-1D43-42F2-9305-67DE0B28FC23",
}

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _KF_FLAG_DONT_VERIFY = 0x00004000

    class _GUID(ctypes.Structure):
        _fields_ = (("data", ctypes.c_ubyte * 16),)

    _shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    _ole32 = ctypes.WinDLL("ole32", use_last_error=True)

    _SHGetKnownFolderPath = _shell32.SHGetKnownFolderPath
    _SHGetKnownFolderPath.argtypes = [
        ctypes.POINTER(_GUID),
        wintypes.DWORD,
        wintypes.HANDLE,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    _SHGetKnownFolderPath.restype = ctypes.c_long  # HRESULT

    _CoTaskMemFree = _ole32.CoTaskMemFree
    _CoTaskMemFree.argtypes = [ctypes.c_void_p]
    _CoTaskMemFree.restype = None

    def _lookup(guid_text: str) -> str | None:
        guid = _GUID()
        guid.data[:] = list(uuid.UUID(guid_text).bytes_le)
        out = ctypes.c_void_p()
        hr = _SHGetKnownFolderPath(ctypes.byref(guid), _KF_FLAG_DONT_VERIFY, None, out)
        try:
            if hr != 0 or not out.value:
                return None
            value = ctypes.wstring_at(out.value)
        finally:
            if out.value:
                _CoTaskMemFree(out)
        return value or None

else:

    def _lookup(guid_text: str) -> str | None:
        return None


def known_folder_path(name: str) -> str | None:
    """Return the configured path of the known folder ``name`` (a ``KNOWN_FOLDER_IDS``
    key), or None if it is unknown, not defined on this system, or not on Windows.

    The folder is never opened or verified (``KF_FLAG_DONT_VERIFY``).
    """
    guid = KNOWN_FOLDER_IDS.get(name)
    if guid is None:
        return None
    try:
        return _lookup(guid)
    except OSError:
        return None


def all_known_folders() -> dict[str, str]:
    """Every resolvable known folder from ``KNOWN_FOLDER_IDS`` (name -> path string)."""
    found: dict[str, str] = {}
    for name in KNOWN_FOLDER_IDS:
        path = known_folder_path(name)
        if path:
            found[name] = path
    return found
