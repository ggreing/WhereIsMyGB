r"""Read-only facts about the running system for ``whereismygb doctor`` (DESIGN §10.1).

* :func:`os_info`: OS name, release, version, Windows build number and machine type.
* :func:`is_frozen`: whether whereismygb runs from a frozen executable (PyInstaller).
* :func:`cpu_features`: AVX / AVX2 / AVX-512F via ``IsProcessorFeaturePresent`` (for the
  local engine of v0.2; nothing in v0.1 depends on it).
* :func:`total_ram_bytes`: installed physical memory (``GlobalMemoryStatusEx``), and
  :func:`physical_core_count`: physical cores (``GetLogicalProcessorInformationEx``,
  ``RelationProcessorCore``), both for the local AI engine (model choice, threads).
* :func:`vc_runtime_version`: the Visual C++ 2015-2022 redistributable recorded under
  ``HKLM\SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes\<arch>`` (64-bit and
  WOW6432Node views), read through ``platform.recycle.registry_reader`` (``KEY_READ``
  only; tests replace it).

Nothing here changes system state. On non-Windows platforms the Windows-only probes
return None.
"""

from __future__ import annotations

import os
import platform
import sys
from dataclasses import dataclass

from whereismygb.platform import recycle

__all__ = [
    "MIN_WINDOWS_BUILD",
    "OsInfo",
    "cpu_features",
    "is_frozen",
    "os_info",
    "physical_core_count",
    "total_ram_bytes",
    "vc_runtime_version",
]

#: Windows 10 22H2 (DESIGN §11 minimum).
MIN_WINDOWS_BUILD = 19045
_WIN11_BUILD = 22000

_VC_KEYS = (
    r"SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes",
    r"SOFTWARE\WOW6432Node\Microsoft\VisualStudio\14.0\VC\Runtimes",
)
_VC_ARCH = {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64", "x86": "x86"}

# IsProcessorFeaturePresent feature ids (winnt.h).
_PF_FEATURES = {"avx": 39, "avx2": 40, "avx512f": 41}


@dataclass(frozen=True, slots=True)
class OsInfo:
    system: str
    """``Windows``, ``Linux``, ``Darwin``."""
    release: str
    """``10`` / ``11`` on Windows; the kernel release elsewhere."""
    version: str
    build: int | None
    """Windows build number (None elsewhere)."""
    machine: str


def os_info() -> OsInfo:
    """The running OS (no file system access)."""
    machine = platform.machine() or "unknown"
    if sys.platform == "win32":
        v = sys.getwindowsversion()
        release = "11" if v.build >= _WIN11_BUILD else str(v.major)
        return OsInfo("Windows", release, f"{v.major}.{v.minor}.{v.build}", int(v.build), machine)
    else:
        return OsInfo(
            platform.system() or sys.platform, platform.release(), platform.version(), None, machine
        )


def is_frozen() -> bool:
    """True when running from a frozen executable (``sys.frozen``)."""
    return bool(getattr(sys, "frozen", False))


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _IsProcessorFeaturePresent = _kernel32.IsProcessorFeaturePresent
    _IsProcessorFeaturePresent.argtypes = [wintypes.DWORD]
    _IsProcessorFeaturePresent.restype = wintypes.BOOL

    def _feature(feature_id: int) -> bool:
        return bool(_IsProcessorFeaturePresent(feature_id))

    class _MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", wintypes.DWORD),
            ("dwMemoryLoad", wintypes.DWORD),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    _GlobalMemoryStatusEx = _kernel32.GlobalMemoryStatusEx
    _GlobalMemoryStatusEx.argtypes = [ctypes.POINTER(_MEMORYSTATUSEX)]
    _GlobalMemoryStatusEx.restype = wintypes.BOOL
    _GetLogicalProcessorInformationEx = _kernel32.GetLogicalProcessorInformationEx
    _GetLogicalProcessorInformationEx.argtypes = [
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _GetLogicalProcessorInformationEx.restype = wintypes.BOOL
    _RELATION_PROCESSOR_CORE = 0

    def _total_ram() -> int | None:
        status = _MEMORYSTATUSEX()
        status.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        if not _GlobalMemoryStatusEx(ctypes.byref(status)):
            return None
        return int(status.ullTotalPhys)

    def _physical_cores() -> int | None:
        size = wintypes.DWORD(0)
        _GetLogicalProcessorInformationEx(_RELATION_PROCESSOR_CORE, None, ctypes.byref(size))
        if size.value == 0 or size.value > 1 << 20:
            return None
        buf = ctypes.create_string_buffer(size.value)
        if not _GetLogicalProcessorInformationEx(
            _RELATION_PROCESSOR_CORE, ctypes.cast(buf, ctypes.c_void_p), ctypes.byref(size)
        ):
            return None
        # SYSTEM_LOGICAL_PROCESSOR_INFORMATION_EX records: DWORD Relationship, DWORD Size.
        count = offset = 0
        raw = buf.raw[: size.value]
        while offset + 8 <= len(raw):
            rec_size = int.from_bytes(raw[offset + 4 : offset + 8], "little")
            if rec_size <= 0:
                break
            if int.from_bytes(raw[offset : offset + 4], "little") == _RELATION_PROCESSOR_CORE:
                count += 1
            offset += rec_size
        return count or None

else:

    def _feature(feature_id: int) -> bool:
        return False

    def _total_ram() -> int | None:
        try:
            return int(os.sysconf("SC_PAGE_SIZE")) * int(os.sysconf("SC_PHYS_PAGES"))
        except (AttributeError, OSError, ValueError):
            return None

    def _physical_cores() -> int | None:
        return None


def cpu_features() -> dict[str, bool] | None:
    """``{"avx": ..., "avx2": ..., "avx512f": ...}`` on Windows; None elsewhere."""
    if sys.platform == "win32":
        return {name: _feature(fid) for name, fid in _PF_FEATURES.items()}
    else:
        return None


def total_ram_bytes() -> int | None:
    """Installed physical memory in bytes, or None when it cannot be read."""
    try:
        return _total_ram()
    except OSError:
        return None


def physical_core_count() -> int:
    """Physical CPU cores (logical processors / 2 when the count cannot be read; >= 1)."""
    try:
        cores = _physical_cores()
    except OSError:
        cores = None
    if cores:
        return cores
    return max(1, (os.cpu_count() or 2) // 2)


def vc_runtime_version(machine: str | None = None) -> str | None:
    """Version of the installed VC++ 2015-2022 runtime for this architecture, or None.

    Raises nothing: a missing key, ``Installed`` not 1 or a value of the wrong type all
    give None.
    """
    arch = _VC_ARCH.get((machine or platform.machine()).casefold())
    if arch is None:
        return None
    for base in _VC_KEYS:
        sub = f"{base}\\{arch}"
        installed = recycle.registry_reader(recycle.HKLM, sub, "Installed")
        if installed != 1 or isinstance(installed, bool):
            continue
        version = recycle.registry_reader(recycle.HKLM, sub, "Version")
        if isinstance(version, str) and version.strip():
            return version.strip()
        return "installed"
    return None
