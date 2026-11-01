"""M0-S1 spike probe: send ONE path to the Recycle Bin with one method and report what happened.

Usage:
    python probe.py --method ifo|send2trash|shfileop --target PATH [options]

Prints a single JSON object on stdout. The verdict is decided empirically:
  * recycled  - target is gone and a new $I/$R pair whose original path names the target
                appeared in a scanned $Recycle.Bin\\<SID> directory
  * permanent - target is gone and no matching new $I/$R pair appeared
  * refused   - target still exists (operation failed / was cancelled)
  * partial   - target still exists but something matching was recycled (directory case)

This is throw-away spike code (DESIGN section 13 M0-S1, ADR-0004). It is NOT the product executor.
Requires pywin32 (and send2trash for --method send2trash). Run it as a NON-admin user.
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import datetime as _dt
import json
import os
import struct
import sys
import threading
import time
import traceback
import winreg

# --------------------------------------------------------------------------------------
# Constants
# --------------------------------------------------------------------------------------
FOF_SILENT = 0x0004
FOF_NOCONFIRMATION = 0x0010
FOF_ALLOWUNDO = 0x0040
FOF_NOERRORUI = 0x0400
FOF_WANTNUKEWARNING = 0x4000
FOFX_RECYCLEONDELETE = 0x00080000
FOFX_EARLYFAILURE = 0x00100000
FO_DELETE = 3

# Flags the design (DESIGN 7.1 step 7 / ADR-0004) prescribes for IFileOperation.
DESIGN_IFO_FLAGS = (
    FOFX_RECYCLEONDELETE | FOF_NOCONFIRMATION | FOF_NOERRORUI | FOF_SILENT | FOFX_EARLYFAILURE
)
LEGACY_SHFILEOP_FLAGS = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_NOERRORUI | FOF_SILENT

TSF_NAMES = [
    (0x0001, "TSF_FAIL_EXIST"),
    (0x0002, "TSF_RENAME_EXIST"),
    (0x0004, "TSF_OVERWRITE_EXIST"),
    (0x0008, "TSF_ALLOW_DECRYPTION"),
    (0x0010, "TSF_NO_SECURITY"),
    (0x0020, "TSF_COPY_CREATION_TIME"),
    (0x0040, "TSF_COPY_WRITE_TIME"),
    # 0x80 is shared: TSF_USE_FULL_ACCESS (copy) / TSF_DELETE_RECYCLE_IF_POSSIBLE (delete)
    (0x0080, "TSF_DELETE_RECYCLE_IF_POSSIBLE"),
    (0x0100, "TSF_COPY_HARD_LINK"),
    (0x0200, "TSF_COPY_LOCALIZED_NAME"),
    (0x0400, "TSF_MOVE_AS_COPY_DELETE"),
    (0x0800, "TSF_SUSPEND_SHELLEVENTS"),
    (0x1000, "UNDOCUMENTED_0x1000"),  # seen on descendants during the permanent-delete fallback
]
TSF_DELETE_RECYCLE_IF_POSSIBLE = 0x80

E_ABORT = -2147467260  # 0x80004004
E_FAIL = -2147467259  # 0x80004005
HR_ERROR_CANCELLED = -2147023673  # 0x800704C7 = HRESULT_FROM_WIN32(ERROR_CANCELLED)

GENERIC_NONE = 0
FILE_READ_ATTRIBUTES = 0x80
FILE_SHARE_ALL = 0x1 | 0x2 | 0x4
OPEN_EXISTING = 3
FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
INVALID_HANDLE_VALUE = wt.HANDLE(-1).value

DRIVE_TYPES = {
    0: "UNKNOWN",
    1: "NO_ROOT_DIR",
    2: "REMOVABLE",
    3: "FIXED",
    4: "REMOTE",
    5: "CDROM",
    6: "RAMDISK",
}

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)

k32.CreateFileW.restype = wt.HANDLE
k32.CreateFileW.argtypes = [
    wt.LPCWSTR,
    wt.DWORD,
    wt.DWORD,
    wt.LPVOID,
    wt.DWORD,
    wt.DWORD,
    wt.HANDLE,
]
k32.CloseHandle.argtypes = [wt.HANDLE]
k32.GetFinalPathNameByHandleW.restype = wt.DWORD
k32.GetFinalPathNameByHandleW.argtypes = [wt.HANDLE, wt.LPWSTR, wt.DWORD, wt.DWORD]
k32.GetVolumePathNameW.restype = wt.BOOL
k32.GetVolumePathNameW.argtypes = [wt.LPCWSTR, wt.LPWSTR, wt.DWORD]
k32.GetDriveTypeW.restype = wt.UINT
k32.GetDriveTypeW.argtypes = [wt.LPCWSTR]
k32.QueryDosDeviceW.restype = wt.DWORD
k32.QueryDosDeviceW.argtypes = [wt.LPCWSTR, wt.LPWSTR, wt.DWORD]
k32.GetVolumeInformationW.restype = wt.BOOL
k32.GetVolumeInformationW.argtypes = [
    wt.LPCWSTR,
    wt.LPWSTR,
    wt.DWORD,
    ctypes.POINTER(wt.DWORD),
    ctypes.POINTER(wt.DWORD),
    ctypes.POINTER(wt.DWORD),
    wt.LPWSTR,
    wt.DWORD,
]
k32.GetVolumeNameForVolumeMountPointW.restype = wt.BOOL
k32.GetVolumeNameForVolumeMountPointW.argtypes = [wt.LPCWSTR, wt.LPWSTR, wt.DWORD]


class SHQUERYRBINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("i64Size", ctypes.c_longlong),
        ("i64NumItems", ctypes.c_longlong),
    ]


class SHFILEOPSTRUCTW(ctypes.Structure):
    # Natural (8-byte) packing on x64, matching shellapi.h.
    _fields_ = [
        ("hwnd", wt.HWND),
        ("wFunc", wt.UINT),
        ("pFrom", wt.LPVOID),
        ("pTo", wt.LPVOID),
        ("fFlags", wt.WORD),
        ("fAnyOperationsAborted", wt.BOOL),
        ("hNameMappings", wt.LPVOID),
        ("lpszProgressTitle", wt.LPCWSTR),
    ]


shell32.SHQueryRecycleBinW.restype = ctypes.c_long
shell32.SHQueryRecycleBinW.argtypes = [wt.LPCWSTR, ctypes.POINTER(SHQUERYRBINFO)]
shell32.SHFileOperationW.restype = ctypes.c_int
shell32.SHFileOperationW.argtypes = [ctypes.POINTER(SHFILEOPSTRUCTW)]


# --------------------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------------------
def hx(v: int | None) -> str | None:
    if v is None:
        return None
    return "0x%08X" % (v & 0xFFFFFFFF)


HR_NAMES = {  # COPYENGINE_* values copied from Windows SDK 10.0.22621 um/sherrors.h
    0x00000000: "S_OK",
    0x00270001: "COPYENGINE_S_YES",
    0x00270003: "COPYENGINE_S_NOT_HANDLED",
    0x00270004: "COPYENGINE_S_USER_RETRY",
    0x00270005: "COPYENGINE_S_USER_IGNORED",
    0x00270006: "COPYENGINE_S_MERGE",
    0x00270008: "COPYENGINE_S_DONT_PROCESS_CHILDREN",
    0x0027000A: "COPYENGINE_S_ALREADY_DONE",
    0x0027000B: "COPYENGINE_S_PENDING",
    0x0027000C: "COPYENGINE_S_KEEP_BOTH",
    0x0027000D: "COPYENGINE_S_CLOSE_PROGRAM",
    0x0027000E: "COPYENGINE_S_COLLISIONRESOLVED",
    0x0027000F: "COPYENGINE_S_PROGRESS_PAUSE",
    0x00270010: "COPYENGINE_S_PENDING_DELETE",
    0x80270000: "COPYENGINE_E_USER_CANCELLED",
    0x80270001: "COPYENGINE_E_CANCELLED",
    0x80270002: "COPYENGINE_E_REQUIRES_ELEVATION",
    0x80270003: "COPYENGINE_E_SAME_FILE",
    0x80270004: "COPYENGINE_E_DIFF_DIR",
    0x80270005: "COPYENGINE_E_MANY_SRC_1_DEST",
    0x80270009: "COPYENGINE_E_DEST_SUBTREE",
    0x8027000A: "COPYENGINE_E_DEST_SAME_TREE",
    0x8027000B: "COPYENGINE_E_FLD_IS_FILE_DEST",
    0x8027000C: "COPYENGINE_E_FILE_IS_FLD_DEST",
    0x8027000D: "COPYENGINE_E_FILE_TOO_LARGE",
    0x8027000E: "COPYENGINE_E_REMOVABLE_FULL",
    0x8027000F: "COPYENGINE_E_DEST_IS_RO_CD",
    0x80270010: "COPYENGINE_E_DEST_IS_RW_CD",
    0x80270011: "COPYENGINE_E_DEST_IS_R_CD",
    0x80270012: "COPYENGINE_E_DEST_IS_RO_DVD",
    0x80270013: "COPYENGINE_E_DEST_IS_RW_DVD",
    0x80270014: "COPYENGINE_E_DEST_IS_R_DVD",
    0x80270015: "COPYENGINE_E_SRC_IS_RO_CD",
    0x80270016: "COPYENGINE_E_SRC_IS_RW_CD",
    0x80270017: "COPYENGINE_E_SRC_IS_R_CD",
    0x80270018: "COPYENGINE_E_SRC_IS_RO_DVD",
    0x80270019: "COPYENGINE_E_SRC_IS_RW_DVD",
    0x8027001A: "COPYENGINE_E_SRC_IS_R_DVD",
    0x8027001B: "COPYENGINE_E_INVALID_FILES_SRC",
    0x8027001C: "COPYENGINE_E_INVALID_FILES_DEST",
    0x8027001D: "COPYENGINE_E_PATH_TOO_DEEP_SRC",
    0x8027001E: "COPYENGINE_E_PATH_TOO_DEEP_DEST",
    0x8027001F: "COPYENGINE_E_ROOT_DIR_SRC",
    0x80270020: "COPYENGINE_E_ROOT_DIR_DEST",
    0x80270021: "COPYENGINE_E_ACCESS_DENIED_SRC",
    0x80270022: "COPYENGINE_E_ACCESS_DENIED_DEST",
    0x80270023: "COPYENGINE_E_PATH_NOT_FOUND_SRC",
    0x80270024: "COPYENGINE_E_PATH_NOT_FOUND_DEST",
    0x80270025: "COPYENGINE_E_NET_DISCONNECT_SRC",
    0x80270026: "COPYENGINE_E_NET_DISCONNECT_DEST",
    0x80270027: "COPYENGINE_E_SHARING_VIOLATION_SRC",
    0x80270028: "COPYENGINE_E_SHARING_VIOLATION_DEST",
    0x80270029: "COPYENGINE_E_ALREADY_EXISTS_NORMAL",
    0x8027002A: "COPYENGINE_E_ALREADY_EXISTS_READONLY",
    0x8027002B: "COPYENGINE_E_ALREADY_EXISTS_SYSTEM",
    0x8027002C: "COPYENGINE_E_ALREADY_EXISTS_FOLDER",
    0x8027002D: "COPYENGINE_E_STREAM_LOSS",
    0x8027002E: "COPYENGINE_E_EA_LOSS",
    0x8027002F: "COPYENGINE_E_PROPERTY_LOSS",
    0x80270030: "COPYENGINE_E_PROPERTIES_LOSS",
    0x80270031: "COPYENGINE_E_ENCRYPTION_LOSS",
    0x80270032: "COPYENGINE_E_DISK_FULL",
    0x80270033: "COPYENGINE_E_DISK_FULL_CLEAN",
    0x80270034: "COPYENGINE_E_EA_NOT_SUPPORTED",
    0x80270035: "COPYENGINE_E_CANT_REACH_SOURCE|COPYENGINE_E_RECYCLE_UNKNOWN_ERROR",
    0x80270036: "COPYENGINE_E_RECYCLE_FORCE_NUKE",
    0x80270037: "COPYENGINE_E_RECYCLE_SIZE_TOO_BIG",
    0x80270038: "COPYENGINE_E_RECYCLE_PATH_TOO_LONG",
    0x8027003A: "COPYENGINE_E_RECYCLE_BIN_NOT_FOUND",
    0x8027003B: "COPYENGINE_E_NEWFILE_NAME_TOO_LONG",
    0x8027003C: "COPYENGINE_E_NEWFOLDER_NAME_TOO_LONG",
    0x8027003D: "COPYENGINE_E_DIR_NOT_EMPTY",
    0x8027003E: "COPYENGINE_E_FAT_MAX_IN_ROOT",
    0x8027003F: "COPYENGINE_E_ACCESSDENIED_READONLY",
    0x80270040: "COPYENGINE_E_REDIRECTED_TO_WEBPAGE",
    0x80270041: "COPYENGINE_E_SERVER_BAD_FILE_TYPE",
    0x80270042: "COPYENGINE_E_INTERNET_ITEM_UNAVAILABLE",
    0x80270043: "COPYENGINE_E_CANNOT_MOVE_FROM_RECYCLE_BIN",
    0x80270044: "COPYENGINE_E_CANNOT_MOVE_SHARED_FOLDER",
    0x80270045: "COPYENGINE_E_INTERNET_ITEM_STORAGE_PROVIDER_ERROR",
    0x80270046: "COPYENGINE_E_INTERNET_ITEM_STORAGE_PROVIDER_PAUSED",
    0x80270047: "COPYENGINE_E_REQUIRES_EDP_CONSENT",
    0x80270048: "COPYENGINE_E_BLOCKED_BY_EDP_POLICY",
    0x80270049: "COPYENGINE_E_REQUIRES_EDP_CONSENT_FOR_REMOVABLE_DRIVE",
    0x8027004A: "COPYENGINE_E_BLOCKED_BY_EDP_FOR_REMOVABLE_DRIVE",
    0x8027004B: "COPYENGINE_E_RMS_REQUIRES_EDP_CONSENT_FOR_REMOVABLE_DRIVE",
    0x8027004C: "COPYENGINE_E_RMS_BLOCKED_BY_EDP_FOR_REMOVABLE_DRIVE",
    0x8027004D: "COPYENGINE_E_WARNED_BY_DLP_POLICY",
    0x8027004E: "COPYENGINE_E_BLOCKED_BY_DLP_POLICY",
    0x8027004F: "COPYENGINE_E_SILENT_FAIL_BY_DLP_POLICY",
    0x80004004: "E_ABORT",
    0x80004005: "E_FAIL",
    0x80070002: "HRESULT_FROM_WIN32(ERROR_FILE_NOT_FOUND)",
    0x80070003: "HRESULT_FROM_WIN32(ERROR_PATH_NOT_FOUND)",
    0x80070005: "E_ACCESSDENIED",
    0x80070020: "HRESULT_FROM_WIN32(ERROR_SHARING_VIOLATION)",
    0x8007007B: "HRESULT_FROM_WIN32(ERROR_INVALID_NAME)",
    0x800700CE: "HRESULT_FROM_WIN32(ERROR_FILENAME_EXCED_RANGE)",
    0x800704C7: "HRESULT_FROM_WIN32(ERROR_CANCELLED)",
    0x80070057: "E_INVALIDARG",
}


def hr_name(v: int | None) -> str | None:
    if v is None:
        return None
    return HR_NAMES.get(v & 0xFFFFFFFF, hx(v))


def decode_tsf(flags: int) -> list[str]:
    names = [n for bit, n in TSF_NAMES if flags & bit]
    return names or ["TSF_NORMAL"]


def current_sid() -> str:
    import win32api
    import win32security

    tok = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32security.TOKEN_QUERY)
    sid = win32security.GetTokenInformation(tok, win32security.TokenUser)[0]
    return win32security.ConvertSidToStringSid(sid)


def is_elevated() -> bool:
    import win32api
    import win32security

    tok = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32security.TOKEN_QUERY)
    return bool(win32security.GetTokenInformation(tok, win32security.TokenElevation))


def ext_path(p: str) -> str:
    """Path usable by Python file APIs regardless of length."""
    if p.startswith("\\\\?\\"):
        return p
    return "\\\\?\\" + os.path.abspath(p)


def strip_ext(p: str) -> str:
    if p.startswith("\\\\?\\UNC\\"):
        return "\\" + p[7:]
    if p.startswith("\\\\?\\"):
        return p[4:]
    return p


def open_meta_handle(p: str):
    """Open like DESIGN 4.3 canonical(): FILE_READ_ATTRIBUTES, share R|W|D, backup semantics."""
    h = k32.CreateFileW(
        p,
        FILE_READ_ATTRIBUTES,
        FILE_SHARE_ALL,
        None,
        OPEN_EXISTING,
        FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT,
        None,
    )
    if h == INVALID_HANDLE_VALUE or h is None:
        return None, ctypes.get_last_error()
    return h, 0


def final_path(p: str) -> dict:
    h, err = open_meta_handle(p)
    if h is None:
        return {"ok": False, "win32_error": err}
    try:
        buf = ctypes.create_unicode_buffer(32768)
        n = k32.GetFinalPathNameByHandleW(h, buf, 32768, 0)  # FILE_NAME_NORMALIZED|VOLUME_NAME_DOS
        if n == 0:
            return {"ok": False, "win32_error": ctypes.get_last_error()}
        return {"ok": True, "raw": buf.value, "canonical": strip_ext(buf.value)}
    finally:
        k32.CloseHandle(h)


def volume_info(p: str) -> dict:
    info: dict = {}
    buf = ctypes.create_unicode_buffer(32768)
    if k32.GetVolumePathNameW(p, buf, 32768):
        root = buf.value
    else:
        info["GetVolumePathNameW_error"] = ctypes.get_last_error()
        plain_p = strip_ext(p)
        if len(plain_p) >= 2 and plain_p[1] == ":":
            root = plain_p[:2] + "\\"  # fall back to the drive root (e.g. a SUBST letter)
            info["volume_path_fallback"] = True
        else:
            return info
    info["volume_path_name"] = root
    info["drive_type"] = DRIVE_TYPES.get(k32.GetDriveTypeW(root), "?")
    fs = ctypes.create_unicode_buffer(64)
    label = ctypes.create_unicode_buffer(261)
    serial, maxlen, fsflags = wt.DWORD(), wt.DWORD(), wt.DWORD()
    if k32.GetVolumeInformationW(
        root, label, 261, ctypes.byref(serial), ctypes.byref(maxlen), ctypes.byref(fsflags), fs, 64
    ):
        info["fs_name"] = fs.value
        info["volume_serial"] = hx(serial.value)
    else:
        info["GetVolumeInformationW_error"] = ctypes.get_last_error()
    guid = ctypes.create_unicode_buffer(64)
    if k32.GetVolumeNameForVolumeMountPointW(root, guid, 64):
        info["volume_guid_path"] = guid.value
    else:
        info["GetVolumeNameForVolumeMountPointW_error"] = ctypes.get_last_error()
    plain = strip_ext(root)
    if len(plain) >= 2 and plain[1] == ":":
        dd = ctypes.create_unicode_buffer(32768)
        n = k32.QueryDosDeviceW(plain[:2], dd, 32768)
        info["QueryDosDeviceW"] = dd.value if n else None
        info["is_subst"] = bool(n) and dd.value.startswith("\\??\\")
    rb = SHQUERYRBINFO()
    rb.cbSize = ctypes.sizeof(SHQUERYRBINFO)
    hr = shell32.SHQueryRecycleBinW(plain, ctypes.byref(rb))
    info["SHQueryRecycleBinW"] = {"hr": hx(hr), "size": rb.i64Size, "items": rb.i64NumItems}
    return info


def bitbucket_settings(volume_guid_path: str | None) -> dict:
    """Read-only look at per-volume recycle settings in HKCU (no writes)."""
    out: dict = {}
    base = r"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume"
    if volume_guid_path:
        guid = volume_guid_path.rstrip("\\").split("Volume")[-1]
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base + "\\" + guid) as k:
                for name in ("MaxCapacity", "NukeOnDelete"):
                    try:
                        out[name] = winreg.QueryValueEx(k, name)[0]
                    except OSError:
                        out[name] = None
        except OSError:
            out["volume_key"] = "absent"
    for hive, hname in ((winreg.HKEY_CURRENT_USER, "HKCU"), (winreg.HKEY_LOCAL_MACHINE, "HKLM")):
        try:
            with winreg.OpenKey(
                hive, r"Software\Microsoft\Windows\CurrentVersion\Policies\Explorer"
            ) as k:
                out[f"{hname}_NoRecycleFiles"] = winreg.QueryValueEx(k, "NoRecycleFiles")[0]
        except OSError:
            out[f"{hname}_NoRecycleFiles"] = None
    return out


def parse_i_file(data: bytes) -> dict:
    """Parse a $I file (v1 Vista..8.1 fixed 520-byte name, v2 Win10+ length-prefixed)."""
    ver, size, ft = struct.unpack_from("<qqq", data, 0)
    if ver == 2:
        (nchars,) = struct.unpack_from("<i", data, 24)
        name = data[28 : 28 + nchars * 2].decode("utf-16-le", "replace").rstrip("\x00")
    else:
        name = data[24 : 24 + 520].decode("utf-16-le", "replace").split("\x00", 1)[0]
    deleted = None
    if ft > 0:
        deleted = (
            _dt.datetime(1601, 1, 1) + _dt.timedelta(microseconds=ft // 10)
        ).isoformat() + "Z"
    return {"version": ver, "size": size, "deleted_utc": deleted, "original_path": name}


def snapshot_bin(bin_dir: str) -> dict:
    """Return {$I name: parsed} for one $Recycle.Bin\\<SID> directory."""
    res: dict = {}
    try:
        with os.scandir(ext_path(bin_dir)) as it:
            for e in it:
                if not e.name.startswith("$I"):
                    continue
                try:
                    with open(e.path, "rb") as f:
                        res[e.name] = parse_i_file(f.read())
                except OSError as ex:
                    res[e.name] = {"error": str(ex)}
    except FileNotFoundError:
        return {"__missing__": True}
    except OSError as ex:
        return {"__error__": str(ex)}
    return res


def shell_bin_matches(token: str) -> dict:
    """Cross-check through the Shell's Recycle Bin folder (what Explorer shows)."""
    import pythoncom
    from win32com.shell import shell, shellcon

    out: dict = {"matches": [], "total": 0}
    try:
        pythoncom.CoInitialize()
        desktop = shell.SHGetDesktopFolder()
        pidl = shell.SHGetSpecialFolderLocation(0, shellcon.CSIDL_BITBUCKET)
        folder = desktop.BindToObject(pidl, None, shell.IID_IShellFolder)
        enum = folder.EnumObjects(
            0,
            shellcon.SHCONTF_FOLDERS | shellcon.SHCONTF_NONFOLDERS | shellcon.SHCONTF_INCLUDEHIDDEN,
        )
        for child in enum or []:
            out["total"] += 1
            disp = folder.GetDisplayNameOf(child, shellcon.SHGDN_NORMAL)
            parse = folder.GetDisplayNameOf(child, shellcon.SHGDN_FORPARSING)
            if token.casefold() in disp.casefold() or token.casefold() in parse.casefold():
                out["matches"].append({"display": disp, "parsing": parse})
    except Exception as ex:  # noqa: BLE001 - spike: record everything
        out["error"] = repr(ex)
    return out


# --------------------------------------------------------------------------------------
# Progress sink
# --------------------------------------------------------------------------------------
def make_sink(mode: str, events: list):
    """mode:
    observe          - record only, always S_OK
    enforce          - DESIGN 7.1: raise E_ABORT in PreDeleteItem when 0x80 is missing
    return-abort     - RETURN E_ABORT (int) from PreDeleteItem (tests if pywin32 honours return values)
    raise-abort      - RAISE COMException(E_ABORT) from PreDeleteItem
    raise-cancelled  - RAISE COMException(HRESULT_FROM_WIN32(ERROR_CANCELLED)) from PreDeleteItem
    post-abort       - PostDeleteItem raises E_ABORT when SUCCEEDED(hrDelete) and psiNewlyCreated is NULL
    design           - enforce + post-abort (the full DESIGN 7.1 step 7 sink)
    """
    from win32com.server.exception import COMException
    import pythoncom
    from win32com.server.policy import DefaultPolicy
    from win32com.shell import shell, shellcon

    def name_of(item):
        if item is None:
            return None
        try:
            return item.GetDisplayName(shellcon.SHGDN_FORPARSING)
        except Exception as ex:  # noqa: BLE001
            return f"<GetDisplayName failed: {ex!r}>"

    class Sink:
        _com_interfaces_ = [shell.IID_IFileOperationProgressSink]
        _public_methods_ = [
            "StartOperations",
            "FinishOperations",
            "PreRenameItem",
            "PostRenameItem",
            "PreMoveItem",
            "PostMoveItem",
            "PreCopyItem",
            "PostCopyItem",
            "PreDeleteItem",
            "PostDeleteItem",
            "PreNewItem",
            "PostNewItem",
            "UpdateProgress",
            "ResetTimer",
            "PauseTimer",
            "ResumeTimer",
        ]

        def StartOperations(self):
            events.append({"event": "StartOperations", "thread": threading.get_ident()})

        def FinishOperations(self, hrResult):
            events.append(
                {"event": "FinishOperations", "hr": hx(hrResult), "hr_name": hr_name(hrResult)}
            )

        def PreDeleteItem(self, dwFlags, item):
            ev = {
                "event": "PreDeleteItem",
                "flags": hx(dwFlags),
                "flags_decoded": decode_tsf(dwFlags),
                "recycle_if_possible": bool(dwFlags & TSF_DELETE_RECYCLE_IF_POSSIBLE),
                "item": name_of(item),
                "sink_action": "S_OK",
            }
            events.append(ev)
            if mode == "return-abort":
                ev["sink_action"] = "return E_ABORT"
                return E_ABORT
            if mode == "raise-abort":
                ev["sink_action"] = "raise E_ABORT"
                raise COMException(hresult=E_ABORT)
            if mode == "raise-cancelled":
                ev["sink_action"] = "raise HRESULT_FROM_WIN32(ERROR_CANCELLED)"
                raise COMException(hresult=HR_ERROR_CANCELLED)
            if mode in ("enforce", "design") and not (dwFlags & TSF_DELETE_RECYCLE_IF_POSSIBLE):
                ev["sink_action"] = "raise E_ABORT (no TSF_DELETE_RECYCLE_IF_POSSIBLE)"
                raise COMException(hresult=E_ABORT)
            return 0

        def PostDeleteItem(self, dwFlags, item, hrDelete, newlyCreated):
            # SUCCEEDED(hrDelete) but nothing was created in the Recycle Bin -> permanent delete
            # happened (file) or is about to happen (directory: children follow).
            alarm = newlyCreated is None and hrDelete >= 0
            act = mode in ("post-abort", "design") and alarm
            events.append(
                {
                    "event": "PostDeleteItem",
                    "flags": hx(dwFlags),
                    "flags_decoded": decode_tsf(dwFlags),
                    "item": name_of(item),
                    "hrDelete": hx(hrDelete),
                    "hrDelete_name": hr_name(hrDelete),
                    "psiNewlyCreated_is_null": newlyCreated is None,
                    "psiNewlyCreated": name_of(newlyCreated),
                    "alarm_succeeded_but_null": alarm,
                    "sink_action": "raise E_ABORT (alarm)" if act else "S_OK",
                }
            )
            if act:
                raise COMException(hresult=E_ABORT)

        def UpdateProgress(self, iWorkTotal, iWorkSoFar):
            pass

        def ResetTimer(self):
            pass

        def PauseTimer(self):
            pass

        def ResumeTimer(self):
            pass

        def PreRenameItem(self, *a):
            events.append({"event": "PreRenameItem"})

        def PostRenameItem(self, *a):
            events.append({"event": "PostRenameItem"})

        def PreMoveItem(self, *a):
            events.append({"event": "PreMoveItem"})

        def PostMoveItem(self, *a):
            events.append({"event": "PostMoveItem"})

        def PreCopyItem(self, *a):
            events.append({"event": "PreCopyItem"})

        def PostCopyItem(self, *a):
            events.append({"event": "PostCopyItem"})

        def PreNewItem(self, *a):
            events.append({"event": "PreNewItem"})

        def PostNewItem(self, *a):
            events.append({"event": "PostNewItem"})

    # pywin32 ships only the *gateway* (server side) for IFileOperationProgressSink, so
    # win32com.server.util.wrap()'s QueryInterface on the client side fails. Wrap the policy
    # object directly with the sink IID as gateway IID (same approach as send2trash).
    return pythoncom.WrapObject(DefaultPolicy(Sink()), shell.IID_IFileOperationProgressSink)


# --------------------------------------------------------------------------------------
# Methods
# --------------------------------------------------------------------------------------
def run_ifo(target: str, sink_mode: str, flags: int) -> dict:
    """One IFileOperation, one item, on a dedicated STA thread (DESIGN 7.1)."""
    result: dict = {"flags": hx(flags), "sink_mode": sink_mode, "events": []}

    def worker():
        import pythoncom
        import pywintypes
        from win32com.shell import shell

        pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
        try:
            try:
                item = shell.SHCreateItemFromParsingName(target, None, shell.IID_IShellItem)
            except pywintypes.com_error as ex:
                result["stage"] = "SHCreateItemFromParsingName"
                result["com_error"] = {
                    "hr": hx(ex.hresult),
                    "hr_name": hr_name(ex.hresult),
                    "msg": ex.strerror,
                }
                return
            fo = pythoncom.CoCreateInstance(
                shell.CLSID_FileOperation, None, pythoncom.CLSCTX_ALL, shell.IID_IFileOperation
            )
            fo.SetOperationFlags(flags)
            sink = make_sink(sink_mode, result["events"])
            try:
                fo.DeleteItem(item, sink)
                result["stage"] = "PerformOperations"
                rv = fo.PerformOperations()
                result["PerformOperations"] = {"raised": False, "return": repr(rv)}
            except pywintypes.com_error as ex:
                result["PerformOperations"] = {
                    "raised": True,
                    "hr": hx(ex.hresult),
                    "hr_name": hr_name(ex.hresult),
                    "msg": ex.strerror,
                }
            try:
                result["GetAnyOperationsAborted"] = bool(fo.GetAnyOperationsAborted())
            except pywintypes.com_error as ex:
                result["GetAnyOperationsAborted"] = {"error": hx(ex.hresult)}
        except Exception as ex:  # noqa: BLE001
            result["exception"] = repr(ex)
            result["traceback"] = traceback.format_exc()
        finally:
            pythoncom.CoUninitialize()

    t = threading.Thread(target=worker, name="ifo-sta")
    t.start()
    t.join()
    return result


def run_send2trash(target: str) -> dict:
    import send2trash
    from send2trash.win import send2trash as backend

    out = {
        "backend": f"{backend.__module__}.{backend.__name__}",
        "version": getattr(send2trash, "__version__", None),
    }
    try:
        send2trash.send2trash(target)
        out["raised"] = False
    except Exception as ex:  # noqa: BLE001
        out["raised"] = True
        out["exception"] = repr(ex)
    return out


DE_NAMES = {  # SHFileOperation legacy return codes (MS docs, "SHFileOperationW return value")
    0x02: "ERROR_FILE_NOT_FOUND",
    0x03: "ERROR_PATH_NOT_FOUND",
    0x05: "ERROR_ACCESS_DENIED",
    0x71: "DE_SAMEFILE",
    0x72: "DE_MANYSRC1DEST",
    0x73: "DE_DIFFDIR",
    0x74: "DE_ROOTDIR",
    0x75: "DE_OPCANCELLED",
    0x76: "DE_DESTSUBTREE",
    0x78: "DE_ACCESSDENIEDSRC",
    0x79: "DE_PATHTOODEEP",
    0x7A: "DE_MANYDEST",
    0x7C: "DE_INVALIDFILES",
    0x7D: "DE_DESTSAMETREE",
    0x7E: "DE_FLDDESTISFILE",
    0x80: "DE_FILEDESTISFLD",
    0x81: "DE_FILENAMETOOLONG",
    0x82: "DE_DEST_IS_CDROM",
    0x85: "DE_FILE_TOO_LARGE",
    0xB7: "DE_ERROR_MAX",
    0x402: "DE_ERROR_UNKNOWN",
    0x10000: "ERRORONDEST",
}


def run_shfileop(target: str, flags: int) -> dict:
    buf = ctypes.create_unicode_buffer(target + "\x00", len(target) + 2)  # double NUL terminated
    op = SHFILEOPSTRUCTW()
    op.hwnd = None
    op.wFunc = FO_DELETE
    op.pFrom = ctypes.cast(buf, wt.LPVOID)
    op.pTo = None
    op.fFlags = flags
    rc = shell32.SHFileOperationW(ctypes.byref(op))
    return {
        "flags": hx(flags),
        "return": hx(rc),
        "return_name": DE_NAMES.get(rc, "OK" if rc == 0 else hr_name(rc)),
        "fAnyOperationsAborted": bool(op.fAnyOperationsAborted),
    }


# --------------------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------------------
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--method", required=True, choices=["ifo", "send2trash", "shfileop"])
    ap.add_argument("--target", required=True, help="path passed verbatim to the method")
    ap.add_argument(
        "--sink-mode",
        default="observe",
        choices=[
            "observe", "enforce", "return-abort", "raise-abort", "raise-cancelled", "post-abort", "design",
        ],
    )
    ap.add_argument("--flags", help="override operation flags (hex)")
    ap.add_argument(
        "--bin-dir",
        action="append",
        default=[],
        help="extra $Recycle.Bin\\<SID> dir to scan (default: target volume + C:)",
    )
    ap.add_argument(
        "--hold-handle",
        action="append",
        default=[],
        help="open this path like canonical() and keep the handle during the operation",
    )
    ap.add_argument("--no-shell-check", action="store_true")
    args = ap.parse_args(argv)

    target = args.target
    probe_path = ext_path(strip_ext(target)) if not target.startswith("\\\\?\\") else target
    sid = current_sid()
    out: dict = {
        "probe": "m0_s1_recycle",
        "method": args.method,
        "target": target,
        "target_len": len(strip_ext(target)),
        "sid": sid,
        "elevated": is_elevated(),
        "python": sys.version.split()[0],
        "time_utc": _dt.datetime.now(_dt.timezone.utc).isoformat(),
    }
    try:
        import win32api  # noqa: F401
        from importlib.metadata import version as _v

        out["pywin32"] = _v("pywin32")
        out["send2trash"] = _v("Send2Trash")
    except Exception:  # noqa: BLE001
        pass

    out["exists_before"] = os.path.lexists(probe_path)
    out["is_dir"] = os.path.isdir(probe_path)
    out["final_path_via_target"] = final_path(target)
    out["final_path_via_ext"] = final_path(probe_path)
    vol = volume_info(strip_ext(target) if len(strip_ext(target)) < 250 else probe_path)
    out["volume"] = vol
    out["bitbucket"] = bitbucket_settings(vol.get("volume_guid_path"))

    bins = []
    vroot = strip_ext(vol.get("volume_path_name") or "C:\\")
    bins.append(os.path.join(vroot, "$Recycle.Bin", sid))
    canon = (out["final_path_via_ext"] or {}).get("canonical")
    if canon:
        croot = canon[:3]
        bins.append(os.path.join(croot, "$Recycle.Bin", sid))
    bins.append(os.path.join("C:\\", "$Recycle.Bin", sid))
    bins.extend(args.bin_dir)
    seen = set()
    bins = [b for b in bins if not (b.casefold() in seen or seen.add(b.casefold()))]
    before = {b: snapshot_bin(b) for b in bins}

    handles = []
    for hp in args.hold_handle:
        h, err = open_meta_handle(hp)
        handles.append({"path": hp, "opened": h is not None, "error": err, "_h": h})

    t0 = time.perf_counter()
    if args.method == "ifo":
        flags = int(args.flags, 16) if args.flags else DESIGN_IFO_FLAGS
        out["op"] = run_ifo(target, args.sink_mode, flags)
    elif args.method == "send2trash":
        out["op"] = run_send2trash(target)
    else:
        flags = int(args.flags, 16) if args.flags else LEGACY_SHFILEOP_FLAGS
        out["op"] = run_shfileop(target, flags)
    out["op_seconds"] = round(time.perf_counter() - t0, 3)

    for h in handles:
        if h["_h"] is not None:
            k32.CloseHandle(h.pop("_h"))
        else:
            h.pop("_h")
    if handles:
        out["held_handles"] = handles

    time.sleep(0.3)
    out["exists_after"] = os.path.lexists(probe_path)
    token = os.path.basename(strip_ext(target).rstrip("\\")).casefold()
    new_entries = []
    for b in bins:
        after = snapshot_bin(b)
        if "__missing__" in after or "__error__" in after:
            continue
        prev = before.get(b, {})
        for name, meta in after.items():
            if name in prev:
                continue
            opath = (meta.get("original_path") or "").casefold()
            r_name = "$R" + name[2:]
            new_entries.append(
                {
                    "bin_dir": b,
                    "i_file": name,
                    "r_exists": os.path.lexists(ext_path(os.path.join(b, r_name))),
                    "matches_target": token in opath,
                    **meta,
                }
            )
    out["new_bin_entries"] = new_entries
    out["bin_dirs_scanned"] = {
        b: (
            "missing"
            if "__missing__" in before[b]
            else before[b].get("__error__", f"{len(before[b])} $I")
        )
        for b in bins
    }
    matching = [e for e in new_entries if e["matches_target"]]
    if not args.no_shell_check:
        out["shell_recycle_bin"] = shell_bin_matches(token)

    if out["exists_before"] is False:
        verdict = "no-target"
    elif out["exists_after"]:
        verdict = "partial" if matching else "refused"
    else:
        verdict = "recycled" if matching else "permanent"
    out["verdict"] = verdict
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
