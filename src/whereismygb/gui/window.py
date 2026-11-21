"""Qt widgets of the GUI (DESIGN §10.5, docs/UI-DESIGN.md): thin views over :mod:`.presenter`.

A left nav rail (drive scan, results, cleanup history, settings, diagnostics and about)
and one ``QStackedWidget`` of pages: drives (home), scanning, results, moving, history,
settings (the AI sub-categories, :mod:`.aiwidgets`) and diagnostics. AI work runs on its
own daemon-thread runner (:class:`~.aicontrol.AIController`) and never takes ``busy``.
Every decision about what may be checked is made by :class:`~.presenter.ResultsModel`;
the list and the detail pane only mirror it. All untrusted text is shown as plain text
(``Qt.TextFormat.PlainText`` or ``drawText``), never as rich text. Tooltips would
auto-detect rich text, so they are built with :func:`~.widgets.tip` (escaped); message
boxes are created with ``PlainText``.

Long work runs through a :class:`~.tasks.TaskRunner` (``QThread`` s); the window only
reacts to results on the GUI thread. Only one task runs at a time (``MainWindow.busy``):
history and diagnostics wait as well, because the doctor's lock probe could otherwise make
a scan or a move fail. The drive list is read on a task thread too (its probes may block
for seconds). Closing the window never destroys a running ``QThread``: the window cancels
the scan, waits briefly and, if the task is still running (judging, for example), hides
itself and closes for real when the task has finished. While items are moving
(:attr:`MainWindow.blocks_session_end`), the app's native event filter refuses
``WM_QUERYENDSESSION`` (sign-out, shutdown, Restart Manager; ``gui.app``), the window
registers a ``ShutdownBlockReasonCreate`` reason and holds the installer's mutex
(:mod:`.shutdown`); :meth:`MainWindow.finish_tasks` waits for any task still running
after the event loop has returned. Message boxes go through :meth:`MainWindow.notify` and
the move confirmation through :meth:`MainWindow.ask_confirm`, so tests can drive the
window without modal dialogs.

The colours follow Windows' light / dark setting live (``QStyleHints.colorScheme``;
``WHEREISMYGB_THEME=light|dark`` overrides it), see :meth:`MainWindow.apply_theme`.
"""

from __future__ import annotations

import contextlib
import dataclasses
import ntpath
import os
import subprocess
import sys
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import QObject, QPoint, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QCloseEvent,
    QColor,
    QDesktopServices,
    QGuiApplication,
    QResizeEvent,
    QStyleHints,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLayout,
    QListView,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from whereismygb import __version__
from whereismygb.core import appdirs
from whereismygb.core.errors import WhereIsMyGBError
from whereismygb.core.models import ScanProgress
from whereismygb.core.text import clean
from whereismygb.locales import tr
from whereismygb.scan.service import ScanOutcome
from whereismygb.session.clean import Confirmed
from whereismygb.session.drives import DriveChoice
from whereismygb.session.explain import Grade
from whereismygb.session.space import Inside
from whereismygb.trash.model import ItemResult
from whereismygb.trash.service import Excluded, VolumePlan

from . import theme as th
from . import widgets as wd
from .aicontrol import AIController
from .aiservice import AIService, NullAIService
from .aiview import CloudConsentContent, ModelConsentContent
from .aiwidgets import AIStrip, CloudConsentDialog, ModelConsentDialog, SettingsPage
from .backend import Backend, MoveReport, SpaceData, document_location
from .presenter import (
    Banner,
    ConfirmContent,
    DetailView,
    DriveCard,
    ExecutionView,
    InsideView,
    OutcomeRow,
    ResultsModel,
    ScanRunView,
    ScanTarget,
    diagnostics_rows,
    diagnostics_summary,
    drive_cards,
    error_text,
    folder_target,
    history_rows,
    scan_targets,
    start_label,
    status_banners,
    storage_sense_line,
    suggestion_label,
    warning_text,
)
from .shutdown import MoveMutex, ShutdownBlock
from .tasks import DaemonRunner, Progress, TaskRunner, ThreadRunner

__all__ = [
    "ConfirmDialog",
    "MainWindow",
    "ScanRunResult",
    "ShellSelect",
    "error_text",
    "open_in_file_manager",
    "select_in_explorer",
    "tip",
]

tip = wd.tip
plain = wd.plain

#: Tasks during which the nav rail is locked (the page must not change under them).
LOCKING_TASKS = ("scan", "execute", "prepare")
#: Window width below which the nav rail shows icons only.
COMPACT_BELOW = 1120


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
    explorer = ntpath.join(os.environ.get("SYSTEMROOT", r"C:\Windows"), "explorer.exe")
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


# --- small helpers ------------------------------------------------------------------------------


def _clear(layout: QLayout) -> None:
    while layout.count():
        child = layout.takeAt(0)
        if child is None:
            continue
        widget = child.widget()
        if widget is not None:
            widget.hide()
            widget.deleteLater()
        else:
            inner = child.layout()
            if inner is not None:
                _clear(inner)


def _button(text: str, kind: str = "", slot: Callable[[], None] | None = None) -> QPushButton:
    b = QPushButton(text)
    if kind:
        b.setProperty("kind", kind)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    if slot is not None:
        b.clicked.connect(lambda _=False: slot())
    return b


def _frame(name: str) -> QFrame:
    f = QFrame()
    f.setObjectName(name)
    return f


def _vbox(
    widget: QWidget | None = None,
    margins: tuple[int, int, int, int] = (0, 0, 0, 0),
    spacing: int = 0,
) -> QVBoxLayout:
    box = QVBoxLayout(widget) if widget is not None else QVBoxLayout()
    box.setContentsMargins(*margins)
    box.setSpacing(spacing)
    return box


def _hbox(
    widget: QWidget | None = None,
    margins: tuple[int, int, int, int] = (0, 0, 0, 0),
    spacing: int = 0,
) -> QHBoxLayout:
    box = QHBoxLayout(widget) if widget is not None else QHBoxLayout()
    box.setContentsMargins(*margins)
    box.setSpacing(spacing)
    return box


def _scroll(content: QWidget) -> QScrollArea:
    area = QScrollArea()
    area.setWidget(content)
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    content.setObjectName("transparent")
    return area


def _header(title_role: str = "display") -> tuple[QVBoxLayout, QLabel, QLabel]:
    box = _vbox(spacing=6)
    title = plain("", title_role)
    sub = plain("", "lead")
    box.addWidget(title)
    box.addWidget(sub)
    return box, title, sub


def _banners(layout: QVBoxLayout, banners: Sequence[Banner]) -> None:
    _clear(layout)
    for b in banners:
        layout.addWidget(wd.BannerFrame(b))


def _section(title: str, body: str) -> QWidget:
    w = QWidget()
    box = _vbox(w, spacing=4)
    box.addWidget(wd.section(title))
    box.addWidget(plain(body))
    return w


def _ai_section(view: DetailView) -> QFrame:
    """The "AI guess (for reference)" block: the advisory label and description and the
    fixed note that the rules decide (DESIGN §10.5 〔AI GUI 결정〕). Secondary: a trace
    outline and a ruled "AI" tag, never a grade."""
    frame = _frame("note")
    box = _vbox(frame, (12, 10, 12, 12), 6)
    head = _hbox(spacing=8)
    head.addWidget(wd.RuledTag("AI"), 0, Qt.AlignmentFlag.AlignVCenter)
    head.addWidget(wd.section(view.ai_title), 1)
    box.addLayout(head)
    if view.ai_label:
        box.addWidget(plain(view.ai_label, "ai"))
    box.addWidget(plain(view.ai_text, "small"))
    box.addWidget(plain(view.ai_note, "meta"))
    return frame


# --- confirmation dialog -----------------------------------------------------------------------


class ConfirmDialog(QDialog):
    """The explicit confirmation before anything moves. Cancel is the default button."""

    ROW_HEIGHT = 44
    ROWS_SHOWN = 6

    def __init__(self, content: ConfirmContent, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.content = content
        self.setObjectName("confirm")
        self.setWindowTitle(content.window_title)
        self.setModal(True)
        self.setMinimumWidth(540)
        self.setMaximumWidth(680)
        layout = _vbox(self, (28, 26, 28, 22), 16)
        self.title = plain(content.title, "dialog")
        layout.addWidget(self.title)
        self.lead = plain(content.lead, "secondary")
        layout.addWidget(self.lead)
        items = _frame("note")
        # One item view, not a row of widgets per item: thousands can be selected.
        self.rows_model = wd.ConfirmRowModel(content.rows, self)
        self.rows_view = QListViewNoFocus()
        self.rows_view.setModel(self.rows_model)
        self.rows_view.setItemDelegate(wd.ConfirmRowDelegate(self.ROW_HEIGHT + 1, self.rows_view))
        self.rows_view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        shown = max(1, min(len(content.rows), self.ROWS_SHOWN))
        self.rows_view.setFixedHeight(shown * (self.ROW_HEIGHT + 1) + 2)
        if len(content.rows) > self.ROWS_SHOWN:
            self.rows_view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        ib = _vbox(items, (1, 1, 1, 1))
        ib.addWidget(self.rows_view)
        layout.addWidget(items)
        spec = _frame("spec")  # two measurements between trace lines
        sums = _hbox(spec, (0, 10, 0, 10), 24)
        self.size_values: list[QLabel] = []
        for label, value in (content.freed, content.bin_size):
            cell = _vbox(spacing=2)
            cell.addWidget(wd.section(label))
            v = plain(value, "number", wrap=False)
            self.size_values.append(v)
            cell.addWidget(v)
            sums.addLayout(cell, 1)
        layout.addWidget(spec)
        self.fact_labels = [plain(f"–  {f}", "small") for f in content.facts]
        facts = _vbox(spacing=3)
        for fact in self.fact_labels:
            facts.addWidget(fact)
        layout.addLayout(facts)
        self.problem_labels = [plain(p, "error") for p in content.problems]
        for problem in self.problem_labels:
            layout.addWidget(problem)
        self.review_label: QLabel | None = None
        if content.review_note:
            self.review_label = plain(content.review_note, "strong")
            layout.addWidget(self.review_label)
        self.acknowledge: QCheckBox | None = None
        if content.big_batch:
            self.acknowledge = wd.CheckBox(wd.amp(content.acknowledge))
            layout.addWidget(self.acknowledge)
        buttons = _hbox(spacing=10)
        buttons.addStretch(1)
        self.cancel_button = _button(content.cancel_label)
        self.move_button = _button(content.confirm_label, "primary")
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.move_button)
        layout.addLayout(buttons)
        self.move_button.setAutoDefault(False)
        self.move_button.setDefault(False)
        self.cancel_button.setAutoDefault(True)
        self.cancel_button.setDefault(True)
        if self.acknowledge is not None:
            self.acknowledge.toggled.connect(self.move_button.setEnabled)
            self.move_button.setEnabled(False)
        self.move_button.clicked.connect(self.accept)
        self.cancel_button.clicked.connect(self.reject)
        self.cancel_button.setFocus()


# --- drives page -------------------------------------------------------------------------------


class DrivesPage(QWidget):
    def __init__(self, win: MainWindow) -> None:
        super().__init__()
        self.setObjectName("page")
        self.win = win
        lang = win.lang
        outer = _vbox(self)
        content = QWidget()
        col = _vbox(content, (32, 32, 32, 16), 24)
        head, self.title, self.sub = _header()
        self.title.setText(tr(lang, "gui.drives.title"))
        self.sub.setText(tr(lang, "gui.drives.subtitle"))
        self.sub.setMaximumWidth(760)
        col.addLayout(head)
        self.banners = _vbox(spacing=8)
        col.addLayout(self.banners)
        self.status = plain("", "secondary")
        col.addWidget(self.status)
        self.grid = wd.StripStack()
        col.addWidget(self.grid)
        hint = QWidget()  # plain small text under the strips, as wide as they are
        hint.setObjectName("transparent")
        hb = _hbox(hint, (3, 0, 3, 0))
        self.hint = plain(tr(lang, "gui.drives.hint"), "meta")
        hb.addWidget(self.hint, 1)
        col.addWidget(hint)
        col.addStretch(1)
        outer.addWidget(_scroll(content), 1)
        bar = _frame("bottombar")
        actions = _hbox(bar, (32, 14, 32, 14), 12)
        self.folder_button = _button(tr(lang, "gui.drives.folder"), "menu")
        self.folder_menu = QMenu(self.folder_button)
        self.folder_menu.aboutToShow.connect(self._fill_menu)
        self.folder_button.setMenu(self.folder_menu)
        actions.addWidget(self.folder_button)
        self.last_button = _button(tr(lang, "gui.drives.last"), "link", win.open_last_results)
        actions.addWidget(self.last_button)
        actions.addStretch(1)
        self.start_button = _button(start_label(0, lang), "primary", win.start_drive_scan)
        actions.addWidget(self.start_button)
        outer.addWidget(bar)
        self.cards: dict[str, wd.DriveCardWidget] = {}
        self.models: list[DriveCard] = []
        self.menu_actions: list[tuple[str, str]] = []

    def loading(self) -> None:
        self.status.setText(tr(self.win.lang, "gui.drives.loading"))
        self.status.show()
        self.cards = {}
        self.grid.set_widgets([wd.SkeletonCard(), wd.SkeletonCard()])
        self._sync()

    def show_banners(self) -> None:
        _banners(self.banners, status_banners(self.win.status, self.win.lang))

    def show_cards(self, cards: Sequence[DriveCard], keep: set[str] | None = None) -> None:
        lang = self.win.lang
        self.models = list(cards)
        texts = {"free": tr(lang, "gui.drives.free_label"), "low": tr(lang, "gui.drives.low")}
        widgets: list[QWidget] = []
        self.cards = {}
        for c in cards:
            w = wd.DriveCardWidget(c, lang, texts)
            w.set_checked(c.root in keep if keep is not None else c.preselect)
            w.picked.connect(lambda _root, _on: self._sync())
            self.cards[c.root] = w
            widgets.append(w)
        self.grid.set_widgets(widgets)
        if not cards:
            self.status.setText(tr(lang, "gui.drives.none"))
            self.status.show()
        else:
            self.status.hide()
        self._sync()

    def show_error(self, text: str) -> None:
        self.cards = {}
        self.grid.set_widgets([])
        self.status.setText(tr(self.win.lang, "gui.drives.error", message=text))
        self.status.show()
        self._sync()

    def selected(self) -> list[DriveCard]:
        return [c for c in self.models if c.root in self.cards and self.cards[c.root].checked]

    def last_scans(self) -> list[str]:
        """Current scans of the selected drives (or of every drive when none selected
        has one)."""
        chosen = [c.last_scan_uid for c in self.selected() if c.last_scan_uid]
        if chosen:
            return chosen
        return [c.last_scan_uid for c in self.models if c.scannable and c.last_scan_uid]

    def _sync(self) -> None:
        n = len(self.selected())
        self.start_button.setText(start_label(n, self.win.lang))
        self.start_button.setEnabled(n > 0)
        self.last_button.setVisible(bool(self.last_scans()))

    def _fill_menu(self) -> None:
        win, lang = self.win, self.win.lang
        self.folder_menu.clear()
        self.menu_actions = []
        for s in win.backend.suggestions():
            label = f"{suggestion_label(s, lang)}  ·  {clean(s.path)}"
            action = self.folder_menu.addAction(wd.amp(label))
            action.triggered.connect(lambda _=False, p=s.path: win.scan_folder(p))
            self.menu_actions.append((label, s.path))
        if self.menu_actions:
            self.folder_menu.addSeparator()
        other = self.folder_menu.addAction(tr(lang, "gui.drives.browse"))
        other.triggered.connect(lambda _=False: win.browse_folder())


# --- scanning page -----------------------------------------------------------------------------


class ScanCard(wd.Footprint):
    """One scan target: a footprint with its name, an LED + state word, the segmented
    track, three counters in figures, the folder being read and the two steps."""

    LEDS = {"run": ("check", True), "done": ("safe", True), "failed": ("risk", True)}

    def __init__(self, target: ScanTarget, lang: str) -> None:
        super().__init__()
        col = _vbox(self, (24, 20, 24, 20), 14)
        head = _hbox(spacing=8)
        self.name = plain(target.name, "name", wrap=False)
        self.name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.led = wd.Led("rule")
        self.led.set_led("rule", False)
        self.state = plain("", "state", wrap=False)
        head.addWidget(self.name, 1)
        head.addWidget(self.led, 0, Qt.AlignmentFlag.AlignVCenter)
        head.addWidget(self.state)
        col.addLayout(head)
        self.bar = wd.RunBar()
        col.addWidget(self.bar)
        self.stats = QWidget()
        grid = QGridLayout(self.stats)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(0)
        self.values: list[QLabel] = []
        self.labels: list[QLabel] = []
        for i in range(3):
            v = plain("0", "stat", wrap=False)
            label = plain("", "meta")
            self.values.append(v)
            self.labels.append(label)
            grid.addWidget(v, 0, i)
            grid.addWidget(label, 1, i)
            grid.setColumnStretch(i, 1)
        col.addWidget(self.stats)
        self.current = plain("", "mono", wrap=False)
        self.current.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        col.addWidget(self.current)
        self.steps = wd.Steps([tr(lang, "gui.scan.step.read"), tr(lang, "gui.scan.step.grade")])
        col.addWidget(self.steps)
        self.error = plain("", "error")
        col.addWidget(self.error)

    def show_state(self, view: ScanRunView, i: int) -> None:
        text, tone = view.state(i)
        self.state.setText(text)
        if self.state.property("tone") != tone:  # re-polish only on a change (10x a second)
            self.state.setProperty("tone", tone)
            self.state.style().unpolish(self.state)
            self.state.style().polish(self.state)
            token, on = self.LEDS.get(tone, ("rule", False))
            self.led.set_led(token, on)
        s = view.states[i].value
        bar = {"running": "running", "done": "done", "failed": "failed"}.get(s, "waiting")
        if bar != self.bar.state:
            self.bar.set_state(bar)
        active = s in ("running", "done")
        self.stats.setVisible(active)
        self.steps.setVisible(active)
        if active:
            for (value, label), vl, ll in zip(view.stats(i), self.values, self.labels, strict=True):
                vl.setText(value)
                ll.setText(label)
            self.steps.set_states(view.steps(i))
        current = view.current(i)
        self.current.setText(current)
        self.current.setToolTip(tip(current))
        self.current.setVisible(bool(current))
        self.error.setText(view.errors[i])
        self.error.setVisible(bool(view.errors[i]))


class ScanPage(QWidget):
    def __init__(self, win: MainWindow) -> None:
        super().__init__()
        self.setObjectName("page")
        self.win = win
        lang = win.lang
        outer = _vbox(self)
        content = QWidget()
        col = _vbox(content, (32, 32, 32, 16), 24)
        head, self.title, self.sub = _header()
        col.addLayout(head)
        self.cards_box = _vbox(spacing=16)
        col.addLayout(self.cards_box)
        col.addStretch(1)
        outer.addWidget(_scroll(content), 1)
        foot_w = _frame("bottombar")
        foot = _hbox(foot_w, (32, 14, 32, 14), 12)
        self.note = plain(tr(lang, "gui.scan.cancel_note"), "meta")
        foot.addWidget(self.note, 1)
        self.back_button = _button(tr(lang, "gui.scan.back"), "", win.show_drives)
        self.results_button = _button(
            tr(lang, "gui.scan.open_results"), "primary", win.open_scanned
        )
        self.cancel = _button(tr(lang, "gui.scan.cancel"), "", win.cancel_scan)
        for b in (self.back_button, self.results_button, self.cancel):
            foot.addWidget(b)
        outer.addWidget(foot_w)
        self.view: ScanRunView | None = None
        self.cards: list[ScanCard] = []

    def start(self, view: ScanRunView) -> None:
        self.view = view
        _clear(self.cards_box)
        self.cards = [ScanCard(t, self.win.lang) for t in view.targets]
        for c in self.cards:
            self.cards_box.addWidget(c)
        self.cancel.setEnabled(True)
        self.cancel.setText(tr(self.win.lang, "gui.scan.cancel"))
        self.refresh()

    def refresh(self) -> None:
        view = self.view
        if view is None:
            return
        self.title.setText(view.title())
        self.sub.setText(view.subtitle())
        for i, card in enumerate(self.cards):
            card.show_state(view, i)
        finished = view.finished
        self.cancel.setVisible(not finished)
        self.note.setVisible(not finished)
        self.back_button.setVisible(finished)
        self.results_button.setVisible(finished and self.win.scanned is not None)


# --- results page ------------------------------------------------------------------------------


class DetailPane(QWidget):
    """The explanation of the current row (plain text only)."""

    def __init__(self, page: ResultsPage) -> None:
        super().__init__()
        self.page = page
        self.setObjectName("transparent")
        self.box = _vbox(self, (24, 4, 16, 20), 14)
        self.view: DetailView | None = None
        self.inside_box = _vbox(spacing=6)
        self.copied: QLabel | None = None
        self.open_button: QPushButton | None = None
        self.inside_button: QPushButton | None = None
        self.members = wd.MemberListModel(self)
        """The members of a grouped row (one item view, however many there are)."""
        self.members.on_toggle = page.member_toggled
        self.member_list: wd.MemberList | None = None
        self.details_frame: QFrame | None = None
        self.ai_section: QFrame | None = None
        """The "AI guess" box of the current item (None when the AI did not describe it)."""
        self.inside_anchor: QFrame | None = None
        self.scroll_pending = False
        self.top_pending = False
        self._settle_timer = QTimer(self)
        self._settle_timer.setSingleShot(True)
        self._settle_timer.setInterval(200)
        self._settle_timer.timeout.connect(self._settled)

    def show_view(self, view: DetailView | None) -> None:
        self.view = view
        _clear(self.box)
        self.inside_box = _vbox(spacing=6)
        self.inside_anchor = None
        self.scroll_pending = False
        self.to_top()
        self.member_list = None
        model = self.page.model
        self.members.set_rows(
            view.members if view is not None else (),
            model.is_checked if model is not None else (lambda _i: False),
            self.page.win.lang,
        )
        self.open_button = self.inside_button = None
        self.copied = None
        lang = self.page.win.lang
        if view is None:
            self.box.addWidget(plain(tr(lang, "gui.detail.pick"), "secondary"))
            self.box.addStretch(1)
            return
        self.box.addWidget(wd.GradeChip(view.chip, view.grade.value))
        self.box.addWidget(plain(view.title, "heading"))
        self.box.addWidget(plain(view.size, "big", wrap=False))
        self.box.addWidget(_section(tr(lang, "gui.detail.what"), view.what))
        self.ai_section = None
        if view.ai_title:
            self.ai_section = _ai_section(view)
            self.box.addWidget(self.ai_section)
        self.box.addWidget(_section(view.why_title, view.why))
        how = _section(tr(lang, "gui.detail.how"), view.how)
        self.box.addWidget(how)
        if view.command:
            code = _frame("codebox")
            cb = _hbox(code, (12, 8, 8, 8), 8)
            cmd = plain(view.command, "code")
            cmd.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            cb.addWidget(cmd, 1)
            copy = _button(tr(lang, "gui.detail.copy"), "small")
            copy.clicked.connect(lambda _=False, c=view.command: self.page.copy_command(c))
            cb.addWidget(copy)
            self.box.addWidget(code)
            if view.command_note:
                self.box.addWidget(plain(view.command_note, "meta"))
            self.copied = plain("", "meta")
            self.box.addWidget(self.copied)
            self.copied.hide()
        if view.note:
            self.box.addWidget(plain(view.note, "meta"))
        if view.members:
            self.box.addWidget(wd.section(tr(lang, "gui.detail.members")))
            members = wd.MemberList()
            members.setModel(self.members)
            members.fit(len(view.members))
            members.toggle.connect(self.page.member_toggled)
            self.member_list = members
            self.box.addWidget(members)
            if view.group_hint:
                self.box.addWidget(plain(view.group_hint, "meta"))
        buttons = _hbox(spacing=8)
        if view.open_path is not None:
            self.open_button = _button(tr(lang, "gui.detail.open"), "small")
            path = view.open_path
            self.open_button.clicked.connect(lambda _=False: self.page.win.open_path(path))
            buttons.addWidget(self.open_button)
        if view.inside is not None:
            self.inside_button = _button(tr(lang, "gui.detail.inside"), "small")
            uid, ipath = view.inside
            self.inside_button.clicked.connect(
                lambda _=False: self.page.win.show_inside(uid, ipath)
            )
            buttons.addWidget(self.inside_button)
        buttons.addStretch(1)
        if buttons.count() > 1:
            self.box.addLayout(buttons)
        self.box.addLayout(self.inside_box)
        if view.path:
            self.box.addWidget(_frame("divider"))
            path_label = plain(view.path, "mono")
            path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.box.addWidget(path_label)
        more = _button(tr(lang, "gui.detail.more"), "link")
        more.setCheckable(True)
        self.details_frame = QFrame()
        grid = QGridLayout(self.details_frame)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(4)
        for n, (label, value) in enumerate(view.details):
            grid.addWidget(plain(label, "meta", wrap=False), n, 0, Qt.AlignmentFlag.AlignTop)
            v = plain(value, "mono")
            v.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            grid.addWidget(v, n, 1)
        grid.setColumnStretch(1, 1)
        self.details_frame.hide()
        more.toggled.connect(self.details_frame.setVisible)
        self.box.addWidget(more, 0, Qt.AlignmentFlag.AlignLeft)
        self.box.addWidget(self.details_frame)
        self.box.addStretch(1)

    def _down(self, path: str) -> Callable[[], None]:
        return lambda: self.page.win.inside_down(path)

    def show_inside(self, view: InsideView, depth: int) -> None:
        lang = self.page.win.lang
        _clear(self.inside_box)
        self.inside_anchor = _frame("divider")
        self.inside_box.addWidget(self.inside_anchor)
        head = _hbox(spacing=6)
        if depth > 0:
            up = _button(tr(lang, "gui.inside.up"), "link", self.page.win.inside_up)
            up.setIcon(wd.button_icon("back", wd.current().link, 14))
            head.addWidget(up)
        head.addWidget(wd.section(view.title), 1)
        self.inside_box.addLayout(head)
        if not view.entries:
            self.inside_box.addWidget(plain(view.empty, "meta"))
        for e in view.entries:
            row = _hbox(spacing=12)
            row.addWidget(wd.IconLabel("folder" if e.is_dir else "file", 14, "ink3"))
            if e.is_dir:
                name: QWidget = _button(wd.amp(e.name), "link", self._down(e.path))
                name.setToolTip(tip(e.path))
            else:
                name = plain(e.name, wrap=False)
                name.setToolTip(tip(e.path))
            name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            row.addWidget(name, 1)
            row.addWidget(plain(e.size, "figure", wrap=False))
            self.inside_box.addLayout(row)
        self.scroll_pending = True
        self.top_pending = False
        QTimer.singleShot(0, self.scroll_to_inside)

    def to_top(self) -> None:
        """A new item starts at its title: back to the top now and while the new content
        is laid out (the old scroll position must not carry over)."""
        scroll = getattr(self.page, "detail_scroll", None)
        if scroll is None:
            return
        scroll.verticalScrollBar().setValue(0)
        self.top_pending = True
        self._settle_timer.start()  # restarted by every new item: one timer, not one per click

    def _settled(self) -> None:
        self.top_pending = False

    def range_changed(self) -> None:
        if self.scroll_pending:
            self.scroll_to_inside()
        elif self.top_pending:
            self.page.detail_scroll.verticalScrollBar().setValue(0)

    def scroll_to_inside(self) -> None:
        """Bring the drill-down (below the explanation) into view once laid out."""
        anchor = self.inside_anchor
        if not self.scroll_pending or anchor is None:
            return
        bar = self.page.detail_scroll.verticalScrollBar()
        y = anchor.mapTo(self, QPoint(0, 0)).y() - 12
        if bar.maximum() >= min(y, 1):
            bar.setValue(y)
            self.scroll_pending = bar.value() < y  # the layout may still grow


class ResultsPage(QWidget):
    def __init__(self, win: MainWindow) -> None:
        super().__init__()
        self.setObjectName("page")
        self.win = win
        lang = win.lang
        self.model: ResultsModel | None = None
        outer = _vbox(self)
        top = QWidget()
        tcol = _vbox(top, (32, 28, 32, 0), 16)
        head, self.title, self.sub = _header("title")
        tcol.addLayout(head)
        self.banners = _vbox(spacing=8)
        tcol.addLayout(self.banners)
        self.tabbar = _frame("tabbar")  # drive filter: underline tabs
        self.chips_row = _hbox(self.tabbar, spacing=24)
        tcol.addWidget(self.tabbar)
        # the memory map: one bar split by grade and its legend (LED + word + GB + count)
        # under it; a legend entry filters the list
        mapbox = _vbox(spacing=6)
        self.memmap = wd.MemoryMap()
        mapbox.addWidget(self.memmap)
        bins = _hbox(spacing=8)
        self.bins = [wd.GradeBin() for _ in Grade]
        for g, b in zip(Grade, self.bins, strict=True):
            b.clicked.connect(lambda _=False, grade=g: self._grade_clicked(grade))
            bins.addWidget(b)
        mapbox.addLayout(bins)
        tcol.addLayout(mapbox)
        self.notices = _vbox(spacing=4)
        tcol.addLayout(self.notices)
        self.ai_strip = AIStrip(
            lang,
            on_settings=lambda: win.show_settings(),
            on_stop=lambda: win.ai.stop(),
            on_close=lambda: win.ai.close_strip(),
        )
        tcol.addWidget(self.ai_strip)
        outer.addWidget(top)
        mid = _hbox(margins=(32, 16, 0, 0), spacing=0)
        listp = _frame("panel")
        lcol = _vbox(listp, (1, 1, 1, 1))
        lhead = _hbox(margins=(16, 8, 10, 8), spacing=4)
        self.list_label = plain("", "meta", wrap=False)
        lhead.addWidget(self.list_label, 1)
        self.safe_button = _button(tr(lang, "gui.results.select_safe"), "link", self._select_safe)
        self.safe_button.setToolTip(tip(tr(lang, "gui.results.select_safe_tip")))
        self.defaults = _button(tr(lang, "gui.results.defaults"), "link", self._reset)
        self.clear_button = _button(tr(lang, "gui.results.clear"), "link", self._clear_selection)
        for link in (self.safe_button, self.defaults, self.clear_button):
            lhead.addWidget(link)
        lcol.addLayout(lhead)
        lcol.addWidget(_frame("divider"))
        self.table_header = wd.TableHeader(
            [tr(lang, f"gui.results.col.{c}") for c in ("grade", "name", "size")]
        )
        lcol.addWidget(self.table_header)
        self.list_model = wd.RowListModel(self)
        self.list = wd.RowList()
        self.list.setModel(self.list_model)
        self.list.setItemDelegate(wd.RowDelegate(self.list))
        self.list.toggle.connect(self.toggle_row)
        self.list.selectionModel().currentChanged.connect(lambda *_: self._on_current())
        self._refreshing = False
        """True while :meth:`refresh` moves the current row (it builds the detail once)."""
        self._detail_key: str | None = None
        lcol.addWidget(self.list, 1)
        self.empty = plain("", "secondary")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setContentsMargins(16, 32, 16, 32)
        lcol.addWidget(self.empty)
        self.list.verticalScrollBar().rangeChanged.connect(lambda *_: self._header_inset())
        mid.addWidget(listp, 1)
        mid.addSpacing(24)
        self.detail_panel = _frame("detailcol")  # a column behind a vertical trace, no card
        self.detail_panel.setFixedWidth(360)
        dcol = _vbox(self.detail_panel, (1, 0, 0, 0))
        self.detail = DetailPane(self)
        self.detail_scroll = _scroll(self.detail)
        self.detail_scroll.verticalScrollBar().rangeChanged.connect(
            lambda *_: self.detail.range_changed()
        )
        dcol.addWidget(self.detail_scroll)
        mid.addWidget(self.detail_panel)
        outer.addLayout(mid, 1)
        bar = _frame("bottombar")
        bb = _hbox(bar, (32, 14, 32, 14), 14)
        self.selection = plain("", "figure", wrap=False)
        self.freed = plain("", "figure", wrap=False)
        self.fine = plain(tr(lang, "gui.results.fine"), "meta")
        self.fine.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        bb.addWidget(self.selection)
        bb.addWidget(plain("·", "meta", wrap=False))
        bb.addWidget(self.freed)
        bb.addWidget(self.fine, 1)
        self.move_button = _button(tr(lang, "gui.results.move"), "primary", win.request_move)
        bb.addWidget(self.move_button)
        outer.addWidget(bar)
        self.chip_buttons: dict[str, QPushButton] = {}
        self.stale_shown = False

    # -- filling -------------------------------------------------------------------------

    def show_model(self, model: ResultsModel) -> None:
        self.model = model
        self.stale_shown = model.stale
        self.title.setText(model.title())
        self.sub.setText(model.subtitle())
        _banners(self.banners, model.banners())
        _clear(self.chips_row)
        self.chip_buttons = {}
        free = {f"{c.letter}:": c.free for c in self.win.drives.models if c.free}
        for chip in model.chips(free):
            b = _button(chip.label, "tab")
            b.setCheckable(True)
            b.setFocusPolicy(Qt.FocusPolicy.TabFocus)  # a focus mark only from the keyboard
            b.clicked.connect(lambda _=False, k=chip.key: self._drive_clicked(k))
            self.chip_buttons[chip.key] = b
            self.chips_row.addWidget(b)
        self.chips_row.addStretch(1)
        self.tabbar.setVisible(bool(self.chip_buttons))
        _clear(self.notices)
        for text in model.notices():
            self.notices.addWidget(plain(f"–  {text}", "meta"))
        self.refresh(keep_current=False)

    def refresh(self, *, keep_current: bool = True, detail: bool = False) -> None:
        """Show the model's rows for the current filters. The detail pane is built once,
        and only when the current row changed (or ``detail``: its content changed, e.g.
        items were moved or the theme switched); a filter click that keeps the current
        row keeps its explanation and drill-down."""
        model = self.model
        if model is None:
            return
        current = self.current_key() if keep_current else None
        rows = model.visible_rows()
        self._refreshing = True
        try:
            self.list_model.set_rows(rows, model.row_state, model.lang)
            self.list_label.setText(model.list_header())
            self.list.setVisible(bool(rows))
            self.empty.setVisible(not rows)
            self.empty.setText(model.empty_text())
            for key, b in self.chip_buttons.items():
                b.setChecked(key == model.drive_filter)
            views = model.bins()
            for v, grade_bin in zip(views, self.bins, strict=True):
                grade_bin.set_view(
                    v,
                    checked=model.grade_filter is v.grade,
                    dimmed=model.grade_filter not in (None, v.grade),
                )
            self.memmap.set_parts(
                [
                    (v.grade.value, size, model.grade_filter in (None, v.grade))
                    for v, size in zip(views, model.grade_bytes(), strict=True)
                ],
                ", ".join(f"{v.label} {v.size}" for v in views),
            )
            target = self.list_model.row_of(current) if current is not None else -1
            if target < 0 and rows:
                target = 0
            if target >= 0:
                self.list.setCurrentIndex(self.list_model.index(target))
        finally:
            self._refreshing = False
        if detail or not keep_current or self.current_key() != self._detail_key:
            self._current_changed()
        else:
            self._refresh_members()
        self._sync()

    def _header_inset(self) -> None:
        bar = self.list.verticalScrollBar()
        self.table_header.set_inset(bar.width() if bar.maximum() > 0 else 0)

    def _sync(self, keys: Sequence[str] | None = None) -> None:
        """Bottom bar, Move button and the check marks of the rows ``keys`` (every row
        when None; ``()`` repaints none)."""
        model = self.model
        if model is None:
            return
        count, freed = model.selection_text()
        self.selection.setText(count)
        self.freed.setText(freed)
        if model.stale != self.stale_shown:  # results left open have aged past 24 hours
            self.stale_shown = model.stale
            _banners(self.banners, model.banners())
        self.move_button.setEnabled(
            model.can_clean and bool(model.selected) and self.win.busy is None
        )
        self.list_model.changed(keys)

    # -- interaction ---------------------------------------------------------------------

    def current_key(self) -> str | None:
        index = self.list.currentIndex()
        row = index.data(wd.ROW_ROLE) if index.isValid() else None
        return row.key if row is not None else None

    def select_key(self, key: str) -> bool:
        n = self.list_model.row_of(key)
        if n < 0:
            return False
        self.list.setCurrentIndex(self.list_model.index(n))
        return True

    def _on_current(self) -> None:
        if not self._refreshing:
            self._current_changed()

    def _current_changed(self) -> None:
        key = self.current_key()
        model = self.model
        self._detail_key = key
        self.win.reset_inside()
        self.detail.show_view(model.detail(key) if model is not None and key is not None else None)

    def toggle_row(self, key: str) -> None:
        if self.model is None:
            return
        self.model.toggle_row(key)
        self._sync([key])
        if key == self.current_key():
            self._refresh_members()

    def member_toggled(self, item_id: str, on: bool) -> None:
        if self.model is not None:
            self.model.set_item(item_id, on)
            view = self.detail.view
            self._sync([view.key] if view is not None else None)
            self.detail.members.changed([item_id])

    def _refresh_members(self) -> None:
        self.detail.members.changed()

    def _grade_clicked(self, grade: Grade) -> None:
        if self.model is not None:
            self.model.set_grade(grade)
            self.refresh()

    def _drive_clicked(self, key: str) -> None:
        if self.model is not None:
            self.model.set_drive(key)
            self.refresh()

    def _select_safe(self) -> None:
        if self.model is not None:
            self.model.select_safe()
            self._sync()
            self._refresh_members()

    def _reset(self) -> None:
        if self.model is not None:
            self.model.reset()
            self._sync()
            self._refresh_members()

    def _clear_selection(self) -> None:
        if self.model is not None:
            self.model.clear()
            self._sync()
            self._refresh_members()

    def ai_rows_changed(self, keys: Sequence[str]) -> None:
        """Advisory labels arrived (or were removed) for the rows ``keys``: repaint only
        those rows (``dataChanged``), never the whole list, and rebuild the detail pane
        only when the current row is one of them."""
        model = self.model
        if model is None or not keys:
            return
        rows = [r for r in (model.row(k) for k in keys) if r is not None]
        self.list_model.replace_rows(rows)
        current = self.current_key()
        if current is not None and current in keys:
            self._current_changed()

    def copy_command(self, command: str) -> None:
        QGuiApplication.clipboard().setText(command)
        if self.detail.copied is not None:
            self.detail.copied.setText(tr(self.win.lang, "gui.detail.copied"))
            self.detail.copied.show()


# --- moving page -------------------------------------------------------------------------------


class ExecutePage(QWidget):
    def __init__(self, win: MainWindow) -> None:
        super().__init__()
        self.setObjectName("page")
        self.win = win
        lang = win.lang
        col = _vbox(self, (32, 32, 32, 24), 18)
        head, self.title, self.sub = _header()
        col.addLayout(head)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        col.addWidget(self.bar)
        self.status = plain("", "meta")
        col.addWidget(self.status)
        self.banners = _vbox(spacing=8)
        col.addLayout(self.banners)
        self.tiles = _hbox(spacing=24)
        col.addLayout(self.tiles)
        panel = _frame("panel")
        pc = _vbox(panel, (1, 1, 1, 1))
        self.outcomes = wd.OutcomeListModel(self)
        self.table = QListViewNoFocus()
        self.table.setModel(self.outcomes)
        self.table.setItemDelegate(wd.OutcomeDelegate(self.table))
        pc.addWidget(self.table)
        col.addWidget(panel, 1)
        self.lines = _vbox(spacing=4)
        col.addLayout(self.lines)
        buttons = _hbox(spacing=10)
        buttons.addStretch(1)
        self.history_button = _button(tr(lang, "gui.result.history"), "", win.show_history)
        self.home_button = _button(tr(lang, "gui.result.home"), "primary", win.show_drives)
        buttons.addWidget(self.history_button)
        buttons.addWidget(self.home_button)
        col.addLayout(buttons)
        self.view: ExecutionView | None = None

    def start(self, view: ExecutionView) -> None:
        lang = self.win.lang
        self.view = view
        self.title.setText(tr(lang, "gui.execute.title"))
        self.sub.setText(tr(lang, "gui.execute.note"))
        self.sub.show()
        self.outcomes.clear()
        _clear(self.banners)
        _clear(self.tiles)
        _clear(self.lines)
        self.bar.setRange(0, max(1, view.total))
        self.bar.setValue(0)
        self.status.setText(view.progress_text())
        self.status.show()
        self.history_button.setEnabled(False)
        self.home_button.setEnabled(False)

    def add(self, row: OutcomeRow) -> None:
        self.outcomes.append(row)
        if self.view is not None:
            self.bar.setValue(min(self.view.done, self.bar.maximum()))
            self.status.setText(self.view.progress_text())

    def finish(self, report: MoveReport | None, error: str | None = None) -> None:
        """Show the outcome. Without a report or with an error the page says "Not
        finished", the progress bar stays where it was, and the alarm / "check the
        Recycle Bin" state is derived from the items reported before the error."""
        view = self.view
        if view is None:
            return
        done = view.finish(report)
        self.title.setText(done.title)
        self.sub.setText("")
        self.sub.hide()
        completed = report is not None and report.error is None and error is None
        self.bar.setValue(self.bar.maximum() if completed else min(view.done, self.bar.maximum()))
        _banners(self.banners, view.banners())
        if error is not None:
            self.banners.addWidget(wd.BannerFrame(Banner("error", error)))
        for label, value in done.tiles:
            tile = _frame("spec")  # a measurement between trace lines, not a card
            tb = _vbox(tile, (0, 10, 0, 10), 2)
            tb.addWidget(wd.section(label))
            tb.addWidget(plain(value, "number", wrap=False))
            self.tiles.addWidget(tile, 1)
        for line in done.lines:
            self.lines.addWidget(plain(line, "secondary"))
        self.status.setText("")
        self.status.hide()
        self.history_button.setEnabled(True)
        self.home_button.setEnabled(True)


class QListViewNoFocus(QListView):
    def __init__(self) -> None:
        super().__init__()
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setUniformItemSizes(True)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)


# --- history page ------------------------------------------------------------------------------


class HistoryPage(QWidget):
    COLUMNS = (
        "gui.history.col.when",
        "gui.history.col.outcome",
        "gui.history.col.size",
        "gui.history.col.path",
        "gui.history.col.in_bin",
    )

    def __init__(self, win: MainWindow) -> None:
        super().__init__()
        self.setObjectName("page")
        self.win = win
        lang = win.lang
        col = _vbox(self, (32, 32, 32, 24), 20)
        head, self.title, self.sub = _header()
        self.title.setText(tr(lang, "gui.history.title"))
        self.sub.setText(tr(lang, "gui.history.subtitle"))
        col.addLayout(head)
        self.info = plain("", "secondary")
        col.addWidget(self.info)
        panel = _frame("panel")
        pc = _vbox(panel, (1, 1, 1, 1))
        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels([tr(lang, c) for c in self.COLUMNS])
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(42)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        header = self.table.horizontalHeader()
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.setHighlightSections(False)
        header.setMinimumSectionSize(72)
        size_header = QTableWidgetItem(tr(lang, self.COLUMNS[2]))
        size_header.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.table.setHorizontalHeaderItem(2, size_header)
        # Sized to their contents once per fill (show_history), not live: a live
        # ResizeToContents column re-measured every row on each setItem (500 rows took
        # over 30 s) and again on every window resize.
        for n in range(len(self.COLUMNS)):
            mode = QHeaderView.ResizeMode.Stretch if n == 3 else QHeaderView.ResizeMode.Fixed
            header.setSectionResizeMode(n, mode)
        pc.addWidget(self.table)
        col.addWidget(panel, 1)
        self.storage_sense = plain("", "meta")
        col.addWidget(self.storage_sense)

    def show_history(self, payload: tuple[Any, Any]) -> None:
        history, ss = payload
        lang = self.win.lang
        rows = history_rows(history, lang)
        self.table.setUpdatesEnabled(False)
        self.table.setRowCount(0)  # drop the old items at once, not cell by cell
        self.table.setRowCount(len(rows))
        t = wd.current()
        tones = {k: th.tone_color(t, k) for k in ("ok", "warn", "bad")}
        for i, r in enumerate(rows):
            for j, text in enumerate((r.when, r.outcome, r.size, r.path, r.in_bin)):
                cell = QTableWidgetItem(text)
                cell.setToolTip(tip(f"{r.path}\n{r.bin_path}" if j == 3 else text))
                if j == 1:
                    cell.setForeground(QColor(tones.get(r.tone, t.ink)))
                if j == 2:
                    cell.setTextAlignment(
                        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                    )
                self.table.setItem(i, j, cell)
        for n in range(len(self.COLUMNS)):
            if n != 3:
                self.table.resizeColumnToContents(n)
        self.table.setUpdatesEnabled(True)
        info = [] if rows else [tr(lang, "gui.history.empty")]
        if history.skipped:
            info.append(tr(lang, "history_skipped", n=history.skipped))
        self.info.setText("\n".join(info))
        self.info.setVisible(bool(info))
        self.storage_sense.setText(storage_sense_line(ss, lang))

    def show_error(self, text: str) -> None:
        self.table.setRowCount(0)
        self.info.setText(text)
        self.info.show()


# --- diagnostics and about ---------------------------------------------------------------------


def qt_notice(lang: str) -> str:
    """ "Uses Qt x via PySide6 y under the LGPL-3.0" (versions read at run time)."""
    import PySide6
    from PySide6 import QtCore

    return tr(lang, "gui.about.qt", qt=QtCore.qVersion(), pyside=PySide6.__version__)


class AboutPage(QWidget):
    def __init__(self, win: MainWindow) -> None:
        super().__init__()
        self.setObjectName("page")
        self.win = win
        lang = win.lang
        outer = _vbox(self)
        content = QWidget()
        col = _vbox(content, (32, 32, 32, 24), 20)
        head, self.title, self.sub = _header()
        self.title.setText(tr(lang, "gui.about.title"))
        self.sub.setText(tr(lang, "gui.about.subtitle"))
        col.addLayout(head)
        about = _frame("section")
        about.setMaximumWidth(860)
        ac = _vbox(about, (0, 14, 0, 0), 8)
        ac.addWidget(plain(tr(lang, "gui.about.version", version=__version__), "strong"))
        ac.addWidget(plain(qt_notice(lang), "secondary"))
        links = _hbox(spacing=8)
        self.doc_buttons: dict[str, QPushButton] = {}
        for name, key in (
            ("notices", "gui.about.notices"),
            ("lgpl", "gui.about.lgpl"),
            ("license", "gui.about.license"),
        ):
            button = _button(tr(lang, key), "small")
            button.clicked.connect(lambda _=False, n=name: win.open_document(n))
            links.addWidget(button)
            self.doc_buttons[name] = button
        links.addStretch(1)
        ac.addLayout(links)
        col.addWidget(about)
        run = _hbox(spacing=16)
        self.run_button = _button(tr(lang, "gui.about.run"), "primary", win.run_diagnostics)
        run.addWidget(self.run_button)
        self.summary = plain(tr(lang, "gui.about.hint"), "secondary")
        run.addWidget(self.summary, 1)
        col.addLayout(run)
        self.sections_box = _vbox(spacing=16)
        col.addLayout(self.sections_box)
        col.addStretch(1)
        outer.addWidget(_scroll(content))
        self.section_titles: list[QLabel] = []
        self.status_chips: list[wd.ToneChip] = []

    def running(self) -> None:
        self.summary.setText(tr(self.win.lang, "gui.about.running"))
        self.run_button.setEnabled(False)

    def show_report(self, report: Any) -> None:
        lang = self.win.lang
        _clear(self.sections_box)
        self.section_titles = []
        self.status_chips = []
        for title, checks in diagnostics_rows(report, lang):
            card = _frame("section")
            card.setMaximumWidth(860)
            cc = _vbox(card, (0, 14, 0, 6), 12)
            label = wd.section(title)
            self.section_titles.append(label)
            cc.addWidget(label)
            for c in checks:
                row = _hbox(spacing=14)
                chip = wd.ToneChip(c.status, c.tone)
                self.status_chips.append(chip)
                row.addWidget(chip, 0, Qt.AlignmentFlag.AlignTop)
                text = _vbox(spacing=2)
                name = plain(c.title, "strong")
                text.addWidget(name)
                if c.value:
                    text.addWidget(plain(c.value, "secondary"))
                if c.hint:
                    text.addWidget(plain(c.hint, "meta"))
                row.addLayout(text, 1)
                cc.addLayout(row)
            self.sections_box.addWidget(card)
        self.summary.setText(diagnostics_summary(report, lang))
        self.run_button.setEnabled(True)

    def show_error(self, text: str) -> None:
        self.summary.setText(text)
        self.run_button.setEnabled(True)


# --- the window --------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ScanRunResult:
    """What a scan run task returns."""

    data: SpaceData | None
    """The space view of the scans that finished (None when none did or on cancel)."""
    cancelled: bool = False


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
        theme: str | None = None,
        open_async: bool | None = None,
        ai: AIService | None = None,
        ai_runner: TaskRunner | None = None,
    ) -> None:
        """``open_async``: run ``opener`` on a short-lived thread (default: for the real
        Explorer call on Windows, which can take seconds; never for a test opener).
        ``ai``: the AI service (default: the backend's ``ai_service()``, else one that keeps
        everything in memory); ``ai_runner``: where AI work runs (default: daemon threads,
        :class:`~.tasks.DaemonRunner`)."""
        super().__init__()
        self.backend = backend
        platform = QGuiApplication.platformName()
        self.shutdown_block = (
            shutdown_block if shutdown_block is not None else ShutdownBlock.load(platform)
        )
        self.move_mutex = move_mutex if move_mutex is not None else MoveMutex.load(platform)
        self.lang = backend.lang
        self.runner: TaskRunner = runner if runner is not None else ThreadRunner(self)
        factory = getattr(backend, "ai_service", None)
        self.ai_service: AIService = (
            ai if ai is not None else (factory() if callable(factory) else NullAIService())
        )
        self.ai_runner: TaskRunner = ai_runner if ai_runner is not None else DaemonRunner(self)
        self.ai = AIController(self, self.ai_service, self.ai_runner)
        self.opener = opener
        self.url_opener = url_opener
        self.open_async = (
            open_async
            if open_async is not None
            else opener is open_in_file_manager and sys.platform == "win32"
        )
        self._opening = False
        self._open_relay = _OpenRelay(self)
        self._open_relay.done.connect(self._open_done)
        self._busy_note = False
        """A "please wait" message box is open (a second one is never stacked)."""
        self.closing = False
        """Set once the user asked to close: queued results no longer change the UI."""
        self.status = backend.clean_status()
        self.busy: str | None = None
        self.results_model: ResultsModel | None = None
        self.scan_view: ScanRunView | None = None
        self.scanned: SpaceData | None = None
        self.execution: ExecutionView | None = None
        self.last_report: MoveReport | None = None
        self.inside_stack: list[tuple[str, str]] = []
        self.moved_ids: set[str] = set()
        """``SpaceItem.id`` of everything moved in this session: never offered again, also
        when the same results are opened again ("open the last results")."""
        self._inside_gen = 0
        self._cancel: threading.Event | None = None
        self._theme_override = theme if theme is not None else os.environ.get("WHEREISMYGB_THEME")
        self.theme_name = "light"
        self.setWindowTitle("WhereIsMyGB")
        self.setMinimumSize(QSize(900, 620))
        lang = self.lang
        self.nav = wd.NavRail(
            [
                ("drives", "drive", tr(lang, "gui.nav.drives")),
                ("results", "list", tr(lang, "gui.nav.results")),
                ("history", "history", tr(lang, "gui.nav.history")),
                ("settings", "settings", tr(lang, "gui.nav.settings")),
                ("about", "about", tr(lang, "gui.nav.about")),
            ],
            tr(lang, "gui.nav.trust"),
        )
        self.nav.buttons["drives"].clicked.connect(lambda _=False: self.show_drives())
        self.nav.buttons["results"].clicked.connect(lambda _=False: self.show_results_page())
        self.nav.buttons["history"].clicked.connect(lambda _=False: self.show_history())
        self.nav.buttons["settings"].clicked.connect(lambda _=False: self.show_settings())
        self.nav.buttons["about"].clicked.connect(lambda _=False: self.show_about())
        self.stack = QStackedWidget()
        self.stack.setObjectName("stack")
        self.drives = DrivesPage(self)
        self.scanning = ScanPage(self)
        self.results = ResultsPage(self)
        self.executing = ExecutePage(self)
        self.history_page = HistoryPage(self)
        self.settings_page = SettingsPage(self)
        self.about = AboutPage(self)
        for page in (
            self.drives,
            self.scanning,
            self.results,
            self.executing,
            self.history_page,
            self.settings_page,
            self.about,
        ):
            self.stack.addWidget(page)
        central = QWidget()
        central.setObjectName("content")
        row = _hbox(central)
        row.addWidget(self.nav)
        row.addWidget(self.stack, 1)
        self.setCentralWidget(central)
        self.resize(QSize(1280, 820))
        self.apply_theme()
        self._hints: QStyleHints | None = QGuiApplication.styleHints()
        if self._hints is not None:
            self._hints.colorSchemeChanged.connect(self._scheme_changed)
        self.show_drives()

    def _scheme_changed(self, _scheme: object) -> None:
        if not self.closing:
            self.apply_theme()

    def _stop_following_scheme(self) -> None:
        """Disconnect from the application-wide colour-scheme signal (on close)."""
        hints, self._hints = self._hints, None
        if hints is not None:
            with contextlib.suppress(RuntimeError, TypeError):
                hints.colorSchemeChanged.disconnect(self._scheme_changed)

    # -- theme ---------------------------------------------------------------------------

    def system_dark(self) -> bool | None:
        hints = QGuiApplication.styleHints()
        scheme = hints.colorScheme() if hints is not None else Qt.ColorScheme.Unknown
        if scheme == Qt.ColorScheme.Unknown:
            return None
        return scheme == Qt.ColorScheme.Dark

    def apply_theme(self, name: str | None = None) -> None:
        """Paint with ``name`` (``light`` / ``dark``), or follow Windows (``WHEREISMYGB_THEME``
        overrides it). Called again when the Windows setting changes."""
        if name is None:
            name = th.scheme_name(self.system_dark(), self._theme_override)
        self.theme_name = name
        app = QApplication.instance()
        if isinstance(app, QApplication):
            wd.apply_theme(app, name)
        if self.stack.currentWidget() is self.results:
            self.results.refresh(detail=True)  # button icons carry colours
        self.results.ai_strip.restyle()
        self.settings_page.restyle()

    # -- hooks tests replace ---------------------------------------------------------------

    def message_box(self, level: str, text: str) -> QMessageBox:
        """A plain-text message box (``info``, ``warning`` or ``error``)."""
        icons = {
            "info": QMessageBox.Icon.Information,
            "warning": QMessageBox.Icon.Warning,
        }
        box = QMessageBox(self)
        box.setIcon(icons.get(level, QMessageBox.Icon.Critical))
        box.setWindowTitle("WhereIsMyGB")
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

    def ask_model_download(self, content: ModelConsentContent) -> bool:
        """The consent before the AI model download (Cancel is the default)."""
        dialog = ModelConsentDialog(content, self._open_url, self)
        return dialog.exec() == QDialog.DialogCode.Accepted

    def ask_ai_consent(self, content: CloudConsentContent) -> bool:
        """The consent before the first request to a non-bundled AI endpoint (Cancel is
        the default); False while closing."""
        if self.closing:
            return False
        dialog = CloudConsentDialog(content, self)
        return dialog.exec() == QDialog.DialogCode.Accepted

    def pick_folder(self, title: str) -> str | None:
        """A folder chosen in the native folder dialog, or None."""
        from PySide6.QtWidgets import QFileDialog

        start = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")  # noqa: PTH111
        path = QFileDialog.getExistingDirectory(self, title, start)
        return os.path.normpath(path) if path else None

    def open_path(self, path: str) -> None:
        """Show ``path`` in Explorer. The shell call can block for seconds (Explorer busy,
        a slow disk), so it never runs on the UI thread: one call at a time on its own
        thread, and clicks while it runs are ignored (no pile of Explorer windows)."""
        if not self.open_async:
            try:
                self.opener(path)
            except OSError as exc:
                self.notify("warning", error_text(exc, self.lang))
            return
        if self._opening:
            return
        self._opening = True
        opener, relay = self.opener, self._open_relay

        def work() -> None:
            error: OSError | None = None
            try:
                opener(path)
            except OSError as exc:
                error = exc
            with contextlib.suppress(RuntimeError):  # the window is gone: nothing to tell
                relay.done.emit(error)

        threading.Thread(target=work, name="whereismygb-open", daemon=True).start()

    def _open_done(self, error: object) -> None:
        self._opening = False
        if isinstance(error, OSError):
            self.notify("warning", error_text(error, self.lang))

    def _open_url(self, url: str) -> None:
        """Open a web page (the model page of the download consent) in the browser."""
        self.url_opener(QUrl(url))

    def open_document(self, name: str) -> None:
        """Open a bundled licence document (installed app) or its tag-pinned URL."""
        where = document_location(name)
        url = QUrl(where) if where.startswith("https://") else QUrl.fromLocalFile(where)
        self.url_opener(url)

    def _refuse_busy(self) -> bool:
        """True (and a message) when another task is running."""
        if self.busy is None:
            return False
        if not self._busy_note:  # rapid clicks: one message, never a stack of them
            self._busy_note = True
            try:
                self.notify("info", tr(self.lang, "gui.busy"))
            finally:
                self._busy_note = False
        return True

    # -- navigation ----------------------------------------------------------------------

    def _show(self, page: QWidget, nav: str | None) -> None:
        self.stack.setCurrentWidget(page)
        self.nav.set_current(nav)
        self._sync_nav()
        if page is self.settings_page:
            self.settings_page.refresh()
        self.ai.page_changed(page is self.results)

    def _sync_nav(self) -> None:
        locked = self.busy in LOCKING_TASKS
        for key, b in self.nav.buttons.items():
            enabled = not locked
            if key == "results":
                enabled = enabled and self.results_model is not None
            b.setEnabled(enabled)

    def _set_busy(self, busy: str | None) -> None:
        self.busy = busy
        self._sync_nav()
        if self.results.model is not None:
            self.results._sync(())  # only the Move button depends on it

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802 - Qt override
        super().resizeEvent(event)
        self.nav.set_compact(self.width() < COMPACT_BELOW)
        self.results.detail_panel.setFixedWidth(320 if self.width() < 1200 else 360)

    def show_drives(self) -> None:
        """The home page; the drive list is read again (on a task thread)."""
        if self.busy in ("scan", "execute"):
            return
        self.status = self.backend.clean_status()
        self.drives.show_banners()
        self._show(self.drives, "drives")
        self.refresh_drives()

    def refresh_drives(self) -> None:
        if self.busy is not None:
            return
        keep = {c.root for c in self.drives.selected()} if self.drives.cards else None
        self._set_busy("drives")
        self.drives.loading()
        backend = self.backend

        def task(_progress: Progress) -> list[DriveChoice]:
            return backend.drives()

        def done(choices: list[DriveChoice]) -> None:
            self._set_busy(None)
            if not self.closing:
                self.drives.show_cards(drive_cards(choices, self.lang), keep)

        def failed(exc: BaseException) -> None:
            self._set_busy(None)
            if not self.closing:
                self.drives.show_error(error_text(exc, self.lang))

        self.runner.run(task, done=done, failed=failed)

    def show_results_page(self) -> None:
        if self.results_model is not None and self.busy not in ("scan", "execute"):
            self._show(self.results, "results")

    def show_settings(self) -> None:
        if self.busy in ("scan", "execute"):
            return
        self._show(self.settings_page, "settings")

    def browse_folder(self) -> None:
        from PySide6.QtWidgets import QFileDialog

        start = os.environ.get("USERPROFILE") or os.path.expanduser("~")  # noqa: PTH111
        path = QFileDialog.getExistingDirectory(
            self, tr(self.lang, "gui.drives.browse_title"), start
        )
        if path:
            self.scan_folder(os.path.normpath(path))

    # -- scanning ------------------------------------------------------------------------

    def start_drive_scan(self, roots: Sequence[str] | None = None) -> None:
        """Scan the selected drives (or ``roots``) one after another."""
        chosen = self.drives.selected()
        if roots is not None:
            chosen = [c for c in self.drives.models if c.root in roots and c.scannable]
        if not chosen:
            return
        self._run_scans(scan_targets(chosen))

    def scan_folder(self, root: str) -> None:
        """ "Scan a folder" (suggestions menu or the folder picker), after the same
        location checks as before: network, mapped and sync folders are refused."""
        if self._refuse_busy():
            return
        problem = self.backend.check_location(root)
        if problem is not None:
            self.notify("warning", tr(self.lang, f"gui.err.{problem}"))
            return
        self._run_scans([folder_target(root)])

    def _run_scans(self, targets: list[ScanTarget]) -> None:
        if self._refuse_busy():
            return
        cancel = threading.Event()
        self._cancel = cancel
        view = ScanRunView(self.lang, targets)
        self.scan_view = view
        self.scanned = None
        self._set_busy("scan")
        self.scanning.start(view)
        self._show(self.scanning, "drives")
        backend, lang = self.backend, self.lang

        def task(progress: Progress) -> ScanRunResult:
            outcomes: list[ScanOutcome] = []

            def stopped(i: int) -> ScanRunResult:
                progress(("cancelled", i))
                data = backend.load_space([o.scan.scan_uid for o in outcomes]) if outcomes else None
                notes = _with_scan_notes(data, outcomes, lang) if data is not None else None
                return ScanRunResult(notes, cancelled=True)

            for i, t in enumerate(targets):
                if cancel.is_set():
                    return stopped(i)
                progress(("begin", i))
                try:
                    outcome = backend.scan(
                        t.root,
                        progress=_tagged(progress, "progress", i),
                        cancel=cancel,
                        on_phase=_tagged(progress, "phase", i),
                    )
                except WhereIsMyGBError as exc:
                    if exc.code == "cancelled":
                        return stopped(i)
                    progress(("failed", i, exc))
                    continue
                except Exception as exc:
                    progress(("failed", i, exc))
                    continue
                outcomes.append(outcome)
                progress(("done", i, outcome.scan.scan_uid))
            if not outcomes:
                return ScanRunResult(None)
            data = backend.load_space([o.scan.scan_uid for o in outcomes])
            return ScanRunResult(_with_scan_notes(data, outcomes, lang))

        self.runner.run(
            task, done=self._scan_done, failed=self._scan_failed, progress=self._scan_progress
        )

    def _scan_progress(self, value: object) -> None:
        view = self.scan_view
        if view is None or not isinstance(value, tuple) or self.closing:
            return
        kind, i = value[0], value[1]
        if kind == "begin":
            view.begin(i)
        elif kind == "progress" and isinstance(value[2], ScanProgress):
            view.update(i, value[2])
        elif kind == "phase":
            view.phase(i, str(value[2]))
        elif kind == "done":
            view.done(i, str(value[2]))
        elif kind == "failed":
            exc = value[2]
            view.fail(i, error_text(exc, self.lang) if isinstance(exc, BaseException) else str(exc))
        elif kind == "cancelled":
            view.cancel_from(i)
        self.scanning.refresh()

    def cancel_scan(self) -> None:
        if self._cancel is not None:
            self._cancel.set()
            self.scanning.cancel.setEnabled(False)
            self.scanning.cancel.setText(tr(self.lang, "gui.scan.cancelling"))

    def _scan_done(self, result: ScanRunResult) -> None:
        self._set_busy(None)
        self._cancel = None
        view = self.scan_view
        if self.closing or view is None:
            return
        view.finished = True
        if result.cancelled and not view.failures:
            self.show_drives()
            self.notify("info", tr(self.lang, "gui.scan.cancelled"))
            return
        self.scanned = result.data
        if result.cancelled:  # a drive failed before the cancel: keep its reason on screen
            self.scanning.refresh()
            self.notify("info", tr(self.lang, "gui.scan.cancelled"))
            return
        if not view.failures and result.data is not None:
            self.show_results(result.data)
            return
        self.scanning.refresh()

    def _scan_failed(self, exc: BaseException) -> None:
        self._set_busy(None)
        self._cancel = None
        if self.closing:
            return
        self.show_drives()
        self.notify("error", tr(self.lang, "gui.error.scan", message=error_text(exc, self.lang)))

    def open_scanned(self) -> None:
        """ "Show what was scanned" after a run in which some drives failed."""
        if self.scanned is not None:
            self.show_results(self.scanned)

    # -- results -------------------------------------------------------------------------

    def open_last_results(self) -> None:
        """The results of the drives' current scans (from an earlier session)."""
        uids = self.drives.last_scans()
        if not uids or self._refuse_busy():
            return
        self._set_busy("load")
        backend = self.backend

        def task(_progress: Progress) -> SpaceData:
            return backend.load_space(uids)

        def done(data: SpaceData) -> None:
            self._set_busy(None)
            if not self.closing:
                self.show_results(data)

        def failed(exc: BaseException) -> None:
            self._set_busy(None)
            self.notify(
                "error", tr(self.lang, "gui.error.results", message=error_text(exc, self.lang))
            )

        self.runner.run(task, done=done, failed=failed)

    def show_results(self, data: SpaceData) -> None:
        self.status = self.backend.clean_status()
        self.results_model = ResultsModel(data, self.lang, self.status, moved=self.moved_ids)
        self.ai.results_changed(self.results_model)
        self.results.show_model(self.results_model)
        self._show(self.results, "results")

    def show_inside(self, scan_uid: str, path: str) -> None:
        """ "What's inside": the biggest folders and files of a folder (one level)."""
        self._load_inside([(scan_uid, path)])

    def inside_down(self, path: str) -> None:
        if self.inside_stack:
            self._load_inside([*self.inside_stack, (self.inside_stack[0][0], path)])

    def inside_up(self) -> None:
        if len(self.inside_stack) > 1:
            self._load_inside(self.inside_stack[:-1])

    def reset_inside(self) -> None:
        """Forget the drill-down (another row became current); a load still running is
        dropped when it arrives."""
        self.inside_stack = []
        self._inside_gen += 1

    def _load_inside(self, stack: list[tuple[str, str]]) -> None:
        """Load the folder at the top of ``stack``; the stack is only adopted when the
        load succeeds for the row that is still current. Clicks while a drill-down is
        loading are ignored."""
        model = self.results_model
        if model is None or not stack or self.busy == "inside" or self._refuse_busy():
            return
        uid, path = stack[-1]
        key = self.results.current_key()
        self._inside_gen += 1
        gen = self._inside_gen
        self._set_busy("inside")
        backend = self.backend
        view = model.view

        def task(_progress: Progress) -> Inside | None:
            return backend.inside(uid, path, view)

        def done(inside: Inside | None) -> None:
            self._set_busy(None)
            if self.closing or gen != self._inside_gen or self.results.current_key() != key:
                return  # another row (or another drill-down) since: drop it
            self.inside_stack = list(stack)
            self.results.detail.show_inside(model.inside_view(inside), len(stack) - 1)

        def failed(exc: BaseException) -> None:
            self._set_busy(None)
            self.notify(
                "error", tr(self.lang, "gui.error.results", message=error_text(exc, self.lang))
            )

        self.runner.run(task, done=done, failed=failed)

    # -- moving --------------------------------------------------------------------------

    def request_move(self) -> None:
        """Move button: re-check the scan age, then read the Recycle Bin capacity and the
        Storage Sense setting on a task thread ("prepare": nav and Move are locked) and
        open the confirmation when they arrive."""
        model = self.results_model
        if model is None or self.busy is not None:
            return
        if not model.can_clean:  # e.g. the results have just passed 24 hours
            self.results._sync()
            return
        confirmed = model.confirmed()
        if not confirmed:
            return
        pool = model.selected_pool()
        titles, sizes = model.titles(), model.freed_sizes()
        self._set_busy("prepare")
        backend = self.backend

        def task(_progress: Progress) -> tuple[list[VolumePlan], int | None]:
            return backend.capacity(pool), backend.recoverable_days()

        def done(found: tuple[list[VolumePlan], int | None]) -> None:
            self._set_busy(None)
            if self.closing or self.results_model is not model:
                return
            volumes, days = found
            if not self.ask_confirm(model.confirm(volumes, days)):
                return
            self.start_move(confirmed, titles, sizes)

        def failed(exc: BaseException) -> None:
            self._set_busy(None)
            self.notify(
                "error", tr(self.lang, "gui.error.execute", message=error_text(exc, self.lang))
            )

        self.runner.run(task, done=done, failed=failed)

    def start_move(
        self,
        confirmed: list[Confirmed],
        titles: dict[str, str] | None = None,
        sizes: dict[str, int] | None = None,
    ) -> None:
        """Move the confirmed items; the backend plans each scan again under the lock and
        checks that every executed item is the confirmed one."""
        self._set_busy("execute")
        self._guard_move()
        view = ExecutionView(
            self.lang, total=len(confirmed), titles=dict(titles or {}), sizes=dict(sizes or {})
        )
        self.execution = view
        self.executing.start(view)
        self._show(self.executing, None)
        backend = self.backend

        def task(progress: Progress) -> MoveReport:
            return backend.execute(confirmed, lambda r: progress(r), lambda e: progress(e))

        self.runner.run(
            task, done=self._move_done, failed=self._move_failed, progress=self._move_progress
        )

    def _move_progress(self, value: object) -> None:
        view = self.execution
        if view is None:
            return
        if isinstance(value, ItemResult):
            self.executing.add(view.add(value))
        elif isinstance(value, Excluded):
            self.executing.add(view.add_excluded(value))

    def _move_done(self, report: MoveReport) -> None:
        self._set_busy(None)
        self._unguard_move()
        self.last_report = report
        error = (
            tr(self.lang, "gui.error.execute", message=error_text(report.error, self.lang))
            if report.error is not None
            else None
        )
        self.executing.finish(report, error)
        self._forget_moved()

    def _move_failed(self, exc: BaseException) -> None:
        self._set_busy(None)
        self._unguard_move()
        self.executing.finish(
            None, tr(self.lang, "gui.error.execute", message=error_text(exc, self.lang))
        )
        self._forget_moved()

    def _forget_moved(self) -> None:
        """Items just moved can no longer be checked in the results."""
        model, view = self.results_model, self.execution
        if view is None:
            return
        if model is None:
            self.moved_ids |= {
                f"{r.item.scan_uid}:{r.item.target.finding.id}" for r in view.recycled
            }
            return
        moved = {f"{r.item.scan_uid}:{r.item.target.finding.id}" for r in view.recycled}
        self.moved_ids |= moved
        model.mark_moved(moved)
        self.results.refresh(detail=True)

    # -- history and diagnostics -----------------------------------------------------------

    def show_history(self) -> None:
        if self.busy in ("scan", "execute"):
            return
        self._show(self.history_page, "history")
        if self.busy is not None:  # e.g. the doctor's lock probe must not race a move
            self.history_page.show_error(tr(self.lang, "gui.busy"))
            return
        self._set_busy("history")
        backend = self.backend

        def task(_progress: Progress) -> tuple[Any, Any]:
            return backend.history(), backend.storage_sense()

        self.runner.run(task, done=self._history_done, failed=self._history_failed)

    def _history_done(self, payload: tuple[Any, Any]) -> None:
        self._set_busy(None)
        if not self.closing:
            self.history_page.show_history(payload)

    def _history_failed(self, exc: BaseException) -> None:
        self._set_busy(None)
        if not self.closing:
            self.history_page.show_error(
                tr(self.lang, "gui.error.history", message=error_text(exc, self.lang))
            )

    def show_about(self) -> None:
        if self.busy in ("scan", "execute"):
            return
        self._show(self.about, "about")

    def run_diagnostics(self) -> None:
        if self.busy is not None:
            self.about.show_error(tr(self.lang, "gui.busy"))
            return
        self._set_busy("diagnostics")
        backend = self.backend
        self.about.running()

        def task(_progress: Progress) -> Any:
            return backend.diagnostics()

        self.runner.run(task, done=self._diagnostics_done, failed=self._diagnostics_failed)

    def _diagnostics_done(self, report: Any) -> None:
        self._set_busy(None)
        if not self.closing:
            self.about.show_report(report)

    def _diagnostics_failed(self, exc: BaseException) -> None:
        self._set_busy(None)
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
        self._stop_ai()
        while self.runner.busy:
            self.runner.wait(self.FINISH_STEP_MS)
            process_events()
        self._unguard_move()

    #: How long closing waits for a task before the window hides and waits in the background.
    CLOSE_WAIT_MS = 3_000

    def _stop_ai(self) -> None:
        """Closing: the AI run and a model download are cancelled and never waited for
        (daemon threads); the local engine is stopped with a short, bounded wait."""
        self.settings_page.cancel_download()
        self.ai.shutdown()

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
        self._stop_ai()
        if self.runner.busy and not self.runner.wait(self.CLOSE_WAIT_MS):
            event.ignore()
            self.hide()
            self.runner.when_idle(self._close_when_idle)
            return
        self._stop_following_scheme()
        event.accept()


class _OpenRelay(QObject):
    """Brings the result of :meth:`MainWindow.open_path`'s thread to the UI thread."""

    done = Signal(object)


def _tagged(progress: Progress, kind: str, index: int) -> Callable[[Any], None]:
    """A progress callback that reports ``(kind, index, value)``."""
    return lambda value: progress((kind, index, value))


def _with_scan_notes(data: SpaceData, outcomes: Sequence[ScanOutcome], lang: str) -> SpaceData:
    """Attach the scans' warnings in ``lang`` (pre-flight notices, the data folder inside
    a sync folder), each once."""
    warnings: list[str] = []
    for outcome in outcomes:
        warnings.extend(warning_text(n.code, n.message, lang) for n in outcome.preflight.warnings)
    try:
        extra = appdirs.sync_root_warning(appdirs.resolve_dirs())
    except WhereIsMyGBError:
        extra = None
    if extra:
        warnings.append(warning_text("data_in_sync_root", extra, lang))
    return dataclasses.replace(data, warnings=tuple(dict.fromkeys(warnings)))
