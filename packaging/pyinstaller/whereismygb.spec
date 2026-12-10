# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for the Windows x64 preview exe (ADR-0008, DESIGN §12).
#
#   uv sync --locked --group build
#   uv run --locked --group build pyinstaller packaging/pyinstaller/whereismygb.spec ^
#       --noconfirm --clean --distpath dist/pyinstaller --workpath build/pyinstaller
#   uv run --group build python packaging/check_exe.py dist/pyinstaller/whereismygb
#
# Decisions:
# * onedir (never onefile: onefile unpacks to %TEMP% on every start, is slow and trips
#   antivirus heuristics); the folder is zipped as whereismygb-<version>-win-x64.zip.
# * no UPX (upx=False everywhere, and UPX is never installed on the runners).
# * console app; PyInstaller's default manifest is kept and embedded. It declares
#   longPathAware=true and requestedExecutionLevel=asInvoker; packaging/check_exe.py
#   verifies both on the built exe.
# * version resource generated from src/whereismygb/__about__.py.
# * the rule catalog (rules/catalog/*.yaml) is collected as data, at the path
#   importlib.resources expects.
# * the .dist-info folders (licence texts) of all bundled distributions are copied.
# * pywin32 is imported lazily in trash/shellop.py; its modules are listed as hidden
#   imports so the recycle executor is always bundled.
import re
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata
from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo,
    StringFileInfo,
    StringStruct,
    StringTable,
    VarFileInfo,
    VarStruct,
    VSVersionInfo,
)

ROOT = Path(SPECPATH).resolve().parents[1]  # noqa: F821 (SPECPATH is set by PyInstaller)
ABOUT = (ROOT / "src" / "whereismygb" / "__about__.py").read_text(encoding="utf-8")
VERSION = re.search(r'^__version__ = "([^"]+)"$', ABOUT, re.MULTILINE).group(1)
_nums = [int(n) for n in re.findall(r"\d+", VERSION)[:3]]
VERSION_TUPLE = tuple(_nums + [0] * (4 - len(_nums)))

version_info = VSVersionInfo(
    ffi=FixedFileInfo(
        filevers=VERSION_TUPLE,
        prodvers=VERSION_TUPLE,
        mask=0x3F,
        flags=0x0,
        OS=0x40004,  # VOS_NT_WINDOWS32
        fileType=0x1,  # VFT_APP
        subtype=0x0,
        date=(0, 0),
    ),
    kids=[
        StringFileInfo(
            [
                StringTable(
                    "040904B0",  # U.S. English, Unicode
                    [
                        StringStruct("CompanyName", "ggreing"),
                        StringStruct("FileDescription", "WhereIsMyGB (whereismygb)"),
                        StringStruct("FileVersion", VERSION),
                        StringStruct("InternalName", "whereismygb"),
                        StringStruct("LegalCopyright", "Copyright (c) 2026 ggreing. MIT License."),
                        StringStruct("OriginalFilename", "whereismygb.exe"),
                        StringStruct("ProductName", "WhereIsMyGB"),
                        StringStruct("ProductVersion", VERSION),
                    ],
                )
            ]
        ),
        VarFileInfo([VarStruct("Translation", [0x0409, 1200])]),
    ],
)

datas = collect_data_files(
    "whereismygb",
    includes=["rules/catalog/*.yaml"],
)

# License texts of everything bundled (see THIRD_PARTY_NOTICES.md): each runtime
# distribution's .dist-info (METADATA + licenses/) and the Click licence Typer vendors.
RUNTIME_DISTS = [
    "typer",
    "rich",
    "platformdirs",
    "pyyaml",
    "pywin32",
    "markdown-it-py",
    "mdurl",
    "pygments",
    "annotated-doc",
    "colorama",
    "shellingham",
    # Typer 0.28+ imports pydantic at run time
    "pydantic",
    "pydantic-core",
    "annotated-types",
    "typing-inspection",
    "typing-extensions",
]
for _dist in RUNTIME_DISTS:
    datas += copy_metadata(_dist)
datas += collect_data_files("typer", includes=["_click/LICENSE.txt"])
# CPython's LICENSE.txt (python.org Windows build: PSF licence, bzip2, libffi, OpenSSL's
# Apache-2.0, the terms for the Microsoft runtime DLLs) and CPython's "Licenses and
# Acknowledgements for Incorporated Software" (Doc/license.rst: expat, libmpdec, zlib,
# OpenSSL, mimalloc, ...), kept verbatim in packaging/licenses/. check_exe.py requires both.
_python_license = Path(sys.base_prefix) / "LICENSE.txt"
if _python_license.is_file():
    datas.append((str(_python_license), "python"))
datas.append((str(ROOT / "packaging" / "licenses" / "cpython-3.13-license.rst"), "python"))

# The console exe is CLI-only: the desktop window (whereismygb.gui, PySide6/Qt) gets its
# own windowed build (ADR-0010). The dev environment has PySide6 installed, so keep both
# the package and Qt out explicitly; `whereismygb gui` in this exe then says to use the app.
GUI_EXCLUDES = ["whereismygb.gui", "PySide6", "shiboken6"]
hiddenimports = [
    m for m in collect_submodules("whereismygb") if not m.startswith("whereismygb.gui")
] + [
    "pythoncom",
    "pywintypes",
    "win32com.shell.shell",
    "win32com.shell.shellcon",
    "win32com.server.policy",
    "win32com.server.exception",
]

a = Analysis(  # noqa: F821
    [str(ROOT / "packaging" / "pyinstaller" / "whereismygb_entry.py")],
    pathex=[str(ROOT / "src")],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # nothing imports Tk; the GUI and Qt belong to the windowed build (see GUI_EXCLUDES)
    excludes=["tkinter", "_tkinter", *GUI_EXCLUDES],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="whereismygb",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon="NONE",
    version=version_info,
    uac_admin=False,
    uac_uiaccess=False,
    embed_manifest=True,
)

coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="whereismygb",
)
