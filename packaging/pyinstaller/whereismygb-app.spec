# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for the Windows installer bundle (ADR-0010, DESIGN §10.5, §12).
#
#   uv sync --locked --no-dev --group build --extra gui --extra cloud
#   uv run --no-sync pyinstaller packaging/pyinstaller/whereismygb-app.spec ^
#       --noconfirm --clean --distpath dist/pyinstaller --workpath build/pyinstaller-gui
#   uv run --no-sync python packaging/check_gui_bundle.py dist/pyinstaller/WhereIsMyGB
#   (or all of it, plus the installer: python packaging/build_installer.py)
#
# One onedir folder, dist/pyinstaller/WhereIsMyGB/, with two programs that share
# _internal/:
#   * WhereIsMyGB-App.exe - the window (console=False, app icon, version resource);
#   * whereismygb.exe          - the command-line tool, so installer users have `whereismygb` too.
# Each exe has its own PYZ archive. whereismygb.exe's analysis is the one of whereismygb.spec
# (GUI_EXCLUDES: no whereismygb.gui, PySide6 or shiboken6 in its archive), so the
# console program never imports Qt even though the Qt DLLs sit next to it; check_gui_bundle
# verifies that on the built exe. The standalone console zip is still built from whereismygb.spec
# and does not contain Qt at all.
#
# Decisions:
# * onedir only: the Qt DLLs and the PySide6/shiboken6 modules stay separate, replaceable
#   files (LGPL-3.0, ADR-0010). Never onefile, no UPX.
# * Qt is trimmed to QtCore/QtGui/QtWidgets and three plugins (spec_common.trim_qt).
# * The window carries the cloud extra (the Claude SDK, spec_common.CLOUD_DISTS licences);
#   whereismygb.exe excludes it (CLOUD_EXCLUDES). The local AI engine (engine\) is not
#   built here: build_installer.py adds the pinned upstream llama-server after this spec.
# * PyInstaller's default manifest (longPathAware, asInvoker) for both exes.
# * Licence texts where the About page looks for them (gui.backend.DOCUMENTS):
#   _internal/LICENSE, _internal/THIRD_PARTY_NOTICES.md, _internal/licenses/*.txt.
import sys

sys.path.insert(0, SPECPATH)  # noqa: F821 (SPECPATH is set by PyInstaller)

import spec_common as c  # noqa: E402

PYINSTALLER_DIR = c.ROOT / "packaging" / "pyinstaller"

# --- the window -------------------------------------------------------------------------------
gui = Analysis(  # noqa: F821
    [str(PYINSTALLER_DIR / "gui_entry.py")],
    pathex=[str(c.ROOT / "src")],
    binaries=[],
    datas=c.gui_datas(),
    hiddenimports=c.gui_hiddenimports(),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "_tkinter", *c.QT_EXCLUDES],
    noarchive=False,
    optimize=0,
)
gui.binaries = c.trim_qt(gui.binaries)
gui.datas = c.trim_qt(gui.datas)
gui_pyz = PYZ(gui.pure)  # noqa: F821

gui_exe = EXE(  # noqa: F821
    gui_pyz,
    gui.scripts,
    [],
    exclude_binaries=True,
    # Not "WhereIsMyGB": Windows file names ignore case, so that would be the same file as
    # the console exe whereismygb.exe in this folder (ADR-0013).
    name="WhereIsMyGB-App",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(c.ICON),
    version=c.version_info("WhereIsMyGB", "WhereIsMyGB", "WhereIsMyGB-App.exe"),
    uac_admin=False,
    uac_uiaccess=False,
    embed_manifest=True,
)

# --- the command-line tool (same analysis as whereismygb.spec) -------------------------------------
cli = Analysis(  # noqa: F821
    [str(PYINSTALLER_DIR / "whereismygb_entry.py")],
    pathex=[str(c.ROOT / "src")],
    binaries=[],
    datas=c.console_datas(),
    hiddenimports=c.console_hiddenimports(),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "_tkinter", *c.GUI_EXCLUDES, *c.CLOUD_EXCLUDES],
    noarchive=False,
    optimize=0,
)
cli_pyz = PYZ(cli.pure)  # noqa: F821

cli_exe = EXE(  # noqa: F821
    cli_pyz,
    cli.scripts,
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
    version=c.version_info("WhereIsMyGB (whereismygb)", "whereismygb", "whereismygb.exe"),
    uac_admin=False,
    uac_uiaccess=False,
    embed_manifest=True,
)

coll = COLLECT(  # noqa: F821
    gui_exe,
    gui.binaries,
    gui.datas,
    cli_exe,
    cli.binaries,
    cli.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="WhereIsMyGB",
)
