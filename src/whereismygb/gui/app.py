"""Entry point of the desktop GUI (``whereismygb-gui``; DESIGN §10.5, ADR-0010).

:func:`main` is the function the installer's windowed exe and the ``gui-scripts`` entry
point call. PySide6 is imported only inside the functions here, so this module can be
imported (by ``whereismygb gui``) without the ``gui`` extra; :func:`main` then explains how to
install it instead of failing with a traceback.

The application uses the Fusion style with the style sheet and palette of
``gui.theme`` (light or dark, following the Windows setting live, see
``MainWindow.apply_theme``) and the font stack "Segoe UI Variable Text", "Segoe UI",
"Malgun Gothic". High-DPI scaling is Qt 6's default (no rounding of fractional factors).
The window icon is ``whereismygb.ico`` next to this module (drawn by
``packaging/make_icon.py``; the same file is the exe and installer icon).

While items are being moved, :func:`session_end_filter` (a native event filter on the
application) consumes ``WM_QUERYENDSESSION`` (sign-out, shutdown, the installer's Restart
Manager) and answers FALSE before Qt sees it; Qt's ``commitDataRequest`` path is not used
(see ``gui.shutdown``). If the event loop returns anyway while a task thread still runs,
:func:`main` waits for it (``MainWindow.finish_tasks``) so a running ``QThread`` is never
destroyed.

``--smoke [--smoke-out FILE]`` builds the main window offscreen over
:class:`~whereismygb.gui.backend.SmokeBackend` (no folder suggestions, no scan
database, AI settings in memory: nothing is listed, scanned or written), prints one JSON
line (versions, frozen, Qt platform, icon sizes, bundled licence files, the Claude SDK
version after building a client offline, whether the local AI engine is found) to
``FILE`` or stdout and exits 0. The
release build runs it on the frozen ``WhereIsMyGB-App.exe`` (``packaging/smoke_gui_exe.py``).
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from whereismygb import __version__
from whereismygb.locales import detect_lang, tr

if TYPE_CHECKING:
    from PySide6.QtCore import QAbstractNativeEventFilter
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication

    from whereismygb.gui.backend import Backend
    from whereismygb.gui.window import MainWindow

__all__ = [
    "APP_ID",
    "ICON_FILE",
    "app_icon",
    "build_window",
    "create_app",
    "main",
    "native_filter",
    "session_end_filter",
    "smoke",
    "smoke_info",
    "unavailable_text",
]

APP_ID = "ggreing.WhereIsMyGB"
ICON_FILE = Path(__file__).with_name("whereismygb.ico")
"""The app icon (package data; PyInstaller puts it at the same place under ``_internal``)."""


def unavailable_text(lang: str, *, frozen: bool | None = None) -> str:
    """Why there is no window: PySide6 missing (pip: install the ``gui`` extra) or, in a
    frozen console exe that does not bundle Qt, "use the WhereIsMyGB app"."""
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

        ctypes.windll.user32.MessageBoxW(None, text, "WhereIsMyGB", 0x10)


def _set_app_id() -> None:
    """Group the taskbar button under our own id (process-wide call, no registry write)."""
    if sys.platform == "win32":
        import ctypes

        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
        except (AttributeError, OSError):  # pragma: no cover - very old shells
            return


def app_icon(path: Path | None = None) -> QIcon:
    """The app icon from ``whereismygb.ico``, or a drawn stand-in when that file is
    missing or cannot be read (e.g. no ``qico`` image plugin)."""
    from PySide6.QtGui import QIcon

    path = ICON_FILE if path is None else path
    if path.is_file():
        icon = QIcon(str(path))
        if not icon.isNull() and icon.availableSizes():
            return icon
    return _drawn_icon()


def _drawn_icon() -> QIcon:
    """A drawn fallback icon (no binary asset): the same mark as the ``.ico``
    (``gui.mark``), painted at run time."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QIcon, QPainter, QPixmap

    from whereismygb.gui.mark import paint_mark

    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        pix = QPixmap(size, size)
        pix.fill(Qt.GlobalColor.transparent)
        p = QPainter(pix)
        paint_mark(p, 0, 0, size)
        p.end()
        icon.addPixmap(pix)
    return icon


def create_app(argv: Sequence[str] | None = None) -> QApplication:
    """The ``QApplication`` (created once) with style, font, name and icon set."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QFont, QGuiApplication
    from PySide6.QtWidgets import QApplication

    from whereismygb.gui.theme import FONT_FAMILIES, points

    existing = QApplication.instance()
    if isinstance(existing, QApplication):
        app = existing
    else:
        QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
        )
        app = QApplication([sys.argv[0] if sys.argv else "whereismygb-gui", *(argv or [])])
    app.setApplicationName("WhereIsMyGB")
    app.setApplicationDisplayName("WhereIsMyGB")
    app.setApplicationVersion(__version__)
    app.setStyle("Fusion")
    font = QFont()
    font.setFamilies(list(FONT_FAMILIES))
    font.setPointSizeF(points(14))
    app.setFont(font)
    app.setWindowIcon(app_icon())
    return app


def build_window(lang: str, backend: Backend | None = None) -> MainWindow:
    """The main window over ``backend`` (default: the real system backend)."""
    from whereismygb.gui.backend import SystemBackend
    from whereismygb.gui.window import MainWindow

    return MainWindow(backend if backend is not None else SystemBackend(lang))


def _as_bytes(value: Any) -> bytes:
    """``nativeEventFilter``'s event type (a ``QByteArray`` in PySide6) as bytes."""
    data = getattr(value, "data", None)
    return bytes(data()) if callable(data) else bytes(value)


def native_filter(consume: Callable[[bytes, int], bool]) -> QAbstractNativeEventFilter:
    """A ``QAbstractNativeEventFilter`` that consumes a native message (answering 0) when
    ``consume(event_type, message pointer)`` is true and lets Qt handle every other one.
    An exception in ``consume`` never consumes a message."""
    from PySide6.QtCore import QAbstractNativeEventFilter

    class _Filter(QAbstractNativeEventFilter):
        def nativeEventFilter(self, eventType: Any, message: Any) -> object:  # noqa: N802, N803
            try:
                if consume(_as_bytes(eventType), int(message)):
                    return True, 0
            except Exception:  # never break Qt's message handling
                return False, 0
            return False, 0

    return _Filter()


def session_end_filter(window: MainWindow) -> QAbstractNativeEventFilter:
    """The application's native event filter for the end of the session: while
    ``window.blocks_session_end`` (a move runs) it consumes ``WM_QUERYENDSESSION`` so
    Windows gets FALSE (do not end the session) and Qt never enters its session-manager
    state; at any other time it changes nothing."""
    from whereismygb.gui.shutdown import blocks_query_end_session

    return native_filter(
        lambda event_type, message: blocks_query_end_session(
            event_type, message, moving=window.blocks_session_end
        )
    )


def smoke_info(window: MainWindow) -> dict[str, Any]:
    """What ``--smoke`` reports about a constructed window (all read-only)."""
    import PySide6
    from PySide6 import QtCore
    from PySide6.QtGui import QGuiApplication

    from whereismygb.gui.backend import DOCUMENTS, document_location
    from whereismygb.llm.engine import locate_engine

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
        "cloud_sdk": _cloud_sdk(),
        "engine": locate_engine() is not None,
    }


def _cloud_sdk() -> str | None:
    """The bundled Claude SDK's version after building a client offline (no request is
    made), or None when it is missing or broken."""
    try:
        import anthropic

        anthropic.Anthropic(api_key="smoke-test", max_retries=0).close()
        return str(anthropic.__version__)
    except Exception:
        return None


def smoke(lang: str, out: str | None = None) -> int:
    """``--smoke``: build the window offscreen, report :func:`smoke_info`, exit 0.

    Uses :class:`~whereismygb.gui.backend.SmokeBackend`, so nothing on disk is listed,
    scanned or written (except ``out``). The JSON line goes to the file ``out`` or to
    stdout; a windowed exe has no stdout unless its parent passes one, hence ``--smoke-out``.
    """
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from whereismygb.gui.backend import SmokeBackend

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
    ``WHEREISMYGB_GUI_SMOKE=1``."""
    enabled = "--smoke" in args or os.environ.get("WHEREISMYGB_GUI_SMOKE") == "1"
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
    session_filter = session_end_filter(window)
    app.installNativeEventFilter(session_filter)
    window.show()
    code = int(app.exec())
    window.finish_tasks(app.processEvents)  # the filter stays installed meanwhile
    app.removeNativeEventFilter(session_filter)
    return code


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
