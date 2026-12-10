"""Shared pieces of ``whereismygb-app.spec`` (the installer bundle; ADR-0010).

``whereismygb.spec`` (the standalone console zip) deliberately does not import this module, so
the zip build stays exactly as released; ``tests/test_packaging.py`` checks that the two
agree on the runtime distributions and the GUI exclusions.

Imported by the spec through ``sys.path`` (PyInstaller executes specs, it does not import
them). PyInstaller itself is imported inside the functions that need it, so the tests can
import the constants and the Qt filter without the ``build`` dependency group.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
ABOUT = (ROOT / "src" / "whereismygb" / "__about__.py").read_text(encoding="utf-8")
_match = re.search(r'^__version__ = "([^"]+)"$', ABOUT, re.MULTILINE)
if _match is None:  # pragma: no cover - the source always has it
    raise SystemExit("cannot read __version__ from __about__.py")
VERSION = _match.group(1)
_nums = [int(n) for n in re.findall(r"\d+", VERSION)[:3]]
VERSION_TUPLE = tuple(_nums + [0] * (4 - len(_nums)))

ICON = ROOT / "src" / "whereismygb" / "gui" / "whereismygb.ico"

# The console exe never contains the window or Qt (same list as whereismygb.spec).
GUI_EXCLUDES = ["whereismygb.gui", "PySide6", "shiboken6"]

# Runtime distributions whose .dist-info (licence texts) are bundled (as in whereismygb.spec).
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
GUI_DISTS = ["PySide6-Essentials", "shiboken6"]
# The ``cloud`` extra (ADR-0014): the Claude SDK and every runtime dependency it pulls in
# (uv.lock), bundled with the window only. Their .dist-info carry the licence texts.
CLOUD_DISTS = [
    "anthropic",
    "anyio",
    "idna",
    "typing-extensions",
    "docstring-parser",
    "httpx2",
    "httpcore2",
    "h11",
    "truststore",
    "jiter",
    "opentelemetry-api",
    "pydantic",
    "pydantic-core",
    "annotated-types",
    "typing-inspection",
    "sniffio",
]
# The console exe never needs the Claude SDK (``llm.anthropic_backend`` imports it lazily
# and the command-line tool has no AI command): it stays out of whereismygb.exe's archive.
CLOUD_EXCLUDES = ["anthropic"]

# pywin32 is imported lazily by trash/shellop.py: keep the recycle executor in the bundle.
PYWIN32_HIDDEN = [
    "pythoncom",
    "pywintypes",
    "win32com.shell.shell",
    "win32com.shell.shellcon",
    "win32com.server.policy",
    "win32com.server.exception",
]

# --- Qt trimming (ADR-0010) -------------------------------------------------------------------
# The window uses QtCore, QtGui and QtWidgets only. Everything else PyInstaller's PySide6
# hooks may collect is dropped after the analysis:
#   * Qt DLLs other than Qt6Core/Qt6Gui/Qt6Widgets (and the PySide6 Python modules of them);
#   * plugins except platforms/qwindows (the real window), platforms/qoffscreen (the
#     headless --smoke build check) and imageformats/qico (the .ico window icon);
#     the Fusion style is built into QtWidgets, so no styles/ plugin is needed;
#   * translations/*.qm (the app does not load Qt's own translations; its texts come from
#     whereismygb.locales, and the folder dialog is the native Windows one);
#   * opengl32sw.dll (software OpenGL; widgets do not use OpenGL) and the Qt tools.
QT_MODULES = ("QtCore", "QtGui", "QtWidgets")
QT_DLLS = tuple(f"Qt6{m[2:]}.dll" for m in QT_MODULES)
QT_PLUGINS = ("platforms/qwindows.dll", "platforms/qoffscreen.dll", "imageformats/qico.dll")
QT_EXCLUDES = [
    f"PySide6.{m}"
    for m in (
        "QtNetwork",
        "QtOpenGL",
        "QtOpenGLWidgets",
        "QtQml",
        "QtQuick",
        "QtQuickWidgets",
        "QtSql",
        "QtSvg",
        "QtSvgWidgets",
        "QtPrintSupport",
        "QtDBus",
        "QtConcurrent",
        "QtXml",
        "QtTest",
        "QtUiTools",
        "QtDesigner",
        "QtHelp",
        "QtPdf",
        "QtPdfWidgets",
        "QtStateMachine",
        "QtGraphs",
        "QtCharts",
    )
]


def _qt_rel(dest: str) -> str | None:
    """``dest`` relative to ``PySide6/`` (forward slashes), or None outside PySide6."""
    norm = dest.replace("\\", "/")
    return norm[len("PySide6/") :] if norm.startswith("PySide6/") else None


def keep_qt_file(dest: str) -> bool:
    """Whether a collected file (its destination path in the bundle) stays."""
    rel = _qt_rel(dest)
    if rel is None:
        return True
    name = rel.rsplit("/", 1)[-1]
    if rel.startswith("plugins/"):
        return rel[len("plugins/") :] in QT_PLUGINS
    if rel.startswith("translations/") or rel.startswith("qml/"):
        return False
    if name.lower() == "opengl32sw.dll" or name.lower().endswith(".exe"):
        return False
    if name.startswith("Qt6") and name.endswith(".dll"):
        return name in QT_DLLS
    if name.startswith("Qt") and name.endswith(".pyd"):  # PySide6 binding modules
        return name.split(".", 1)[0] in QT_MODULES
    return True


def trim_qt(toc: list[tuple[str, str, str]]) -> list[tuple[str, str, str]]:
    return [entry for entry in toc if keep_qt_file(entry[0])]


def version_info(description: str, internal_name: str, filename: str) -> Any:
    """The Windows version resource (``VSVersionInfo``) of one exe."""
    from PyInstaller.utils.win32.versioninfo import (
        FixedFileInfo,
        StringFileInfo,
        StringStruct,
        StringTable,
        VarFileInfo,
        VarStruct,
        VSVersionInfo,
    )

    return VSVersionInfo(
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
                            StringStruct("FileDescription", description),
                            StringStruct("FileVersion", VERSION),
                            StringStruct("InternalName", internal_name),
                            StringStruct(
                                "LegalCopyright", "Copyright (c) 2026 ggreing. MIT License."
                            ),
                            StringStruct("OriginalFilename", filename),
                            StringStruct("ProductName", "WhereIsMyGB"),
                            StringStruct("ProductVersion", VERSION),
                        ],
                    )
                ]
            ),
            VarFileInfo([VarStruct("Translation", [0x0409, 1200])]),
        ],
    )


def console_datas() -> list[tuple[str, str]]:
    """Rule catalog, the AI price table + licence texts of the console exe (same as
    whereismygb.spec)."""
    from PyInstaller.utils.hooks import collect_data_files, copy_metadata

    datas = collect_data_files("whereismygb", includes=["rules/catalog/*.yaml", "llm/data/*.json"])
    for dist in RUNTIME_DISTS:
        datas += copy_metadata(dist)
    datas += collect_data_files("typer", includes=["_click/LICENSE.txt"])
    python_license = Path(sys.base_prefix) / "LICENSE.txt"
    if python_license.is_file():
        datas.append((str(python_license), "python"))
    datas.append((str(ROOT / "packaging" / "licenses" / "cpython-3.13-license.rst"), "python"))
    return datas


def gui_datas() -> list[tuple[str, str]]:
    """Console datas + Qt/PySide6 and Claude SDK metadata, the window icon and the documents
    the About page opens (``whereismygb.gui.backend.DOCUMENTS``): ``LICENSE`` and
    ``THIRD_PARTY_NOTICES.md`` at the top of ``_internal``, ``licenses/LGPL-3.0.txt`` and
    ``licenses/GPL-3.0.txt`` (LGPL-3.0 section 4 needs both texts)."""
    from PyInstaller.utils.hooks import copy_metadata

    datas = console_datas()
    for dist in (*GUI_DISTS, *CLOUD_DISTS):
        datas += copy_metadata(dist)
    datas.append((str(ICON), "whereismygb/gui"))
    datas.append((str(ROOT / "LICENSE"), "."))
    datas.append((str(ROOT / "THIRD_PARTY_NOTICES.md"), "."))
    for name in ("LGPL-3.0.txt", "GPL-3.0.txt"):
        datas.append((str(ROOT / "packaging" / "licenses" / name), "licenses"))
    return datas


def console_hiddenimports() -> list[str]:
    from PyInstaller.utils.hooks import collect_submodules

    mods = collect_submodules("whereismygb")
    return [m for m in mods if not m.startswith("whereismygb.gui")] + PYWIN32_HIDDEN


def gui_hiddenimports() -> list[str]:
    """Every whereismygb module except the Typer commands (the window does not need
    them; what it does import is still found by the analysis)."""
    from PyInstaller.utils.hooks import collect_submodules

    mods = collect_submodules("whereismygb")
    return [m for m in mods if not m.startswith("whereismygb.cli")] + PYWIN32_HIDDEN
