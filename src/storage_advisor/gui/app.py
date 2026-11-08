"""Entry point of the desktop GUI (``stadv-gui``; DESIGN §10.5, ADR-0010).

:func:`main` is the function the installer's windowed exe and the ``gui-scripts`` entry
point call. PySide6 is imported only inside the functions here, so this module can be
imported (by ``stadv gui``) without the ``gui`` extra; :func:`main` then explains how to
install it instead of failing with a traceback.

The application uses the Fusion style, which follows the Windows light/dark setting
(Qt 6.5+); high-DPI scaling is Qt 6's default (no rounding of fractional factors). The
window icon is ``storage-advisor.ico`` next to this module (drawn by
``packaging/icon/make_icon.py``; the same file is the exe and installer icon).

``--smoke [--smoke-out FILE]`` builds the main window offscreen over
:class:`~storage_advisor.gui.backend.SmokeBackend` (no folder suggestions, no scan
database: nothing is listed, scanned or written), prints one JSON line (versions, frozen,
Qt platform, icon sizes, bundled licence files) to ``FILE`` or stdout and exits 0. The
release build runs it on the frozen ``StorageAdvisor.exe`` (``packaging/smoke_gui_exe.py``).
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from storage_advisor import __version__
from storage_advisor.locales import detect_lang, tr

if TYPE_CHECKING:
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication

    from storage_advisor.gui.backend import Backend
    from storage_advisor.gui.window import MainWindow

__all__ = [
    "APP_ID",
    "ICON_FILE",
    "app_icon",
    "build_window",
    "create_app",
    "main",
    "smoke",
    "smoke_info",
    "unavailable_text",
]

APP_ID = "ggreing.StorageAdvisor"
ICON_FILE = Path(__file__).with_name("storage-advisor.ico")
"""The app icon (package data; PyInstaller puts it at the same place under ``_internal``)."""


def unavailable_text(lang: str, *, frozen: bool | None = None) -> str:
    """Why there is no window: PySide6 missing (pip: install the ``gui`` extra) or, in a
    frozen console exe that does not bundle Qt, "use the Storage Advisor app"."""
    frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    return tr(lang, "gui_unavailable.frozen" if frozen else "gui_unavailable.install")


def _parse_lang(argv: Sequence[str]) -> str | None:
    args = list(argv)
    for i, a in enumerate(args):
        if a == "--lang" and i + 1 < len(args):
            return args[i + 1]
        if a.startswith("--lang="):
            return a.split("=", 1)[1]
    return None


def _without_lang(argv: Sequence[str]) -> list[str]:
    out: list[str] = []
    skip = False
    for a in argv:
        if skip:
            skip = False
        elif a == "--lang":
            skip = True
        elif not a.startswith("--lang="):
            out.append(a)
    return out


def _language(argv: Sequence[str]) -> str:
    try:
        return detect_lang(_parse_lang(argv))
    except ValueError:
        return detect_lang()


def _report(text: str) -> None:
    """Print to stderr, or show a message box when there is none (windowed exe)."""
    if sys.stderr is not None:
        print(text, file=sys.stderr)
        return
    if sys.platform == "win32":  # pragma: no cover - only without a console
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, text, "Storage Advisor", 0x10)


def _set_app_id() -> None:
    """Group the taskbar button under our own id (process-wide call, no registry write)."""
    if sys.platform == "win32":
        import ctypes

        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
        except (AttributeError, OSError):  # pragma: no cover - very old shells
            return


def app_icon(path: Path | None = None) -> QIcon:
    """The app icon from ``storage-advisor.ico``, or a drawn stand-in when that file is
    missing or cannot be read (e.g. no ``qico`` image plugin)."""
    from PySide6.QtGui import QIcon

    path = ICON_FILE if path is None else path
    if path.is_file():
        icon = QIcon(str(path))
        if not icon.isNull() and icon.availableSizes():
            return icon
    return _drawn_icon()


def _drawn_icon() -> QIcon:
    """A drawn fallback icon (no binary asset): a rounded tile with a gauge bar."""
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap

    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        pix = QPixmap(size, size)
        pix.fill(Qt.GlobalColor.transparent)
        p = QPainter(pix)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#1f6feb"))
        p.drawRoundedRect(QRectF(0, 0, size, size), size * 0.22, size * 0.22)
        p.setBrush(QColor("#ffffff"))
        bar_h = size * 0.16
        for i, width in enumerate((0.72, 0.52, 0.32)):
            y = size * (0.24 + i * 0.22)
            p.drawRoundedRect(QRectF(size * 0.14, y, size * width, bar_h), bar_h / 2, bar_h / 2)
        p.end()
        icon.addPixmap(pix)
    return icon


def create_app(argv: Sequence[str] | None = None) -> QApplication:
    """The ``QApplication`` (created once) with style, name and icon set."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtWidgets import QApplication

    existing = QApplication.instance()
    if isinstance(existing, QApplication):
        app = existing
    else:
        QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
        )
        app = QApplication([sys.argv[0] if sys.argv else "stadv-gui", *(argv or [])])
    app.setApplicationName("Storage Advisor")
    app.setApplicationDisplayName("Storage Advisor")
    app.setApplicationVersion(__version__)
    app.setStyle("Fusion")
    app.setWindowIcon(app_icon())
    return app


def build_window(lang: str, backend: Backend | None = None) -> MainWindow:
    """The main window over ``backend`` (default: the real system backend)."""
    from storage_advisor.gui.backend import SystemBackend
    from storage_advisor.gui.window import MainWindow

    return MainWindow(backend if backend is not None else SystemBackend(lang))


def smoke_info(window: MainWindow) -> dict[str, Any]:
    """What ``--smoke`` reports about a constructed window (all read-only)."""
    import PySide6
    from PySide6 import QtCore
    from PySide6.QtGui import QGuiApplication

    from storage_advisor.gui.backend import DOCUMENTS, document_location

    documents = {name: document_location(name) for name in sorted(DOCUMENTS)}
    return {
        "smoke": "ok",
        "version": __version__,
        "qt": QtCore.qVersion(),
        "pyside": PySide6.__version__,
        "frozen": bool(getattr(sys, "frozen", False)),
        "platform": QGuiApplication.platformName(),
        "window_title": window.windowTitle(),
        "icon_file": ICON_FILE.is_file(),
        "icon_sizes": sorted({s.width() for s in window.windowIcon().availableSizes()}),
        "documents": documents,
        "documents_found": sorted(n for n, where in documents.items() if Path(where).is_file()),
    }


def smoke(lang: str, out: str | None = None) -> int:
    """``--smoke``: build the window offscreen, report :func:`smoke_info`, exit 0.

    Uses :class:`~storage_advisor.gui.backend.SmokeBackend`, so nothing on disk is listed,
    scanned or written (except ``out``). The JSON line goes to the file ``out`` or to
    stdout; a windowed exe has no stdout unless its parent passes one, hence ``--smoke-out``.
    """
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from storage_advisor.gui.backend import SmokeBackend

    app = create_app([])
    window = build_window(lang, SmokeBackend(lang))
    window.show()
    app.processEvents()
    line = json.dumps(smoke_info(window), sort_keys=True, ensure_ascii=True)
    window.close()
    app.processEvents()
    if out is not None:
        Path(out).write_text(line + "\n", encoding="utf-8")
    elif sys.stdout is not None:
        print(line, flush=True)
    return 0


def _smoke_args(args: Sequence[str]) -> tuple[bool, str | None]:
    """``(smoke mode, output file)`` from ``--smoke``, ``--smoke-out FILE`` or
    ``STADV_GUI_SMOKE=1``."""
    enabled = "--smoke" in args or os.environ.get("STADV_GUI_SMOKE") == "1"
    out: str | None = None
    for i, a in enumerate(args):
        if a == "--smoke-out" and i + 1 < len(args):
            out = args[i + 1]
        elif a.startswith("--smoke-out="):
            out = a.split("=", 1)[1]
    return enabled or out is not None, out


def main(argv: Sequence[str] | None = None) -> int:
    """Run the GUI; returns the process exit status (``--lang en|ko`` is accepted;
    ``--smoke [--smoke-out FILE]`` is the build check described in the module docstring)."""
    args = list(sys.argv[1:] if argv is None else argv)
    lang = _language(args)
    try:
        import PySide6.QtWidgets  # noqa: F401
    except ImportError as exc:
        _report(f"{unavailable_text(lang)}\n({exc})")
        return 1
    enabled, out = _smoke_args(args)
    if enabled:
        return smoke(lang, out)
    _set_app_id()
    app = create_app(_without_lang(args))
    window = build_window(lang)
    window.show()
    return int(app.exec())


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
