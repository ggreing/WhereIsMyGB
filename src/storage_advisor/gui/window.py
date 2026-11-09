"""Qt widgets of the GUI (DESIGN §10.5): thin views over :mod:`.presenter`.

Pages (one ``QStackedWidget``): home (folder suggestions), scanning (progress, Cancel),
results (summary, grouped checklist, commands to copy), moving (live results), history
and diagnostics/about. Every decision about what may be checked is made by
:class:`~.presenter.ResultsModel`; the tree only mirrors it. All untrusted text is shown
as plain text (``Qt.TextFormat.PlainText``), never as rich text.

Tooltips and message boxes would auto-detect rich text, so tooltips are built with
:func:`tip` (escaped) and message boxes are created with ``Qt.TextFormat.PlainText``.

Long work runs through a :class:`~.tasks.TaskRunner` (``QThread`` s); the window only
reacts to results on the GUI thread. Only one task runs at a time (``MainWindow.busy``):
history and diagnostics wait as well, because the doctor's lock probe could otherwise make
a scan or a move fail. Closing the window never destroys a running ``QThread``: the window
cancels the scan, waits briefly and, if the task is still running (judging, for example),
hides itself and closes for real when the task has finished. While items are moving
(:attr:`MainWindow.blocks_session_end`), the app's native event filter refuses
``WM_QUERYENDSESSION`` (sign-out, shutdown, Restart Manager; ``gui.app``), the window
registers a ``ShutdownBlockReasonCreate`` reason and holds the installer's mutex
(:mod:`.shutdown`); :meth:`MainWindow.finish_tasks` waits for any task still running
after the event loop has returned. Message boxes go through
:meth:`MainWindow.notify` and the move confirmation through :meth:`MainWindow.ask_confirm`,
so tests can drive the window without modal dialogs.
"""

from __future__ import annotations

import dataclasses
import html
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QSize, Qt, QUrl
from PySide6.QtGui import QAction, QCloseEvent, QColor, QDesktopServices, QFont, QGuiApplication
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from storage_advisor import __version__
from storage_advisor.core import appdirs
from storage_advisor.core.errors import ExitCode, StadvError
from storage_advisor.core.models import ScanProgress
from storage_advisor.core.sizes import format_size
from storage_advisor.core.text import clean
from storage_advisor.locales import tr
from storage_advisor.scan.service import ScanOutcome
from storage_advisor.session.scan import exit_code_for
from storage_advisor.trash.model import Item, ItemResult

from .backend import Backend, ExecutionReport, ResultsData, document_location
from .presenter import (
    Banner,
    ConfirmContent,
    ExecutionView,
    OutcomeRow,
    ResultRow,
    ResultsModel,
    diagnostics_rows,
    diagnostics_summary,
    history_rows,
    progress_lines,
    storage_sense_line,
    suggestion_label,
    warning_text,
)
from .shutdown import MoveMutex, ShutdownBlock
from .tasks import Progress, TaskRunner, ThreadRunner

__all__ = [
    "ConfirmDialog",
    "MainWindow",
    "ShellSelect",
    "error_text",
    "open_in_file_manager",
    "select_in_explorer",
    "tip",
]
_ROLE = Qt.ItemDataRole.UserRole
_RISK_COLORS = {
    "safe": "#2e9e5b",
    "likely_safe": "#1f8fa3",
    "review": "#c47f00",
    "never": "#8a8a8a",
}
_BANNER_STYLE = {
    "error": "rgba(220, 53, 69, 0.14)",
    "warning": "rgba(255, 170, 0, 0.16)",
    "info": "rgba(13, 110, 253, 0.12)",
}
#: ``StadvError.code`` values with a GUI message of their own (``gui.err.<code>``).
_ERROR_CODES = (
    "lock_busy",
    "remote",
    "sync_root",
    "not_found",
    "not_a_directory",
    "device_path",
    "elevated",
    "not_windows",
    "scan_too_old",
    "scan_not_current",
    "no_scan",
    "executor_unavailable",
    "scan_not_found",
    "not_one_scan",
    "unreadable",
    "bad_name",
    "unc",
    "disk_full",
    "writer_failed",
    "not_owned",
    "protected_folder",
    "drive_root",
    "reparse",
    "root_is_reparse",
    "unresolvable",
    "not_absolute",
)


def error_text(exc: BaseException, lang: str) -> str:
    """A user-facing message for ``exc`` (localized for the known ``StadvError`` codes)."""
    if isinstance(exc, StadvError):
        if exc.code in _ERROR_CODES:
            return tr(lang, f"gui.err.{exc.code}")
        return clean(exc.message)
    detail = getattr(exc, "strerror", None) or str(exc) or type(exc).__name__
    return clean(str(detail))


def tip(text: str) -> str:
    """A tooltip that shows ``text`` literally (Qt would render ``<b>`` in a file name as
    rich text otherwise): escaped and wrapped in ``<qt>`` so the escapes are decoded."""
    if not text:
        return ""
    return "<qt>" + html.escape(text).replace("\n", "<br>") + "</qt>"


class ShellSelect:
    """``SHOpenFolderAndSelectItems`` for one path: opens its folder in Explorer with the
    item selected. No command line is built, so commas or spaces in names cannot change
    what is opened (``explorer /select,`` splits on commas)."""

    def __init__(
        self,
        il_create: Callable[[str], int | None],
        open_select: Callable[[int, int, None, int], int],
        il_free: Callable[[int], None],
        co_init: Callable[[None, int], int],
        co_uninit: Callable[[], None],
    ) -> None:
        self.il_create = il_create
        self.open_select = open_select
        self.il_free = il_free
        self.co_init = co_init
        self.co_uninit = co_uninit

    @classmethod
    def load(cls) -> ShellSelect:
        """The real shell32/ole32 functions (Windows only).

        Raises:
            OSError: not Windows, or the functions cannot be loaded.
        """
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes

            shell32 = ctypes.WinDLL("shell32", use_last_error=True)
            ole32 = ctypes.WinDLL("ole32", use_last_error=True)
            il_create = shell32.ILCreateFromPathW
            il_create.argtypes = [wintypes.LPCWSTR]
            il_create.restype = ctypes.c_void_p
            open_select = shell32.SHOpenFolderAndSelectItems
            open_select.argtypes = [ctypes.c_void_p, wintypes.UINT, ctypes.c_void_p, wintypes.DWORD]
            open_select.restype = ctypes.c_long
            il_free = shell32.ILFree
            il_free.argtypes = [ctypes.c_void_p]
            il_free.restype = None
            co_init = ole32.CoInitializeEx
            co_init.argtypes = [ctypes.c_void_p, wintypes.DWORD]
            co_init.restype = ctypes.c_long
            co_uninit = ole32.CoUninitialize
            co_uninit.argtypes = []
            co_uninit.restype = None
            return cls(il_create, open_select, il_free, co_init, co_uninit)
        raise OSError("the Windows shell is not available on this platform")

    def __call__(self, path: str) -> None:
        """Raises: OSError when the path cannot be resolved or the shell call fails."""
        hr = self.co_init(None, 0x2)  # COINIT_APARTMENTTHREADED; S_FALSE if already done
        initialized = hr in (0, 1)
        try:
            pidl = self.il_create(path)
            if not pidl:
                raise OSError("ILCreateFromPathW failed")
            try:
                hr = self.open_select(pidl, 0, None, 0)
            finally:
                self.il_free(pidl)
            if hr < 0:
                raise OSError(f"SHOpenFolderAndSelectItems failed: 0x{hr & 0xFFFFFFFF:08x}")
        finally:
            if initialized:
                self.co_uninit()


def select_in_explorer(
    path: str,
    *,
    shell: Callable[[str], None] | None = None,
    launch: Callable[[str], object] | None = None,
) -> None:
    """Show ``path`` selected in Explorer: :class:`ShellSelect` first; if that fails, the
    raw command line ``"<explorer.exe>" /select,"<path>"`` (quoted as a whole, so commas
    stay part of the name; NTFS names cannot contain ``"``). Read-only."""
    if '"' in path or "\0" in path:
        raise OSError(f"refusing to pass an unusual path to Explorer: {path!r}")
    try:
        (shell if shell is not None else ShellSelect.load())(path)
        return
    except OSError:
        pass
    explorer = os.path.join(os.environ.get("SYSTEMROOT", r"C:\Windows"), "explorer.exe")  # noqa: PTH118
    command = f'"{explorer}" /select,"{path}"'
    if launch is None:
        subprocess.Popen(command)  # noqa: S603 - fixed program, quoted path, no shell
    else:
        launch(command)


def open_in_file_manager(path: str) -> None:
    """Show ``path`` in Explorer (:func:`select_in_explorer`) or the platform file manager."""
    if sys.platform == "win32":
        select_in_explorer(os.path.normpath(path))
    else:
        QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(path) or path))  # noqa: PTH120


def _plain(text: str = "", *, wrap: bool = True, point: float | None = None) -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(wrap)
    if point is not None:
        font = label.font()
        font.setPointSizeF(point)
        font.setBold(point >= 14)
        label.setFont(font)
    return label


def _banner(b: Banner) -> QFrame:
    frame = QFrame()
    frame.setObjectName("banner")
    frame.setProperty("level", b.level)
    frame.setStyleSheet(
        f"QFrame#banner {{ background: {_BANNER_STYLE.get(b.level, _BANNER_STYLE['info'])};"
        " border-radius: 6px; }"
    )
    layout = QHBoxLayout(frame)
    layout.setContentsMargins(12, 8, 12, 8)
    layout.addWidget(_plain(b.text))
    return frame


def _clear(layout: QVBoxLayout | QHBoxLayout) -> None:
    while layout.count():
        child = layout.takeAt(0)
        widget = child.widget() if child is not None else None
        if widget is not None:
            widget.deleteLater()


def _page(margins: int = 24) -> tuple[QWidget, QVBoxLayout]:
    page = QWidget()
    layout = QVBoxLayout(page)
    layout.setContentsMargins(margins, margins, margins, margins)
    layout.setSpacing(12)
    return page, layout


class ConfirmDialog(QDialog):
    """The explicit confirmation before anything moves. Cancel is the default button."""

    def __init__(self, content: ConfirmContent, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.content = content
        self.setWindowTitle(content.title)
        self.setModal(True)
        self.setMinimumWidth(560)
        layout = QVBoxLayout(self)
        layout.addWidget(_plain(content.headline, point=13))
        self.size_labels = [_plain(text) for text in content.sizes]
        for label in self.size_labels:
            layout.addWidget(label)
        lines = QLabel("\n".join(content.lines))
        lines.setTextFormat(Qt.TextFormat.PlainText)
        lines.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        scroll = QScrollArea()
        scroll.setWidget(lines)
        scroll.setWidgetResizable(True)
        scroll.setMaximumHeight(160)
        layout.addWidget(scroll)
        for v in content.volumes:
            layout.addWidget(_plain(v))
        self.note_labels = [_plain(n) for n in content.notes]
        for label in self.note_labels:
            layout.addWidget(label)
        self.acknowledge: QCheckBox | None = None
        buttons = QDialogButtonBox()
        self.move_button = buttons.addButton(
            content.confirm_label, QDialogButtonBox.ButtonRole.AcceptRole
        )
        self.cancel_button = buttons.addButton(
            content.cancel_label, QDialogButtonBox.ButtonRole.RejectRole
        )
        self.move_button.setAutoDefault(False)
        self.move_button.setDefault(False)
        self.cancel_button.setAutoDefault(True)
        self.cancel_button.setDefault(True)
        if content.big_batch:
            self.acknowledge = QCheckBox(content.acknowledge)
            self.acknowledge.toggled.connect(self.move_button.setEnabled)
            self.move_button.setEnabled(False)
            layout.addWidget(self.acknowledge)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.cancel_button.setFocus()


class _HomePage(QWidget):
    def __init__(self, win: MainWindow) -> None:
        super().__init__()
        self.win = win
        lang = win.lang
        outer = QVBoxLayout(self)
        outer.setContentsMargins(32, 28, 32, 28)
        outer.setSpacing(14)
        outer.addWidget(_plain(tr(lang, "gui.home.title"), point=18))
        outer.addWidget(_plain(tr(lang, "gui.home.subtitle")))
        self.banners = QVBoxLayout()
        outer.addLayout(self.banners)
        outer.addWidget(_plain(tr(lang, "gui.home.pick_title"), point=12))
        self.suggestions = QVBoxLayout()
        self.suggestions.setSpacing(6)
        outer.addLayout(self.suggestions)
        self.browse = QPushButton(tr(lang, "gui.home.browse"))
        self.browse.clicked.connect(win.browse_folder)
        outer.addWidget(self.browse, alignment=Qt.AlignmentFlag.AlignLeft)
        self.last = QPushButton()
        self.last.clicked.connect(lambda: win.open_results(None))
        self.last.hide()
        outer.addWidget(self.last, alignment=Qt.AlignmentFlag.AlignLeft)
        outer.addStretch(1)
        links = QHBoxLayout()
        self.history_button = QPushButton(tr(lang, "gui.home.history"))
        self.history_button.clicked.connect(win.show_history)
        self.about_button = QPushButton(tr(lang, "gui.home.about"))
        self.about_button.clicked.connect(win.show_about)
        links.addWidget(self.history_button)
        links.addWidget(self.about_button)
        links.addStretch(1)
        outer.addLayout(links)
        self.suggestion_buttons: list[QPushButton] = []

    def refresh(self) -> None:
        win, lang = self.win, self.win.lang
        _clear(self.banners)
        status = win.status
        if not status.platform_ok:
            self.banners.addWidget(_banner(Banner("error", tr(lang, "gui.banner.platform"))))
        elif status.elevated:
            self.banners.addWidget(_banner(Banner("error", tr(lang, "gui.banner.elevated"))))
        _clear(self.suggestions)
        self.suggestion_buttons = []
        found = win.backend.suggestions()
        for s in found:
            button = QPushButton(f"{suggestion_label(s, lang)}\n{clean(s.path)}")
            button.setMinimumHeight(48)
            button.setStyleSheet("text-align: left; padding: 6px 12px;")
            button.clicked.connect(lambda _=False, p=s.path: win.start_scan(p))
            self.suggestions.addWidget(button)
            self.suggestion_buttons.append(button)
        if not found:
            self.suggestions.addWidget(_plain(tr(lang, "gui.home.no_suggestions")))
        last = win.backend.latest_scan()
        if last is not None and last.finished_at is not None:
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(last.finished_at))
            self.last.setText(tr(lang, "gui.home.last", root=clean(last.root), when=when))
            self.last.show()
        else:
            self.last.hide()


class _ScanPage(QWidget):
    def __init__(self, win: MainWindow) -> None:
        super().__init__()
        self.win = win
        lang = win.lang
        layout = QVBoxLayout(self)
        layout.setContentsMargins(32, 28, 32, 28)
        layout.setSpacing(12)
        self.title = _plain("", point=16)
        layout.addWidget(self.title)
        layout.addWidget(_plain(tr(lang, "gui.scan.only_names")))
        self.bar = QProgressBar()
        self.bar.setRange(0, 0)
        self.bar.setTextVisible(False)
        layout.addWidget(self.bar)
        self.counts = _plain(tr(lang, "gui.scan.starting"), point=12)
        self.speed = _plain("")
        self.current = _plain("", wrap=False)
        self.current.setStyleSheet("color: palette(mid);")
        for w in (self.counts, self.speed, self.current):
            layout.addWidget(w)
        layout.addStretch(1)
        self.cancel = QPushButton(tr(lang, "gui.scan.cancel"))
        self.cancel.clicked.connect(win.cancel_scan)
        layout.addWidget(self.cancel, alignment=Qt.AlignmentFlag.AlignRight)

    def start(self, root: str) -> None:
        self.title.setText(tr(self.win.lang, "gui.scan.title", root=clean(root)))
        self.counts.setText(tr(self.win.lang, "gui.scan.starting"))
        self.speed.setText("")
        self.current.setText("")
        self.cancel.setEnabled(True)
        self.cancel.setText(tr(self.win.lang, "gui.scan.cancel"))

    def progress(self, p: ScanProgress) -> None:
        counts, speed, current = progress_lines(p, self.win.lang)
        self.counts.setText(counts)
        self.speed.setText(speed)
        self.current.setText(current)

    def phase(self, phase: str) -> None:
        key = "gui.scan.judging" if phase == "judging" else "gui.scan.loading"
        self.speed.setText(tr(self.win.lang, key))
        self.current.setText("")


class _ResultsPage(QWidget):
    COLUMNS = ("gui.col.item", "gui.col.path", "gui.col.size", "gui.col.verdict", "gui.col.reason")

    def __init__(self, win: MainWindow) -> None:
        super().__init__()
        self.win = win
        lang = win.lang
        self.model: ResultsModel | None = None
        self._updating = False
        self._items: dict[int, QTreeWidgetItem] = {}
        self._groups: dict[str, QTreeWidgetItem] = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(10)
        self.summary = _plain("", point=17)
        self.scan_line = _plain("")
        layout.addWidget(self.summary)
        layout.addWidget(self.scan_line)
        self.banners = QVBoxLayout()
        layout.addLayout(self.banners)
        layout.addWidget(_plain(tr(lang, "gui.results.hint")))
        tools = QHBoxLayout()
        self.defaults = QPushButton(tr(lang, "gui.results.defaults"))
        self.defaults.clicked.connect(self._reset)
        self.clear_button = QPushButton(tr(lang, "gui.results.clear"))
        self.clear_button.clicked.connect(self._clear_selection)
        self.open_button = QPushButton(tr(lang, "gui.results.open"))
        self.open_button.clicked.connect(self._open_current)
        self.open_button.setEnabled(False)
        tools.addWidget(self.defaults)
        tools.addWidget(self.clear_button)
        tools.addWidget(self.open_button)
        tools.addStretch(1)
        layout.addLayout(tools)
        self.tree = QTreeWidget()
        self.tree.setColumnCount(len(self.COLUMNS))
        self.tree.setHeaderLabels([tr(lang, c) for c in self.COLUMNS])
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header = self.tree.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        self.tree.setColumnWidth(0, 300)
        self.tree.setColumnWidth(4, 260)
        self.tree.itemChanged.connect(self._on_changed)
        self.tree.currentItemChanged.connect(self._on_current)
        self.tree.customContextMenuRequested.connect(self._menu)
        layout.addWidget(self.tree, 3)
        self.commands_title = _plain(tr(lang, "gui.results.commands"), point=11)
        layout.addWidget(self.commands_title)
        self.commands = QTableWidget(0, 4)
        self.commands.setHorizontalHeaderLabels(
            [tr(lang, "gui.col.command"), tr(lang, "gui.col.for"), tr(lang, "gui.col.size"), ""]
        )
        self.commands.verticalHeader().hide()
        self.commands.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        ch = self.commands.horizontalHeader()
        ch.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        ch.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        ch.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        ch.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.commands.setMaximumHeight(150)
        layout.addWidget(self.commands, 1)
        self.copied = _plain("")
        layout.addWidget(self.copied)
        bottom = QHBoxLayout()
        self.rescan = QPushButton(tr(lang, "gui.results.rescan"))
        self.rescan.clicked.connect(win.show_home)
        self.selection = _plain("", wrap=False, point=11)
        self.move_button = QPushButton(tr(lang, "gui.results.move"))
        self.move_button.setMinimumHeight(36)
        self.move_button.clicked.connect(win.request_move)
        bottom.addWidget(self.rescan)
        bottom.addStretch(1)
        bottom.addWidget(self.selection)
        bottom.addWidget(self.move_button)
        layout.addLayout(bottom)

    # -- filling -------------------------------------------------------------------------

    def show_model(self, model: ResultsModel, recoverable_days: int | None) -> None:
        self.model = model
        self.summary.setText(model.summary_text())
        self.scan_line.setText(model.scan_text())
        _clear(self.banners)
        for b in model.banners(recoverable_days):
            self.banners.addWidget(_banner(b))
        self._fill_tree(model)
        self._fill_commands(model)
        self.copied.setText("")
        self._sync()

    def _row_item(self, parent: QTreeWidgetItem, row: ResultRow) -> QTreeWidgetItem:
        item = QTreeWidgetItem(parent)
        item.setText(0, row.title)
        item.setText(1, row.path)
        item.setToolTip(1, tip(row.full_path))
        item.setText(2, format_size(row.size))
        item.setTextAlignment(2, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        item.setText(3, row.badge)
        item.setText(4, row.reason)
        item.setToolTip(4, tip(row.reason))
        color = _RISK_COLORS.get(row.risk)
        if color is not None:
            item.setForeground(3, QColor(color))
            font = item.font(3)
            font.setBold(True)
            item.setFont(3, font)
        item.setData(0, _ROLE, ("row", row))
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if row.checkable and row.finding_id is not None:
            item.setFlags(flags | Qt.ItemFlag.ItemIsUserCheckable)
            self._items[row.finding_id] = item
        else:
            item.setFlags(flags)
            grey = self.palette().color(self.palette().ColorRole.PlaceholderText)
            for col in (0, 1, 2, 4):
                item.setForeground(col, grey)
        return item

    def _fill_tree(self, model: ResultsModel) -> None:
        self._updating = True
        try:
            self.tree.clear()
            self._items.clear()
            self._groups.clear()
            for g in model.groups:
                top = QTreeWidgetItem(self.tree)
                top.setText(0, f"{g.title}  —  {len(g.rows):,} · {format_size(g.size)}")
                top.setFirstColumnSpanned(True)
                font = top.font(0)
                font.setBold(True)
                top.setFont(0, font)
                top.setToolTip(0, tip(g.note))
                top.setData(0, _ROLE, ("group", g.key))
                flags = Qt.ItemFlag.ItemIsEnabled
                if g.checkable:
                    top.setFlags(flags | Qt.ItemFlag.ItemIsUserCheckable)
                    self._groups[g.key] = top
                else:
                    top.setFlags(flags)
                for row in g.rows:
                    self._row_item(top, row)
                if g.hidden:
                    more = QTreeWidgetItem(top)
                    more.setText(0, tr(model.lang, "gui.results.more_blocked", n=g.hidden))
                    more.setFlags(Qt.ItemFlag.ItemIsEnabled)
                top.setExpanded(g.key not in ("blocked",))
        finally:
            self._updating = False

    def _fill_commands(self, model: ResultsModel) -> None:
        self.commands.setRowCount(len(model.commands))
        for i, c in enumerate(model.commands):
            cell = QTableWidgetItem(c.command)
            cell.setFont(QFont("Consolas" if sys.platform == "win32" else "Monospace"))
            cell.setToolTip(tip(c.note))
            self.commands.setItem(i, 0, cell)
            self.commands.setItem(i, 1, QTableWidgetItem(c.title))
            self.commands.setItem(i, 2, QTableWidgetItem(format_size(c.size)))
            button = QPushButton(tr(model.lang, "gui.results.copy"))
            button.clicked.connect(lambda _=False, text=c.command: self.copy_command(text))
            self.commands.setCellWidget(i, 3, button)
        visible = bool(model.commands)
        self.commands.setVisible(visible)
        self.commands_title.setVisible(visible)

    # -- interaction ---------------------------------------------------------------------

    def copy_command(self, command: str) -> None:
        QGuiApplication.clipboard().setText(command)
        self.copied.setText(tr(self.win.lang, "gui.results.copied", command=command))

    def _on_changed(self, item: QTreeWidgetItem, column: int) -> None:
        if self._updating or column != 0 or self.model is None:
            return
        data = item.data(0, _ROLE)
        if not isinstance(data, tuple):
            return
        kind, value = data
        if kind == "group":
            self.model.toggle_group(value)
        elif kind == "row" and value.finding_id is not None:
            self.model.set_checked(value.finding_id, item.checkState(0) == Qt.CheckState.Checked)
        self._sync()

    def _sync(self) -> None:
        """Mirror the model's selection into the check boxes and the bottom bar."""
        model = self.model
        if model is None:
            return
        self._updating = True
        try:
            checked, unchecked = Qt.CheckState.Checked, Qt.CheckState.Unchecked
            for fid, item in self._items.items():
                item.setCheckState(0, checked if model.is_checked(fid) else unchecked)
            states = {"all": checked, "some": Qt.CheckState.PartiallyChecked, "none": unchecked}
            for key, item in self._groups.items():
                item.setCheckState(0, states[model.group_state(key)])
        finally:
            self._updating = False
        self.selection.setText(model.selection_text())
        self.move_button.setEnabled(model.can_clean and bool(model.selected))

    def _reset(self) -> None:
        if self.model is not None:
            self.model.reset()
            self._sync()

    def _clear_selection(self) -> None:
        if self.model is not None:
            self.model.clear()
            self._sync()

    def _current_row(self) -> ResultRow | None:
        item = self.tree.currentItem()
        data = item.data(0, _ROLE) if item is not None else None
        if isinstance(data, tuple) and data[0] == "row":
            row: ResultRow = data[1]
            return row
        return None

    def _on_current(self, *_: object) -> None:
        row = self._current_row()
        self.open_button.setEnabled(row is not None and row.raw_path is not None)

    def _open_current(self) -> None:
        row = self._current_row()
        if row is not None and row.raw_path is not None:
            self.win.open_path(row.raw_path)

    def _menu(self, pos: Any) -> None:
        row = self._current_row()
        if row is None or row.raw_path is None:
            return
        menu = QMenu(self)
        action = QAction(tr(self.win.lang, "gui.results.open"), menu)
        path = row.raw_path
        action.triggered.connect(lambda: self.win.open_path(path))
        menu.addAction(action)
        menu.exec(self.tree.viewport().mapToGlobal(pos))

    # -- test helpers ----------------------------------------------------------------------

    def tree_item(self, finding_id: int) -> QTreeWidgetItem | None:
        return self._items.get(finding_id)

    def group_item(self, key: str) -> QTreeWidgetItem | None:
        return self._groups.get(key)

    def all_rows(self) -> list[tuple[QTreeWidgetItem, ResultRow]]:
        out: list[tuple[QTreeWidgetItem, ResultRow]] = []
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            if top is None:
                continue
            for j in range(top.childCount()):
                child = top.child(j)
                data = child.data(0, _ROLE) if child is not None else None
                if child is not None and isinstance(data, tuple) and data[0] == "row":
                    out.append((child, data[1]))
        return out


class _ExecutePage(QWidget):
    def __init__(self, win: MainWindow) -> None:
        super().__init__()
        self.win = win
        lang = win.lang
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(10)
        self.title = _plain(tr(lang, "gui.execute.title"), point=16)
        layout.addWidget(self.title)
        self.note = _plain(tr(lang, "gui.execute.note"))
        layout.addWidget(self.note)
        self.bar = QProgressBar()
        layout.addWidget(self.bar)
        self.status = _plain("")
        layout.addWidget(self.status)
        self.banners = QVBoxLayout()
        layout.addLayout(self.banners)
        self.table = QTreeWidget()
        self.table.setRootIsDecorated(False)
        self.table.setHeaderLabels(
            [tr(lang, "gui.col.outcome"), tr(lang, "gui.col.path"), tr(lang, "gui.col.reason")]
        )
        self.table.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(0, 160)
        layout.addWidget(self.table, 1)
        self.summary = QVBoxLayout()
        layout.addLayout(self.summary)
        buttons = QHBoxLayout()
        self.history_button = QPushButton(tr(lang, "gui.result.history"))
        self.history_button.clicked.connect(win.show_history)
        self.home_button = QPushButton(tr(lang, "gui.result.home"))
        self.home_button.clicked.connect(win.show_home)
        buttons.addStretch(1)
        buttons.addWidget(self.history_button)
        buttons.addWidget(self.home_button)
        layout.addLayout(buttons)
        self.view: ExecutionView | None = None

    def start(self, view: ExecutionView) -> None:
        self.view = view
        self.title.setText(tr(self.win.lang, "gui.execute.title"))
        self.table.clear()
        _clear(self.banners)
        _clear(self.summary)
        self.bar.setRange(0, max(1, view.total))
        self.bar.setValue(0)
        self.status.setText(view.progress_text())
        self.history_button.setEnabled(False)
        self.home_button.setEnabled(False)

    def add(self, row: OutcomeRow) -> None:
        item = QTreeWidgetItem(self.table, [row.label, row.path, row.reason])
        item.setToolTip(1, tip(row.recycle_path or row.path))
        item.setToolTip(2, tip(row.reason))
        if not row.ok:
            serious = row.alarm or row.unfinished or row.outcome == "permanent"
            item.setForeground(0, QColor("#c0392b" if serious else "#c47f00"))
        if self.view is not None:
            self.bar.setValue(min(self.view.done, self.bar.maximum()))
            self.status.setText(self.view.progress_text())

    def finish(self, report: ExecutionReport | None, error: str | None = None) -> None:
        """Show the outcome. Without a report (the move raised) the page says "Not
        completed", the progress bar stays where it was, and the alarm / "check the
        Recycle Bin" state is still derived from the items reported before the error."""
        lang = self.win.lang
        view = self.view
        completed = report is not None and error is None
        self.title.setText(
            tr(lang, "gui.result.title" if completed else "gui.result.not_completed")
        )
        if completed:
            self.bar.setValue(self.bar.maximum())
        elif view is not None:
            self.bar.setValue(min(view.done, self.bar.maximum()))
        if report is not None and view is not None:
            for row in view.finish(report):
                QTreeWidgetItem(self.table, [row.label, row.path, row.reason])
        if view is not None:
            for b in view.banners():
                self.banners.addWidget(_banner(b))
        if error is not None:
            self.banners.addWidget(_banner(Banner("error", error)))
        if view is not None:
            lines = view.summary_lines(report) if report is not None else view.stopped_lines()
            for line in lines:
                self.summary.addWidget(_plain(line))
        self.status.setText("")
        self.history_button.setEnabled(True)
        self.home_button.setEnabled(True)


class _HistoryPage(QWidget):
    COLUMNS = (
        "history_time",
        "gui.col.outcome",
        "gui.col.size",
        "history_original",
        "gui.col.bin",
        "history_in_bin",
    )

    def __init__(self, win: MainWindow) -> None:
        super().__init__()
        self.win = win
        lang = win.lang
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.addWidget(_plain(tr(lang, "gui.history.title"), point=16))
        self.info = _plain("")
        layout.addWidget(self.info)
        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels([tr(lang, c) for c in self.COLUMNS])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.table, 1)
        self.storage_sense = _plain("")
        layout.addWidget(self.storage_sense)
        back = QPushButton(tr(lang, "gui.back"))
        back.clicked.connect(win.go_back)
        layout.addWidget(back, alignment=Qt.AlignmentFlag.AlignRight)

    def show_history(self, payload: tuple[Any, Any]) -> None:
        history, ss = payload
        lang = self.win.lang
        rows = history_rows(history, lang)
        self.table.setRowCount(len(rows))
        for i, r in enumerate(rows):
            for j, text in enumerate((r.when, r.outcome, r.size, r.path, r.bin_path, r.in_bin)):
                cell = QTableWidgetItem(text)
                cell.setToolTip(tip(text))
                self.table.setItem(i, j, cell)
        info = [] if rows else [tr(lang, "gui.history.empty")]
        if history.skipped:
            info.append(tr(lang, "history_skipped", n=history.skipped))
        self.info.setText("\n".join(info))
        self.storage_sense.setText(storage_sense_line(ss, lang))

    def show_error(self, text: str) -> None:
        self.table.setRowCount(0)
        self.info.setText(text)


class _AboutPage(QWidget):
    def __init__(self, win: MainWindow) -> None:
        super().__init__()
        self.win = win
        lang = win.lang
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.addWidget(_plain(tr(lang, "gui.about.title"), point=16))
        layout.addWidget(_plain(tr(lang, "gui.about.version", version=__version__)))
        layout.addWidget(_plain(qt_notice(lang)))
        links = QHBoxLayout()
        self.doc_buttons: dict[str, QPushButton] = {}
        for name, key in (
            ("notices", "gui.about.notices"),
            ("lgpl", "gui.about.lgpl"),
            ("license", "gui.about.license"),
        ):
            button = QPushButton(tr(lang, key))
            button.clicked.connect(lambda _=False, n=name: win.open_document(n))
            links.addWidget(button)
            self.doc_buttons[name] = button
        self.run_button = QPushButton(tr(lang, "gui.about.run"))
        self.run_button.clicked.connect(win.run_diagnostics)
        links.addStretch(1)
        links.addWidget(self.run_button)
        layout.addLayout(links)
        self.summary = _plain("")
        layout.addWidget(self.summary)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["", tr(lang, "gui.col.item"), tr(lang, "gui.col.value")])
        self.tree.setColumnWidth(0, 70)
        self.tree.setColumnWidth(1, 220)
        layout.addWidget(self.tree, 1)
        back = QPushButton(tr(lang, "gui.back"))
        back.clicked.connect(win.go_back)
        layout.addWidget(back, alignment=Qt.AlignmentFlag.AlignRight)

    def running(self) -> None:
        self.summary.setText(tr(self.win.lang, "gui.about.running"))
        self.run_button.setEnabled(False)

    def show_report(self, report: Any) -> None:
        lang = self.win.lang
        self.tree.clear()
        for title, checks in diagnostics_rows(report, lang):
            # A spanned row shows only column 0, so the section title goes there.
            top = QTreeWidgetItem(self.tree, [title])
            top.setFirstColumnSpanned(True)
            font = top.font(0)
            font.setBold(True)
            top.setFont(0, font)
            for status, name, value, hint in checks:
                child = QTreeWidgetItem(top, [status, name, value])
                child.setToolTip(2, tip(f"{value}\n{hint}" if hint else value))
                if hint:
                    QTreeWidgetItem(child, ["", "", f"-> {hint}"])
            top.setExpanded(True)
        self.summary.setText(diagnostics_summary(report, lang))
        self.run_button.setEnabled(True)

    def show_error(self, text: str) -> None:
        self.summary.setText(text)
        self.run_button.setEnabled(True)


def qt_notice(lang: str) -> str:
    """ "Uses Qt x via PySide6 y under the LGPL-3.0" (versions read at run time)."""
    import PySide6
    from PySide6 import QtCore

    return tr(lang, "gui.about.qt", qt=QtCore.qVersion(), pyside=PySide6.__version__)


class MainWindow(QMainWindow):
    """The application window (see module docstring)."""

    def __init__(
        self,
        backend: Backend,
        *,
        runner: TaskRunner | None = None,
        opener: Callable[[str], None] = open_in_file_manager,
        url_opener: Callable[[QUrl], object] = QDesktopServices.openUrl,
        shutdown_block: ShutdownBlock | None = None,
        move_mutex: MoveMutex | None = None,
    ) -> None:
        super().__init__()
        self.backend = backend
        platform = QGuiApplication.platformName()
        self.shutdown_block = (
            shutdown_block if shutdown_block is not None else ShutdownBlock.load(platform)
        )
        self.move_mutex = move_mutex if move_mutex is not None else MoveMutex.load(platform)
        self.lang = backend.lang
        self.runner: TaskRunner = runner if runner is not None else ThreadRunner(self)
        self.opener = opener
        self.url_opener = url_opener
        self.closing = False
        """Set once the user asked to close: queued results no longer change the UI."""
        self.status = backend.clean_status()
        self.busy: str | None = None
        self.results_model: ResultsModel | None = None
        self.execution: ExecutionView | None = None
        self.last_report: ExecutionReport | None = None
        self._cancel: threading.Event | None = None
        self._back: QWidget | None = None
        self.setWindowTitle("Storage Advisor")
        self.resize(QSize(1100, 760))
        self.stack = QStackedWidget()
        self.home = _HomePage(self)
        self.scanning = _ScanPage(self)
        self.results = _ResultsPage(self)
        self.executing = _ExecutePage(self)
        self.history_page = _HistoryPage(self)
        self.about = _AboutPage(self)
        for page in (
            self.home,
            self.scanning,
            self.results,
            self.executing,
            self.history_page,
            self.about,
        ):
            self.stack.addWidget(page)
        self.setCentralWidget(self.stack)
        self.show_home()

    # -- hooks tests replace ---------------------------------------------------------------

    def message_box(self, level: str, text: str) -> QMessageBox:
        """A plain-text message box (``info``, ``warning`` or ``error``)."""
        icons = {
            "info": QMessageBox.Icon.Information,
            "warning": QMessageBox.Icon.Warning,
        }
        box = QMessageBox(self)
        box.setIcon(icons.get(level, QMessageBox.Icon.Critical))
        box.setWindowTitle("Storage Advisor")
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(text)
        box.setStandardButtons(QMessageBox.StandardButton.Ok)
        return box

    def notify(self, level: str, text: str) -> None:
        """Show a message box, unless the window is closing."""
        if self.closing:
            return
        self.message_box(level, text).exec()

    def ask_confirm(self, content: ConfirmContent) -> bool:
        """The modal confirmation; True only when the user pressed the move button."""
        dialog = ConfirmDialog(content, self)
        return dialog.exec() == QDialog.DialogCode.Accepted

    def open_path(self, path: str) -> None:
        try:
            self.opener(path)
        except OSError as exc:
            self.notify("warning", error_text(exc, self.lang))

    def open_document(self, name: str) -> None:
        """Open a bundled licence document (installed app) or its tag-pinned URL."""
        where = document_location(name)
        url = QUrl(where) if where.startswith("https://") else QUrl.fromLocalFile(where)
        self.url_opener(url)

    def _refuse_busy(self) -> bool:
        """True (and a message) when another task is running."""
        if self.busy is None:
            return False
        self.notify("info", tr(self.lang, "gui.busy"))
        return True

    # -- navigation ----------------------------------------------------------------------

    def _show(self, page: QWidget) -> None:
        current = self.stack.currentWidget()
        if current not in (self.history_page, self.about):
            self._back = current
        self.stack.setCurrentWidget(page)

    def show_home(self) -> None:
        if self.busy in ("scan", "execute"):
            return
        self.status = self.backend.clean_status()
        self.home.refresh()
        self._show(self.home)

    def go_back(self) -> None:
        target = self._back if self._back is not None else self.home
        if target is self.home:
            self.show_home()
        else:
            self.stack.setCurrentWidget(target)

    def browse_folder(self) -> None:
        from PySide6.QtWidgets import QFileDialog

        start = os.environ.get("USERPROFILE") or os.path.expanduser("~")  # noqa: PTH111
        path = QFileDialog.getExistingDirectory(self, tr(self.lang, "gui.home.browse_title"), start)
        if path:
            self.start_scan(os.path.normpath(path))

    # -- scanning ------------------------------------------------------------------------

    def start_scan(self, root: str) -> None:
        if self._refuse_busy():
            return
        problem = self.backend.check_location(root)
        if problem is not None:
            self.notify("warning", tr(self.lang, f"gui.err.{problem}"))
            return
        cancel = threading.Event()
        self._cancel = cancel
        self.busy = "scan"
        self.scanning.start(root)
        self._show(self.scanning)
        backend = self.backend

        def task(progress: Progress) -> ResultsData:
            outcome = backend.scan(
                root,
                progress=lambda p: progress(p),
                cancel=cancel,
                on_phase=lambda phase: progress(phase),
            )
            progress("loading")
            data = backend.load_results(outcome.scan.scan_uid)
            return _with_scan_notes(data, outcome, backend.lang)

        self.runner.run(
            task, done=self._scan_done, failed=self._scan_failed, progress=self._scan_progress
        )

    def _scan_progress(self, value: object) -> None:
        if isinstance(value, ScanProgress):
            self.scanning.progress(value)
        elif isinstance(value, str):
            self.scanning.phase(value)

    def cancel_scan(self) -> None:
        if self._cancel is not None:
            self._cancel.set()
            self.scanning.cancel.setEnabled(False)
            self.scanning.cancel.setText(tr(self.lang, "gui.scan.cancelling"))

    def _scan_done(self, data: ResultsData) -> None:
        self.busy = None
        self._cancel = None
        if not self.closing:
            self.show_results(data)

    def _scan_failed(self, exc: BaseException) -> None:
        self.busy = None
        self._cancel = None
        if self.closing:
            return
        self.show_home()
        # Only a real cancellation reads as one: an error that ends the scan after the user
        # pressed Cancel is still shown as an error.
        if isinstance(exc, StadvError) and exc.code == "cancelled":
            self.notify("info", tr(self.lang, "gui.scan.cancelled"))
        else:
            self.notify(
                "error", tr(self.lang, "gui.error.scan", message=error_text(exc, self.lang))
            )

    # -- results -------------------------------------------------------------------------

    def open_results(self, scan_uid: str | None) -> None:
        if self._refuse_busy():
            return
        self.busy = "load"
        backend = self.backend

        def task(_progress: Progress) -> ResultsData:
            return backend.load_results(scan_uid)

        self.runner.run(task, done=self._load_done, failed=self._load_failed)

    def _load_done(self, data: ResultsData) -> None:
        self.busy = None
        if not self.closing:
            self.show_results(data)

    def _load_failed(self, exc: BaseException) -> None:
        self.busy = None
        self.notify("error", tr(self.lang, "gui.error.results", message=error_text(exc, self.lang)))

    def show_results(self, data: ResultsData) -> None:
        self.status = self.backend.clean_status()
        self.results_model = ResultsModel(data, self.lang, self.status)
        self.results.show_model(self.results_model, self.backend.recoverable_days())
        self._show(self.results)

    # -- moving --------------------------------------------------------------------------

    def request_move(self) -> None:
        model = self.results_model
        if model is None or self.busy is not None or not model.can_clean:
            return
        items = model.selected_items()
        if not items:
            return
        content = model.confirm(self.backend.capacity(items), self.backend.recoverable_days())
        if not self.ask_confirm(content):
            return
        self.start_move(items)

    def start_move(self, items: list[Item]) -> None:
        """Move the confirmed ``items``; the backend plans their handles again and checks
        that every executed item is the confirmed one."""
        self.busy = "execute"
        self._guard_move()
        view = ExecutionView(self.lang, total=len(items))
        self.execution = view
        self.executing.start(view)
        self._show(self.executing)
        backend = self.backend

        def task(progress: Progress) -> ExecutionReport:
            return backend.execute(items, lambda r: progress(r))

        self.runner.run(
            task, done=self._move_done, failed=self._move_failed, progress=self._move_progress
        )

    def _move_progress(self, value: object) -> None:
        if isinstance(value, ItemResult) and self.execution is not None:
            self.executing.add(self.execution.add(value))

    def _move_done(self, report: ExecutionReport) -> None:
        self.busy = None
        self._unguard_move()
        self.last_report = report
        self.executing.finish(report)

    def _move_failed(self, exc: BaseException) -> None:
        self.busy = None
        self._unguard_move()
        self.executing.finish(
            None, tr(self.lang, "gui.error.execute", message=error_text(exc, self.lang))
        )

    # -- history and diagnostics -----------------------------------------------------------

    def show_history(self) -> None:
        self._show(self.history_page)
        if self.busy is not None:  # e.g. the doctor's lock probe must not race a move
            self.history_page.show_error(tr(self.lang, "gui.busy"))
            return
        self.busy = "history"
        backend = self.backend

        def task(_progress: Progress) -> tuple[Any, Any]:
            return backend.history(), backend.storage_sense()

        self.runner.run(task, done=self._history_done, failed=self._history_failed)

    def _history_done(self, payload: tuple[Any, Any]) -> None:
        self.busy = None
        if not self.closing:
            self.history_page.show_history(payload)

    def _history_failed(self, exc: BaseException) -> None:
        self.busy = None
        if not self.closing:
            self.history_page.show_error(
                tr(self.lang, "gui.error.history", message=error_text(exc, self.lang))
            )

    def show_about(self) -> None:
        self._show(self.about)

    def run_diagnostics(self) -> None:
        if self.busy is not None:
            self.about.show_error(tr(self.lang, "gui.busy"))
            return
        self.busy = "diagnostics"
        backend = self.backend
        self.about.running()

        def task(_progress: Progress) -> Any:
            return backend.diagnostics()

        self.runner.run(task, done=self._diagnostics_done, failed=self._diagnostics_failed)

    def _diagnostics_done(self, report: Any) -> None:
        self.busy = None
        if not self.closing:
            self.about.show_report(report)

    def _diagnostics_failed(self, exc: BaseException) -> None:
        self.busy = None
        if not self.closing:
            self.about.show_error(error_text(exc, self.lang))

    def _guard_move(self) -> None:
        """While items move: tell Windows why the session should not end now (shown on
        its sign-out/shutdown screen) and hold the mutex the installer checks."""
        if self.shutdown_block.enabled:
            self.shutdown_block.start(
                int(self.winId()), tr(self.lang, "gui.execute.shutdown_reason")
            )
        self.move_mutex.acquire()

    def _unguard_move(self) -> None:
        self.shutdown_block.stop()
        self.move_mutex.release()

    # -- closing and the end of the session ----------------------------------------------

    @property
    def blocks_session_end(self) -> bool:
        """Items are being moved: the native event filter of ``gui.app`` refuses
        ``WM_QUERYENDSESSION`` (sign-out, shutdown, Restart Manager). In every other state
        the session ends as usual."""
        return self.busy == "execute"

    #: How long :meth:`finish_tasks` waits for a task before it processes events again.
    FINISH_STEP_MS = 100

    def finish_tasks(self, process_events: Callable[[], None]) -> None:
        """After the event loop has returned (e.g. ``quit()`` at the end of the session):
        never let a running ``QThread`` be destroyed. Results no longer change the UI,
        a scan is cancelled, and this waits until the runner is idle, processing events
        so the finished tasks are released on this thread."""
        self.closing = True
        if self._cancel is not None:
            self._cancel.set()
        while self.runner.busy:
            self.runner.wait(self.FINISH_STEP_MS)
            process_events()
        self._unguard_move()

    #: How long closing waits for a task before the window hides and waits in the background.
    CLOSE_WAIT_MS = 3_000

    def _close_when_idle(self) -> None:
        self.close()

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 - Qt override
        """Never destroy a running ``QThread`` (Qt would abort the process while it holds
        the data-folder lock): a move cannot be interrupted, so closing is refused; any
        other task is cancelled and, if it does not end quickly, the window hides and
        closes once the task has finished."""
        if self.busy == "execute":
            event.ignore()
            self.notify("info", tr(self.lang, "gui.execute.busy_close"))
            return
        self.closing = True
        if self._cancel is not None:
            self._cancel.set()
        if self.runner.busy and not self.runner.wait(self.CLOSE_WAIT_MS):
            event.ignore()
            self.hide()
            self.runner.when_idle(self._close_when_idle)
            return
        event.accept()


def _with_scan_notes(data: ResultsData, outcome: ScanOutcome, lang: str) -> ResultsData:
    """Attach the scan's partial flag and its warnings in ``lang`` (pre-flight notices,
    the data folder inside a sync folder)."""
    warnings = [warning_text(n.code, n.message, lang) for n in outcome.preflight.warnings]
    try:
        extra = appdirs.sync_root_warning(appdirs.resolve_dirs())
    except StadvError:
        extra = None
    if extra:
        warnings.append(warning_text("data_in_sync_root", extra, lang))
    return dataclasses.replace(
        data,
        partial=exit_code_for(outcome) is ExitCode.PARTIAL,
        warnings=tuple(warnings),
    )
