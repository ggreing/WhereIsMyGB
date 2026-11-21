"""Qt smoke tests of the GUI with ``QT_QPA_PLATFORM=offscreen`` (DESIGN §10.5).

The window runs over ``fixtures.gui.FakeBackend``: no drive is listed, nothing is scanned,
no Recycle Bin, no registry. Tasks run inline (``InlineRunner``) except in the few tests
of the real ``QThread`` runner (delivery, ``wait``, closing, ``finish_tasks``). Modal
dialogs are replaced through the window's ``notify`` / ``ask_confirm`` hooks, so nothing
ever blocks. The end of the session is tested by calling the native event filter with
real ``MSG`` layouts (and one message posted to this thread's own queue), with a recording
``ShutdownBlock`` and ``MoveMutex`` (no block reason or mutex is created). Every page is
also painted (``grab``) in both themes. Skipped where PySide6 (or its Qt libraries)
cannot be imported.
"""

from __future__ import annotations

import dataclasses
import os
import sys
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

from PySide6.QtCore import (  # noqa: E402
    QAbstractNativeEventFilter,
    QByteArray,
    QCoreApplication,
    QPoint,
    QRectF,
    Qt,
)
from PySide6.QtGui import QFontMetrics, QGuiApplication  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

from fixtures.gui import (  # noqa: E402
    BIG_GROUPS,
    UID_C,
    UID_D,
    FakeBackend,
    big_space_data,
    drive_choices,
    space_data,
)
from whereismygb.core.errors import LockBusyError, WhereIsMyGBError  # noqa: E402
from whereismygb.gui import app as gui_app  # noqa: E402
from whereismygb.gui import theme  # noqa: E402
from whereismygb.gui import widgets as wd  # noqa: E402
from whereismygb.gui.backend import CleanStatus, Suggestion  # noqa: E402
from whereismygb.gui.presenter import (  # noqa: E402
    ConfirmContent,
    folder_target,
    scan_targets,
)
from whereismygb.gui.shutdown import (  # noqa: E402
    MOVE_MUTEX_NAME,
    MoveMutex,
    ShutdownBlock,
)
from whereismygb.gui.tasks import InlineRunner, ThreadRunner  # noqa: E402
from whereismygb.gui.window import ConfirmDialog, MainWindow, error_text  # noqa: E402
from whereismygb.trash.model import ItemResult, Outcome, Reason  # noqa: E402
from whereismygb.trash.service import CleanRefusedError, Excluded  # noqa: E402


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    return gui_app.create_app([])


@pytest.fixture
def win(qapp: QApplication) -> Iterator[MainWindow]:
    w = make_window(FakeBackend())
    yield w
    w.busy = None
    w.close()
    w.deleteLater()
    QCoreApplication.processEvents()


def make_window(backend: FakeBackend, **kw: Any) -> MainWindow:
    w = MainWindow(
        backend,
        runner=InlineRunner(),
        opener=kw.pop("opener", lambda p: None),
        theme=kw.pop("theme", "light"),
        **kw,
    )
    w.messages = []  # type: ignore[attr-defined]
    w.notify = lambda level, text: w.messages.append((level, text))  # type: ignore[attr-defined,method-assign]
    return w


def pump(cond: Callable[[], bool], timeout: float = 10.0) -> bool:
    end = time.monotonic() + timeout
    while not cond() and time.monotonic() < end:
        QCoreApplication.processEvents()
        time.sleep(0.005)
    return cond()


def settle(w: MainWindow) -> None:
    """Wait for the start-up drive list of a window with the real ``ThreadRunner``."""
    assert pump(lambda: w.busy is None and not w.runner.busy)


def labels(widget: Any) -> list[str]:
    return [label.text() for label in widget.findChildren(QLabel)]


def results_window(backend: FakeBackend | None = None, **kw: Any) -> MainWindow:
    w = make_window(backend or FakeBackend(), **kw)
    w.show_results(w.backend.load_space([UID_C, UID_D]))  # type: ignore[attr-defined]
    return w


# --- shell and drives page ---------------------------------------------------------------------


def test_window_basics(win: MainWindow, qapp: QApplication) -> None:
    assert win.windowTitle() == "WhereIsMyGB"
    assert win.stack.currentWidget() is win.drives
    assert list(win.nav.buttons) == ["drives", "results", "history", "settings", "about"]
    assert win.nav.buttons["drives"].isChecked()
    assert not win.nav.buttons["results"].isEnabled()  # no results yet
    page = win.drives
    assert list(page.cards) == ["C:\\", "D:\\", "E:\\", "Z:\\"]
    assert page.cards["C:\\"].checked and not page.cards["D:\\"].checked
    assert page.start_button.text() == "Scan 1 drive" and page.start_button.isEnabled()
    assert not page.last_button.isVisible()
    # Fusion, wrapped by Qt's style-sheet style once the theme's style sheet is set
    assert qapp.style().metaObject().className() in ("QFusionStyle", "QStyleSheetStyle")
    assert qapp.style().name().casefold() in ("fusion", "")
    assert not qapp.windowIcon().isNull()
    assert "Malgun Gothic" in qapp.font().families()
    assert "OneDrive" in page.hint.text()


def test_drive_cards_toggle_and_disabled_cards(win: MainWindow) -> None:
    page = win.drives
    d, e = page.cards["D:\\"], page.cards["E:\\"]
    QTest.mouseClick(d, Qt.MouseButton.LeftButton)
    assert d.checked and page.start_button.text() == "Scan 2 drives"
    e.set_checked(True)
    QTest.mouseClick(e, Qt.MouseButton.LeftButton)
    assert not e.checked  # exFAT: shown with its reason, never checkable
    assert e.focusPolicy() == Qt.FocusPolicy.NoFocus and "exFAT" in e.toolTip()
    d.setFocus()
    QTest.keyClick(d, Qt.Key.Key_Space)
    assert not d.checked
    page.cards["C:\\"].set_checked(False)
    assert not page.start_button.isEnabled()
    assert page.start_button.text() == "Choose a drive to scan"
    assert "free" in page.cards["C:\\"].accessibleName()


def test_drives_are_read_on_a_task_and_errors_are_shown(qapp: QApplication) -> None:
    backend = FakeBackend(fail_drives=OSError(5, "Access is denied"))
    w = make_window(backend)
    assert backend.calls == ["drives"]
    assert "Access is denied" in w.drives.status.text() and w.drives.cards == {}
    backend.fail_drives = None
    backend.choices = []
    w.refresh_drives()
    assert "Scan a folder instead" in w.drives.status.text()
    w.close()


def test_a_whole_run_scans_drive_after_drive(win: MainWindow) -> None:
    backend: FakeBackend = win.backend  # type: ignore[assignment]
    win.drives.cards["D:\\"].set_checked(True)
    win.drives.start_button.click()
    assert backend.scans == ["C:\\", "D:\\"]
    assert backend.loaded == [[UID_C, UID_D]]
    assert win.stack.currentWidget() is win.results
    assert win.nav.buttons["results"].isEnabled() and win.nav.buttons["results"].isChecked()
    view = win.scan_view
    assert view is not None and [s.value for s in view.states] == ["done", "done"]


def test_failed_drive_keeps_the_scan_page_with_the_reason(qapp: QApplication) -> None:
    backend = FakeBackend(fail_scan={"D:\\": LockBusyError("busy", code="lock_busy")})
    w = make_window(backend)
    w.drives.cards["D:\\"].set_checked(True)
    w.start_drive_scan()
    assert w.stack.currentWidget() is w.scanning
    page = w.scanning
    assert page.title.text() == "Some scans failed"
    assert "Another WhereIsMyGB" in page.cards[1].error.text()
    assert page.results_button.isVisibleTo(page) and page.back_button.isVisibleTo(page)
    assert not page.cancel.isVisibleTo(page)
    page.results_button.click()
    assert w.stack.currentWidget() is w.results
    page.back_button.click()
    assert w.stack.currentWidget() is w.drives
    # every drive failing: no results to show
    backend.fail_scan["C:\\"] = OSError(28, "There is not enough space on the disk")
    w.start_drive_scan(["C:\\", "D:\\"])
    assert not w.scanning.results_button.isVisibleTo(w.scanning)
    assert "not enough space" in w.scanning.cards[0].error.text()
    w.close()


def test_cancelled_scan_returns_to_the_drives(qapp: QApplication) -> None:
    backend = FakeBackend(fail_scan={"C:\\": WhereIsMyGBError("stopped", code="cancelled")})
    w = make_window(backend)
    w.drives.cards["D:\\"].set_checked(True)
    w.start_drive_scan()
    assert w.stack.currentWidget() is w.drives and backend.scans == ["C:\\"]  # D: not started
    assert w.messages[-1] == (  # type: ignore[attr-defined]
        "info",
        "The scan was cancelled. The drive that was being scanned was not saved.",
    )


def test_scan_error_after_cancel_is_still_an_error(qapp: QApplication) -> None:
    @dataclasses.dataclass
    class CancelThenFail(FakeBackend):
        error: BaseException = dataclasses.field(
            default_factory=lambda: OSError(28, "There is not enough space on the disk")
        )

        def scan(self, root: str, **kw: Any) -> Any:
            kw["cancel"].set()  # the user pressed Cancel...
            raise self.error  # ...but the scan ended with a real error

    w = make_window(CancelThenFail())
    w.start_drive_scan(["C:\\"])
    assert w.stack.currentWidget() is w.scanning
    assert "not enough space" in w.scanning.cards[0].error.text()
    w.backend.error = WhereIsMyGBError("stopped", code="cancelled")  # type: ignore[attr-defined]
    w.start_drive_scan(["C:\\"])
    assert w.messages[-1][0] == "info"  # type: ignore[attr-defined]
    w.close()


def test_load_failure_after_the_scans_is_an_error(qapp: QApplication) -> None:
    class Broken(FakeBackend):
        def load_space(self, scan_uids: Any) -> Any:
            raise WhereIsMyGBError("no scan", code="no_scan")

    w = make_window(Broken())
    w.start_drive_scan(["C:\\"])
    assert w.stack.currentWidget() is w.drives
    assert w.messages[-1] == (
        "error",
        "The scan could not run: There is no scan yet. Scan a drive first.",
    )  # type: ignore[attr-defined]
    w.close()


def test_scan_page_progress_and_cancel(win: MainWindow) -> None:
    from whereismygb.core.models import ScanProgress
    from whereismygb.gui.presenter import ScanRunView, scan_targets

    view = ScanRunView("en", scan_targets(win.drives.models[:2]))
    win.scan_view = view
    win.scanning.start(view)
    win._scan_progress(("begin", 0))
    win._scan_progress(("progress", 0, ScanProgress(2, 3, 0, 4096, 0, 1.0, current="C:\\x")))
    card = win.scanning.cards[0]
    assert card.values[0].text() == "2" and card.values[2].text() == "4.0 KB"
    assert card.current.text() == "C:\\x" and card.state.text() == "Scanning"
    assert win.scanning.cards[1].state.text() == "Next, after C:"
    win._scan_progress(("phase", 0, "judging"))
    assert card.state.text() == "Grading" and card.bar.state == "running"
    win._scan_progress(("failed", 1, "plain text"))
    assert win.scanning.cards[1].error.text() == "plain text"
    win._scan_progress("not a tuple")
    win._cancel = threading.Event()
    win.cancel_scan()
    assert win._cancel.is_set() and not win.scanning.cancel.isEnabled()
    assert win.scanning.cancel.text() == "Cancelling..."
    card.bar._tick()
    assert card.bar.offset > 0


def test_folder_scan_keeps_the_location_checks(win: MainWindow) -> None:
    backend: FakeBackend = win.backend  # type: ignore[assignment]
    backend.problems["C:\\Users\\me\\OneDrive"] = "sync_root"
    backend.problems["\\\\server\\share"] = "remote"
    win.scan_folder("C:\\Users\\me\\OneDrive")
    assert backend.scans == [] and win.messages[-1][0] == "warning"  # type: ignore[attr-defined]
    assert "sync folder" in win.messages[-1][1]  # type: ignore[attr-defined]
    win.scan_folder("\\\\server\\share")
    assert backend.scans == []
    assert win.messages[-1][1] == "Network and mapped drives are never scanned."  # type: ignore[attr-defined]
    win.drives._fill_menu()
    paths = [p for _label, p in win.drives.menu_actions]
    assert paths == ["C:\\Users\\me\\Downloads", "C:\\dev"]
    actions = win.drives.folder_menu.actions()
    assert actions[-1].text() == "Choose a folder..."
    actions[1].trigger()  # C:\dev
    assert backend.scans == ["C:\\dev"]
    assert win.scan_view is not None and win.scan_view.title() == "Scanning folder"
    assert win.stack.currentWidget() is win.results


def test_last_results_open_the_drives_current_scans(qapp: QApplication) -> None:
    backend = FakeBackend(choices=drive_choices(last=True))
    w = make_window(backend)
    assert w.drives.last_button.isVisibleTo(w.drives)
    w.drives.last_button.click()
    assert backend.loaded == [[UID_C]] and w.stack.currentWidget() is w.results
    w.drives.cards["C:\\"].set_checked(False)
    assert w.drives.last_scans() == [UID_C]  # none selected: every drive with a scan

    class Broken(FakeBackend):
        def load_space(self, scan_uids: Any) -> Any:
            raise WhereIsMyGBError("gone", code="scan_not_found")

    b = make_window(Broken(choices=drive_choices(last=True)))
    b.open_last_results()
    assert "no longer exists" in b.messages[-1][1]  # type: ignore[attr-defined]
    w.close()
    b.close()


# --- results page -------------------------------------------------------------------------------


def test_results_page_defaults(qapp: QApplication) -> None:
    w = results_window()
    page = w.results
    assert page.title.text() == "10 items · 129.8 GB"
    assert page.list_model.rowCount() == 10
    assert page.selection.text() == "3 selected" and page.freed.text() == "about 1.6 GB to free"
    assert page.move_button.isEnabled()
    assert [b.text() for b in page.chip_buttons.values()] == [
        "All drives",
        "C: · 14.6 GB free",
        "D: · 212.0 GB free",
    ]
    assert [b.view.label for b in page.bins if b.view] == ["Safe", "Needs a look", "Don't touch"]
    assert any("could not be read" in t for t in labels(page))
    first = page.current_key()
    assert first is not None and page.detail.view is not None
    assert page.detail.view.title == "Cyberpunk 2077"
    w.close()


def test_list_clicks_follow_the_model(qapp: QApplication) -> None:
    w = results_window()
    page = w.results
    model = w.results_model
    assert model is not None
    rows = page.list_model.rows
    venv = next(n for n, r in enumerate(rows) if r.title.startswith("Python virtual"))
    w.show()
    QCoreApplication.processEvents()
    rect = page.list.visualRect(page.list_model.index(venv))
    box = wd.RowDelegate.box_rect(rect).center().toPoint()
    QTest.mouseClick(page.list.viewport(), Qt.MouseButton.LeftButton, pos=box)
    assert model.is_checked(f"{UID_C}:5")  # a CHECK item: its own click
    assert page.selection.text() == "4 selected"
    rect = page.list.visualRect(page.list_model.index(venv))  # the click may have scrolled
    QTest.mouseClick(
        page.list.viewport(),
        Qt.MouseButton.LeftButton,
        pos=QPoint(rect.center().x(), rect.center().y()),
    )
    assert model.is_checked(f"{UID_C}:5")  # a click elsewhere only selects the row
    assert page.current_key() == rows[venv].key
    QTest.keyClick(page.list, Qt.Key.Key_Space)
    assert not model.is_checked(f"{UID_C}:5")
    game = next(r.key for r in rows if r.title == "Cyberpunk 2077")
    page.toggle_row(game)
    assert model.row_state(game) == "locked" and page.selection.text() == "3 selected"
    page.clear_button.click()
    assert not page.move_button.isEnabled()
    page.safe_button.click()
    assert page.selection.text() == "4 selected"
    page.defaults.click()
    assert model.selected == model.initial
    w.close()


def test_bins_and_chips_filter_the_list(qapp: QApplication) -> None:
    w = results_window()
    page = w.results
    page.bins[0].click()  # Safe
    assert {r.grade.value for r in page.list_model.rows} == {"safe"}
    assert page.bins[0].isChecked() and page.bins[1].dimmed
    assert page.list_label.text() == "Safe · 3 items"
    page.bins[0].click()
    assert page.list_model.rowCount() == 10
    page.chip_buttons["D:"].click()
    assert {r.drive for r in page.list_model.rows} == {"D:"}
    assert page.chip_buttons["D:"].isChecked() and not page.chip_buttons[""].isChecked()
    page.bins[0].click()
    assert page.list_model.rowCount() == 0 and page.empty.isVisibleTo(page)
    w.close()


def test_detail_pane_actions(qapp: QApplication) -> None:
    opened: list[str] = []
    backend = FakeBackend()
    w = results_window(backend, opener=opened.append)
    page = w.results
    assert page.detail.open_button is not None
    page.detail.open_button.click()
    assert opened == ["D:\\SteamLibrary\\steamapps\\common\\Cyberpunk 2077"]
    assert page.detail.inside_button is not None
    page.detail.inside_button.click()
    assert backend.inside_of == [(UID_D, opened[0])]
    texts = labels(page.detail)
    assert any(t.startswith("Inside D:\\SteamLibrary") for t in texts) and "3.0 GB" in texts
    w.inside_down(opened[0] + "\\cache")
    assert backend.inside_of[-1][1].endswith("\\cache") and len(w.inside_stack) == 2
    w.inside_up()
    assert len(w.inside_stack) == 1
    w.inside_down(opened[0] + "\\gone")
    assert any("no longer in the scan" in t for t in labels(page.detail))
    assert page.select_key(
        next(r.key for r in page.list_model.rows if r.title == "Hibernation file")
    )
    assert page.detail.open_button is None and page.detail.inside_button is None
    page.copy_command("powercfg /h off")
    assert QApplication.clipboard().text() == "powercfg /h off"
    assert page.detail.copied is not None and page.detail.copied.text().startswith("Copied")
    assert page.detail.details_frame is not None and not page.detail.details_frame.isVisibleTo(page)
    assert not page.select_key("nope")
    w.close()


def test_group_members_are_checked_one_by_one(qapp: QApplication) -> None:
    w = results_window()
    page = w.results
    model = w.results_model
    assert model is not None
    tox = next(r.key for r in page.list_model.rows if r.title == "Tox environments")
    page.select_key(tox)
    members = page.detail.members
    ids = [m.item_id for m in members.rows]
    check = Qt.ItemDataRole.CheckStateRole
    assert len(ids) == 2 and page.detail.member_list is not None
    assert all(members.data(members.index(n), check) == Qt.CheckState.Unchecked for n in (0, 1))
    page.toggle_row(tox)  # no bulk add of CHECK items
    assert not any(model.is_checked(i) for i in ids)
    w.show()
    QCoreApplication.processEvents()
    view = page.detail.member_list
    view.scrollTo(members.index(0))
    QTest.mouseClick(
        view.viewport(), Qt.MouseButton.LeftButton, pos=view.visualRect(members.index(0)).center()
    )
    assert model.is_checked(ids[0]) and model.row_state(tox) == "some"
    assert members.data(members.index(0), check) == Qt.CheckState.Checked
    assert members.data(members.index(0), Qt.ItemDataRole.AccessibleTextRole).endswith(", checked")
    view.setCurrentIndex(members.index(1))
    QTest.keyClick(view, Qt.Key.Key_Space)  # the keyboard picks a member too
    assert model.is_checked(ids[1]) and model.row_state(tox) == "all"
    assert members.setData(members.index(1), Qt.CheckState.Unchecked, check)  # a11y toggle
    assert not model.is_checked(ids[1])
    assert members.setData(members.index(1), Qt.CheckState.Checked, check)
    assert model.is_checked(ids[1])
    assert not members.setData(members.index(1), "x", Qt.ItemDataRole.EditRole)
    page.toggle_row(tox)  # clears the row and the member check marks
    assert members.data(members.index(0), check) == Qt.CheckState.Unchecked
    assert not model.is_checked(ids[1])
    w.close()


def test_elevated_and_stale_results_disable_the_move(qapp: QApplication) -> None:
    w = results_window(FakeBackend(status=CleanStatus(True, True)))
    assert not w.results.move_button.isEnabled()
    assert any("administrator" in t for t in labels(w.results))
    asked: list[ConfirmContent] = []
    w.ask_confirm = lambda c: asked.append(c) or True  # type: ignore[method-assign]
    w.request_move()
    assert asked == [] and w.backend.executed == []  # type: ignore[attr-defined]
    w.show_drives()
    assert any("administrator" in t for t in labels(w.drives))  # the home page has it too
    w.close()
    stale = make_window(FakeBackend(data=space_data(age_s=30 * 3600)))
    stale.show_results(stale.backend.data)  # type: ignore[attr-defined]
    assert not stale.results.move_button.isEnabled()
    assert any("30 hours old" in t for t in labels(stale.results))
    stale.close()


def test_nav_follows_the_busy_state_and_the_width(win: MainWindow) -> None:
    win.busy = "scan"
    win._sync_nav()
    assert not any(b.isEnabled() for b in win.nav.buttons.values())
    win.show_history()
    win.show_about()
    win.show_drives()
    win.show_results_page()
    assert win.stack.currentWidget() is win.drives
    win.busy = None
    win._sync_nav()
    win.resize(950, 700)
    win.show()
    QCoreApplication.processEvents()
    assert win.nav.compact and win.nav.width() == wd.NavRail.NARROW
    assert not win.nav.trust.isVisibleTo(win.nav) and win.nav.buttons["drives"].toolTip()
    win.resize(1300, 820)
    QCoreApplication.processEvents()
    assert not win.nav.compact and win.nav.width() == wd.NavRail.WIDE


# --- confirmation and moving ----------------------------------------------------------------------


def test_confirm_dialog_content_and_default_cancel(qapp: QApplication) -> None:
    w = results_window()
    model = w.results_model
    assert model is not None
    content = model.confirm(w.backend.capacity(model.selected_pool()), 1)
    dlg = ConfirmDialog(content, w)
    assert dlg.windowTitle() == "Move to the Recycle Bin"
    assert dlg.title.text() == "Move 3 items to the Recycle Bin?"
    assert dlg.cancel_button.isDefault() and not dlg.move_button.isDefault()
    texts = [label.text() for label in dlg.fact_labels]
    assert any("restore them any time" in t for t in texts)
    assert any("after 1 day(s)" in t for t in texts)
    assert [v.text() for v in dlg.size_values] == ["1.6 GB", "1.6 GB"]
    assert dlg.acknowledge is None and dlg.move_button.isEnabled()
    assert all(lb.textFormat() == Qt.TextFormat.PlainText for lb in dlg.findChildren(QLabel))
    dlg.reject()
    big = make_window(FakeBackend(data=space_data(big=True)))
    big.show_results(big.backend.data)  # type: ignore[attr-defined]
    assert big.results_model is not None
    bdlg = ConfirmDialog(big.results_model.confirm([], None), big)
    assert bdlg.acknowledge is not None and not bdlg.move_button.isEnabled()
    bdlg.acknowledge.setChecked(True)
    assert bdlg.move_button.isEnabled()
    for x in (dlg, bdlg):
        x.deleteLater()
    w.close()
    big.close()


def test_long_confirm_lists_scroll(qapp: QApplication) -> None:
    w = results_window()
    model = w.results_model
    assert model is not None
    model.select_safe()
    for item_id in (f"{UID_C}:5", f"{UID_C}:10", f"{UID_C}:11"):
        model.set_item(item_id, True)
    content = model.confirm([], None)
    assert len(content.rows) == 7 and content.review_note
    dlg = ConfirmDialog(content, w)
    view = dlg.rows_view
    assert view.height() == 6 * (ConfirmDialog.ROW_HEIGHT + 1) + 2
    assert dlg.rows_model.rowCount() == 7
    first = dlg.rows_model.index(0)
    assert dlg.rows_model.data(first, Qt.ItemDataRole.ToolTipRole).startswith("<qt>")
    assert view.verticalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOn
    assert dlg.review_label is not None
    dlg.deleteLater()
    w.close()


def test_real_confirm_dialog_enter_cancels(qapp: QApplication) -> None:
    from PySide6.QtCore import QTimer

    w = results_window()
    assert w.results_model is not None
    content = w.results_model.confirm([], None)
    dlg = ConfirmDialog(content, w)
    dlg.show()
    QTest.keyClick(dlg, Qt.Key.Key_Return)
    assert dlg.result() == QtWidgets.QDialog.DialogCode.Rejected
    dlg.deleteLater()

    def press_enter() -> None:
        modal = QApplication.activeModalWidget()
        assert isinstance(modal, ConfirmDialog)
        QTest.keyClick(modal, Qt.Key.Key_Return)

    QTimer.singleShot(0, press_enter)
    assert MainWindow.ask_confirm(w, content) is False  # the real modal exec, Enter = Cancel
    w.close()


def test_move_flow(qapp: QApplication) -> None:
    backend = FakeBackend(
        excluded=[Excluded(f"{UID_C[:6]}:6", "C:\\dev\\web-shop\\node_modules", Reason.APP_RUNNING)]
    )
    w = results_window(backend)
    asked: list[ConfirmContent] = []
    w.ask_confirm = lambda c: asked.append(c) is None and False  # type: ignore[method-assign]
    w.request_move()
    assert len(asked) == 1 and backend.executed == []  # cancelled: nothing moved
    w.ask_confirm = lambda c: True  # type: ignore[method-assign]
    w.request_move()
    assert backend.executed == [[f"{UID_C[:6]}:9", f"{UID_C[:6]}:7", f"{UID_C[:6]}:8"]]
    page = w.executing
    assert w.stack.currentWidget() is page
    assert page.outcomes.rowCount() == 4
    assert page.outcomes.rows[0].label == "Moved" and page.outcomes.rows[0].title == "Chrome cache"
    assert page.outcomes.rows[3].reason == "the app that uses it is running"
    assert page.title.text() == "Some not moved"
    assert page.home_button.isEnabled() and w.busy is None
    assert w.last_report is not None and w.last_report.summary.recycled == 3
    model = w.results_model
    assert model is not None and model.selected == frozenset()  # moved: no longer checkable
    chrome = next(r.key for r in model.rows if r.title == "Chrome cache")
    assert model.row_state(chrome) == "locked"
    page.history_button.click()
    assert w.stack.currentWidget() is w.history_page
    assert w.history_page.table.rowCount() == 2
    assert "1 malformed audit lines skipped" in w.history_page.info.text()
    assert "after 30 day(s)" in w.history_page.storage_sense.text()
    w.close()


def test_refused_run_is_not_finished(qapp: QApplication) -> None:
    """A refused session (elevated, scan too old) reaches the page: "Not finished", the
    progress bar is not at 100 % and nothing claims success."""
    for code, text in (
        ("elevated", "Running as administrator"),
        ("scan_too_old", "older than 24 hours"),
    ):
        w = results_window(FakeBackend(refuse=CleanRefusedError(code, code=code)))
        w.ask_confirm = lambda c: True  # type: ignore[method-assign]
        w.request_move()
        page = w.executing
        assert page.title.text() == "Not finished"
        assert page.bar.value() == 0 and page.bar.maximum() == 3
        assert any(text in t for t in labels(page))
        assert page.outcomes.rowCount() == 0
        assert w.busy is None and page.home_button.isEnabled()
        w.close()


def test_lock_busy_move_is_not_finished(qapp: QApplication) -> None:
    w = results_window(FakeBackend(fail_execute=LockBusyError("busy", code="lock_busy")))
    w.ask_confirm = lambda c: True  # type: ignore[method-assign]
    w.request_move()
    assert w.executing.title.text() == "Not finished"
    assert any("Another WhereIsMyGB" in t for t in labels(w.executing))
    w.close()


def test_interrupted_move_shows_the_unfinished_state(qapp: QApplication) -> None:
    handle = f"{UID_C[:6]}:7"
    backend = FakeBackend(
        outcomes={
            handle: lambda it: ItemResult(
                it,
                Outcome.INTERRUPTED,
                Reason.INTERRUPTED,
                "KeyboardInterrupt",
                target_present=False,
            )
        },
        fail_execute=RuntimeError("stopped"),
    )
    w = results_window(backend)
    w.ask_confirm = lambda c: True  # type: ignore[method-assign]
    w.request_move()
    page = w.executing
    assert page.title.text() == "Not finished"
    texts = labels(page)
    assert any("Check the Recycle Bin" in t for t in texts)
    assert not any("deleted permanently" in t for t in texts)
    assert any("The move stopped" in t for t in texts)
    unfinished = [r for r in page.outcomes.rows if r.unfinished]
    assert len(unfinished) == 1 and "check the Recycle Bin" in unfinished[0].reason
    assert page.bar.value() == 3 and page.bar.maximum() == 3  # three reported, then the error
    w.close()


def test_timeout_with_the_target_gone_is_not_a_permanent_delete(qapp: QApplication) -> None:
    handle = f"{UID_C[:6]}:8"
    backend = FakeBackend(
        outcomes={
            handle: lambda it: ItemResult(it, Outcome.TIMEOUT, Reason.TIMEOUT, target_present=False)
        }
    )
    w = results_window(backend)
    w.ask_confirm = lambda c: True  # type: ignore[method-assign]
    w.request_move()
    texts = labels(w.executing)
    assert any("Check the Recycle Bin" in t for t in texts)
    assert not any("deleted permanently" in t for t in texts)
    w.close()


def test_close_is_refused_while_moving(win: MainWindow) -> None:
    win.busy = "execute"
    assert not win.close()
    assert "Please wait" in win.messages[-1][1]  # type: ignore[attr-defined]
    assert not win.closing
    win.busy = None


# --- history and diagnostics ---------------------------------------------------------------------


def test_history_columns_are_not_truncated(win: MainWindow) -> None:
    win.resize(1280, 820)
    win.show()
    win.nav.buttons["history"].click()
    table = win.history_page.table
    assert table.rowCount() == 2
    QCoreApplication.processEvents()
    fm = QFontMetrics(table.font())
    for column in (0, 1, 2):
        text = table.item(0, column).text()  # type: ignore[union-attr]
        assert table.columnWidth(column) >= fm.horizontalAdvance(text), (column, text)
    assert table.item(1, 1).text() == "Refused · the app that uses it is running"  # type: ignore[union-attr]


def test_diagnostics_titles_and_status_are_visible(win: MainWindow) -> None:
    win.nav.buttons["about"].click()
    assert win.stack.currentWidget() is win.about
    win.about.run_button.click()
    assert [t.text() for t in win.about.section_titles] == ["System", "Recycle Bin"]
    assert win.about.summary.text() == "1 OK · 1 to look at · 0 problems · 1 for information"
    for chip in win.about.status_chips:
        fm = QFontMetrics(wd.font(12.5, 700))
        assert chip.width() >= fm.horizontalAdvance(chip.text) + 20  # icon + full text
    assert [c.text for c in win.about.status_chips] == ["OK", "Look", "Info"]


def test_history_and_diagnostics_wait_for_other_tasks(win: MainWindow) -> None:
    backend: FakeBackend = win.backend  # type: ignore[assignment]
    backend.calls.clear()
    win.busy = "load"
    win.show_history()
    assert backend.calls == [] and "still running" in win.history_page.info.text()
    win.show_about()
    win.run_diagnostics()
    assert backend.calls == [] and "still running" in win.about.summary.text()
    win.scan_folder("C:\\dev")
    assert backend.scans == []
    assert win.messages[-1] == (  # type: ignore[attr-defined]
        "info",
        "Another task is still running. Try again when it has finished.",
    )
    win.refresh_drives()
    assert backend.calls == []
    win.busy = None
    win.run_diagnostics()
    assert backend.calls == ["diagnostics"] and win.busy is None


def test_history_errors(win: MainWindow) -> None:
    def broken(limit: int = 500) -> Any:
        raise OSError(13, "Permission denied")

    win.backend.history = broken  # type: ignore[method-assign]
    win.show_history()
    assert "could not be read: Permission denied" in win.history_page.info.text()

    def bad() -> Any:
        raise RuntimeError("doctor failed")

    win.backend.diagnostics = bad  # type: ignore[method-assign]
    win.run_diagnostics()
    assert win.about.summary.text() == "doctor failed" and win.about.run_button.isEnabled()


def test_about_opens_bundled_or_tag_pinned_documents(qapp: QApplication) -> None:
    from whereismygb import __version__

    opened: list[str] = []
    w = MainWindow(
        FakeBackend(), runner=InlineRunner(), url_opener=lambda u: opened.append(u.toString())
    )
    w.about.doc_buttons["lgpl"].click()
    w.about.doc_buttons["notices"].click()
    assert opened[0].endswith(f"/blob/v{__version__}/packaging/licenses/LGPL-3.0.txt")
    assert opened[1].endswith(f"/blob/v{__version__}/THIRD_PARTY_NOTICES.md")
    w.close()


# --- theme, text and painting -------------------------------------------------------------------


def test_theme_follows_the_setting(qapp: QApplication, monkeypatch: pytest.MonkeyPatch) -> None:
    w = make_window(FakeBackend(), theme="dark")
    assert w.theme_name == "dark" and wd.current() is theme.DARK
    assert theme.DARK.bg in qapp.styleSheet()
    w.apply_theme("light")
    assert wd.current() is theme.LIGHT and theme.LIGHT.bg in qapp.styleSheet()
    monkeypatch.delenv("WHEREISMYGB_THEME", raising=False)
    sys_window = MainWindow(FakeBackend(), runner=InlineRunner())
    expected = theme.scheme_name(sys_window.system_dark())
    assert sys_window.theme_name == expected
    sys_window.close()
    w.close()


def test_every_page_paints_in_both_themes(qapp: QApplication) -> None:
    w = results_window(FakeBackend(), theme="light")
    w.resize(1280, 820)
    w.show()
    for name in ("light", "dark"):
        w.apply_theme(name)
        for page in (w.drives, w.results, w.history_page, w.about):
            w.stack.setCurrentWidget(page)
            QCoreApplication.processEvents()
            assert not w.grab().isNull()
        w.drives.loading()
        assert not w.grab().isNull()
        w.start_drive_scan(["C:\\"])
        w.ask_confirm = lambda c: True  # type: ignore[method-assign]
        w.request_move()
        assert not w.grab().isNull()
        w.show_results(w.backend.data)  # type: ignore[attr-defined]
    w.apply_theme("light")
    w.close()


def test_korean_window(qapp: QApplication) -> None:
    w = results_window(FakeBackend(lang="ko"))
    assert w.results.move_button.text() == "휴지통으로 옮기기"
    assert w.results.title.text() == "10개 · 129.8 GB"
    assert w.nav.buttons["drives"].text() == "드라이브"
    assert w.nav.trust_label.text().startswith("확인한 항목만 휴지통으로")
    assert w.drives.start_button.text() == "드라이브 1개 검사"
    w.close()


def test_error_text_is_reexported() -> None:
    assert error_text(WhereIsMyGBError("x", code="remote"), "en").startswith("Network")


def test_tooltips_and_message_boxes_are_plain_text(win: MainWindow) -> None:
    from whereismygb.gui.window import tip

    assert tip("<b>x</b> & y\nz") == "<qt>&lt;b&gt;x&lt;/b&gt; &amp; y<br>z</qt>"
    assert tip("") == ""
    box = win.message_box("error", "<b>not bold</b>")
    assert box.textFormat() == Qt.TextFormat.PlainText and box.text() == "<b>not bold</b>"
    assert box.icon() == QtWidgets.QMessageBox.Icon.Critical
    assert win.message_box("info", "x").icon() == QtWidgets.QMessageBox.Icon.Information
    box.deleteLater()
    win.show_results(win.backend.data)  # type: ignore[attr-defined]
    central = win.centralWidget()
    assert central is not None
    assert all(
        label.textFormat() == Qt.TextFormat.PlainText for label in central.findChildren(QLabel)
    )
    index = win.results.list_model.index(0)
    assert win.results.list_model.data(index, Qt.ItemDataRole.ToolTipRole).startswith("<qt>")
    assert win.results.list_model.data(win.results.list_model.index(99), wd.ROW_ROLE) is None


def test_scan_warnings_are_localized(qapp: QApplication) -> None:
    from whereismygb.core.models import Notice
    from whereismygb.gui import window as window_module

    outcome = FakeBackend().scan(
        "C:\\", progress=lambda p: None, cancel=threading.Event(), on_phase=lambda p: None
    )
    outcome.preflight.warnings = (Notice("media_unknown", "storage medium unknown"),)  # type: ignore[attr-defined]
    noted = window_module._with_scan_notes(space_data(), [outcome, outcome], "ko")
    assert noted.warnings == ("저장 장치 종류를 알 수 없어 폴더를 하나씩 검사했어요.",)
    w = make_window(FakeBackend())
    w.show_results(noted)
    assert any("검사했어요" in t for t in labels(w.results))
    w.close()


def test_open_path_reports_errors(win: MainWindow) -> None:
    def broken(path: str) -> None:
        raise OSError(2, "The system cannot find the file specified")

    win.opener = broken
    win.open_path("C:\\gone")
    assert win.messages[-1] == ("warning", "The system cannot find the file specified")  # type: ignore[attr-defined]


def test_thread_runner_delivers_on_the_gui_thread(qapp: QApplication) -> None:
    from PySide6.QtCore import QObject

    owner = QObject()
    runner = ThreadRunner(owner)
    gui_thread = threading.get_ident()
    seen: dict[str, Any] = {"progress": [], "threads": set()}

    def task(progress: Callable[[object], None]) -> int:
        worker = threading.Thread(target=lambda: progress("from another thread"))
        worker.start()
        worker.join()
        progress("from the task thread")
        return threading.get_ident()

    def on_progress(value: object) -> None:
        seen["progress"].append(value)
        seen["threads"].add(threading.get_ident())

    def done(value: int) -> None:
        seen["task_thread"] = value
        seen["threads"].add(threading.get_ident())

    runner.run(task, done=done, failed=lambda e: seen.setdefault("error", e), progress=on_progress)
    assert runner.busy
    assert pump(lambda: not runner.busy)
    assert seen["progress"] == ["from another thread", "from the task thread"]
    assert seen["threads"] == {gui_thread} and seen["task_thread"] != gui_thread

    def boom(_progress: Callable[[object], None]) -> None:
        raise ValueError("broken")

    errors: list[BaseException] = []
    runner.run(boom, done=lambda v: None, failed=errors.append)
    assert pump(lambda: not runner.busy) and runner.wait(1000)
    assert isinstance(errors[0], ValueError)
    owner.deleteLater()


def test_inline_runner_reports_errors() -> None:
    errors: list[BaseException] = []

    def boom(_progress: Callable[[object], None]) -> None:
        raise ValueError("x")

    InlineRunner().run(boom, done=lambda v: None, failed=errors.append)
    assert isinstance(errors[0], ValueError) and InlineRunner().wait(1)


def test_build_window_and_main(qapp: QApplication, monkeypatch: pytest.MonkeyPatch) -> None:
    w = gui_app.build_window("en", FakeBackend())
    assert isinstance(w, MainWindow)
    w.close()
    assert gui_app._language(["--lang", "ko"]) == "ko"
    assert gui_app._language(["--lang=en"]) == "en"
    assert gui_app._language(["--lang", "xx"]) in ("en", "ko")
    assert gui_app._without_lang(["-x", "--lang", "ko", "--lang=en", "y"]) == ["-x", "y"]
    shown: list[MainWindow] = []

    class FakeApp:
        def __init__(self) -> None:
            self.filters: list[tuple[str, Any]] = []

        def installNativeEventFilter(self, f: Any) -> None:  # noqa: N802 - Qt's name
            self.filters.append(("install", f))

        def removeNativeEventFilter(self, f: Any) -> None:  # noqa: N802 - Qt's name
            self.filters.append(("remove", f))

        def exec(self) -> int:
            return 0

        def processEvents(self) -> None:  # noqa: N802 - Qt's name
            pass

    fake_app = FakeApp()
    monkeypatch.setattr(gui_app, "create_app", lambda argv: fake_app)

    def fake_build(lang: str, backend: Any = None) -> Any:
        win = MainWindow(FakeBackend(lang=lang), runner=InlineRunner())
        shown.append(win)
        return win

    monkeypatch.setattr(gui_app, "build_window", fake_build)
    assert gui_app.main(["--lang", "ko"]) == 0
    assert shown[0].lang == "ko" and shown[0].isVisible()
    # the session-end filter is installed for the whole run, removed after finish_tasks
    assert [k for k, _f in fake_app.filters] == ["install", "remove"]
    assert fake_app.filters[0][1] is fake_app.filters[1][1]
    assert isinstance(fake_app.filters[0][1], QAbstractNativeEventFilter)
    assert shown[0].closing  # finish_tasks ran after the event loop (nothing was running)
    shown[0].close()


# --- review fixes -------------------------------------------------------------------------------


class _FakeShell:
    def __init__(self, *, pidl: int = 77, hr_open: int = 0, hr_init: int = 1) -> None:
        self.calls: list[tuple[str, tuple[object, ...]]] = []
        self.pidl, self.hr_open, self.hr_init = pidl, hr_open, hr_init

    def select(self) -> Any:
        from whereismygb.gui.window import ShellSelect

        def rec(name: str, value: object) -> Callable[..., Any]:
            def call(*args: object) -> object:
                self.calls.append((name, args))
                return value

            return call

        return ShellSelect(
            rec("il_create", self.pidl),
            rec("open_select", self.hr_open),
            rec("il_free", None),
            rec("co_init", self.hr_init),
            rec("co_uninit", None),
        )


def test_select_in_explorer_uses_the_shell_api_with_the_exact_path() -> None:
    from whereismygb.gui.window import select_in_explorer

    path = "C:\\dev\\a,b\\my file, v2.txt"
    fake = _FakeShell()
    launched: list[str] = []
    select_in_explorer(path, shell=fake.select(), launch=launched.append)
    assert fake.calls == [
        ("co_init", (None, 2)),
        ("il_create", (path,)),
        ("open_select", (77, 0, None, 0)),
        ("il_free", (77,)),
        ("co_uninit", ()),
    ]
    assert launched == []


def test_shell_select_failures() -> None:
    no_pidl = _FakeShell(pidl=0)
    with pytest.raises(OSError, match="ILCreateFromPathW"):
        no_pidl.select()("C:\\x")
    assert ("co_uninit", ()) in no_pidl.calls
    failed = _FakeShell(hr_open=-2147024894, hr_init=-2147417850)  # RPC_E_CHANGED_MODE
    with pytest.raises(OSError, match="0x80070002"):
        failed.select()("C:\\x")
    names = [n for n, _ in failed.calls]
    assert "il_free" in names and "co_uninit" not in names


def test_select_in_explorer_falls_back_to_a_quoted_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from whereismygb.gui.window import select_in_explorer

    monkeypatch.setenv("SYSTEMROOT", "C:\\Windows")

    def broken(path: str) -> None:
        raise OSError("no shell")

    launched: list[str] = []
    select_in_explorer("C:\\dev\\a,b\\x y", shell=broken, launch=launched.append)
    assert launched == ['"C:\\Windows\\explorer.exe" /select,"C:\\dev\\a,b\\x y"']
    with pytest.raises(OSError, match="unusual"):
        select_in_explorer('C:\\a"b', shell=broken, launch=launched.append)
    assert len(launched) == 1


def test_shell_select_load_matches_the_platform() -> None:
    import sys

    from whereismygb.gui.window import ShellSelect

    if sys.platform == "win32":
        assert callable(ShellSelect.load())
    else:
        with pytest.raises(OSError):
            ShellSelect.load()


class _SlowBackend(FakeBackend):
    def __init__(self) -> None:
        super().__init__()
        self.release = threading.Event()
        self.started = threading.Event()

    def diagnostics(self) -> Any:
        self.started.set()
        self.release.wait(10)
        raise RuntimeError("finished after the window was closed")


def test_close_never_destroys_a_running_thread(qapp: QApplication) -> None:
    accepted: list[bool] = []

    class Window(MainWindow):
        def closeEvent(self, event: Any) -> None:  # noqa: N802
            super().closeEvent(event)
            accepted.append(event.isAccepted())

    backend = _SlowBackend()
    w = Window(backend)  # the real ThreadRunner
    w.messages = []  # type: ignore[attr-defined]
    w.notify = lambda level, text: w.messages.append((level, text)) if not w.closing else None  # type: ignore[attr-defined,method-assign]
    w.CLOSE_WAIT_MS = 50  # type: ignore[misc]
    w.show()
    settle(w)
    w.run_diagnostics()
    assert backend.started.wait(5)
    assert w.close() is False  # the task is still running: close is postponed
    assert accepted == [False] and not w.isVisible() and w.runner.busy and w.closing
    backend.release.set()
    assert pump(lambda: accepted[-1:] == [True])
    assert not w.runner.busy
    assert w.messages == []  # type: ignore[attr-defined]  # no popup after closing
    assert w.about.summary.text() == "Checking..."  # the late failure did not touch the UI


# --- app icon and --smoke (installer build check, ADR-0010) --------------------------------------


def test_app_icon_is_the_bundled_ico_with_a_drawn_fallback(
    qapp: QApplication, tmp_path: Any
) -> None:
    sizes = {s.width() for s in gui_app.app_icon().availableSizes()}
    assert gui_app.ICON_FILE.is_file() and {16, 24, 32, 48, 256} <= sizes
    assert not gui_app.app_icon(tmp_path / "missing.ico").isNull()
    broken = tmp_path / "broken.ico"
    broken.write_bytes(b"not an icon")
    assert not gui_app.app_icon(broken).isNull()  # the drawn stand-in


def test_smoke_mode_never_looks_at_folders_or_the_scan_db(
    qapp: QApplication, tmp_path: Any, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    import json

    from whereismygb import __version__
    from whereismygb.gui import backend as gui_backend

    def touched(*args: object, **kwargs: object) -> Any:
        raise AssertionError("smoke mode touched the disk")

    monkeypatch.setattr(gui_backend, "suggest_folders", touched)
    monkeypatch.setattr(gui_backend, "drive_choices", touched)
    monkeypatch.setattr(gui_backend, "load_space", touched)
    monkeypatch.setattr(gui_backend, "run_scan", touched)
    monkeypatch.setattr(gui_app, "_set_app_id", touched)  # the smoke path returns earlier
    out = tmp_path / "smoke.json"
    assert gui_app.main(["--lang", "en", "--smoke-out", str(out)]) == 0
    info = json.loads(out.read_text(encoding="utf-8"))
    assert info["smoke"] == "ok" and info["version"] == __version__
    assert info["frozen"] is False and info["window_title"] == "WhereIsMyGB"
    assert info["icon_file"] is True and {16, 256} <= set(info["icon_sizes"])
    assert info["qt"] and info["pyside"] and info["platform"]
    assert sorted(info["documents"]) == ["lgpl", "license", "notices"]
    assert info["documents_found"] == []  # not frozen: tag-pinned URLs
    assert all(v.startswith("https://") for v in info["documents"].values())

    assert gui_app.main(["--smoke"]) == 0  # to stdout
    assert json.loads(capsys.readouterr().out)["smoke"] == "ok"


def test_smoke_reports_bundled_documents_when_frozen(
    qapp: QApplication, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json
    import sys

    internal = tmp_path / "_internal"
    for rel in ("LICENSE", "THIRD_PARTY_NOTICES.md", "licenses/LGPL-3.0.txt"):
        (internal / rel).parent.mkdir(parents=True, exist_ok=True)
        (internal / rel).write_text("x", encoding="utf-8")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "WhereIsMyGB-App.exe"))
    out = tmp_path / "smoke.json"
    assert gui_app.smoke("ko", str(out)) == 0
    info = json.loads(out.read_text(encoding="utf-8"))
    assert info["frozen"] is True
    assert info["documents_found"] == ["lgpl", "license", "notices"]


def test_smoke_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WHEREISMYGB_GUI_SMOKE", raising=False)
    assert gui_app._smoke_args([]) == (False, None)
    assert gui_app._smoke_args(["--smoke"]) == (True, None)
    assert gui_app._smoke_args(["--smoke-out", "a.json"]) == (True, "a.json")
    assert gui_app._smoke_args(["--smoke-out=b.json"]) == (True, "b.json")
    assert gui_app._smoke_args(["--smoke-out"]) == (False, None)
    monkeypatch.setenv("WHEREISMYGB_GUI_SMOKE", "1")
    assert gui_app._smoke_args([]) == (True, None)


# --- review fixes 2: session end, thread quit, scan errors -------------------------------------


def _msg(message: int) -> Any:
    """A real Win32 ``MSG`` layout (only ``hwnd`` and ``message`` are read)."""
    import ctypes

    class Msg(ctypes.Structure):
        _fields_ = (
            ("hwnd", ctypes.c_void_p),
            ("message", ctypes.c_uint32),
            ("wParam", ctypes.c_size_t),
            ("lParam", ctypes.c_ssize_t),
        )

    return Msg(None, message, 0, 0)


def test_session_end_filter_refuses_only_while_moving(win: MainWindow) -> None:
    """WM_QUERYENDSESSION is consumed (answer 0 = do not end the session) only while
    items move; Qt sees it at any other time, and other messages are never consumed."""
    import ctypes

    from whereismygb.gui.shutdown import NATIVE_WINDOW_MESSAGE, WM_QUERYENDSESSION

    f = gui_app.session_end_filter(win)
    query = _msg(WM_QUERYENDSESSION)
    other = _msg(0x0010)  # WM_CLOSE
    ptr = ctypes.addressof
    for busy in (None, "drives", "scan", "load", "inside", "history", "diagnostics"):
        win.busy = busy
        assert not win.blocks_session_end
        assert f.nativeEventFilter(NATIVE_WINDOW_MESSAGE, ptr(query)) == (False, 0)
    win.busy = "execute"
    assert win.blocks_session_end
    assert f.nativeEventFilter(NATIVE_WINDOW_MESSAGE, ptr(query)) == (True, 0)
    assert f.nativeEventFilter(QByteArray(NATIVE_WINDOW_MESSAGE), ptr(query)) == (True, 0)
    assert f.nativeEventFilter(NATIVE_WINDOW_MESSAGE, ptr(other)) == (False, 0)
    assert f.nativeEventFilter(b"xcb_generic_event_t", ptr(query)) == (False, 0)
    assert f.nativeEventFilter(NATIVE_WINDOW_MESSAGE, 0) == (False, 0)
    win.busy = None


def test_native_filter_never_breaks_message_handling() -> None:
    def boom(_t: bytes, _m: int) -> bool:
        raise ValueError("bad pointer")

    assert gui_app.native_filter(boom).nativeEventFilter(b"windows_generic_MSG", 1) == (False, 0)


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 message queue")
def test_native_filter_consumes_a_real_message(qapp: QApplication) -> None:
    """End to end through Qt's own native-event path: a message posted to this thread's
    queue reaches the filter as ``windows_generic_MSG`` with a ``MSG`` pointer, and the
    ``(True, 0)`` answer is accepted."""
    import ctypes

    from whereismygb.gui.shutdown import NATIVE_WINDOW_MESSAGE, message_id

    wm_app_test = 0x8000 + 0x1D7  # WM_APP range: private to this process
    seen: list[tuple[bytes, int]] = []

    def consume(event_type: bytes, message: int) -> bool:
        if message and message_id(message) == wm_app_test:
            seen.append((event_type, message_id(message)))
            return True
        return False

    f = gui_app.native_filter(consume)
    qapp.installNativeEventFilter(f)
    try:
        thread = ctypes.WinDLL("kernel32").GetCurrentThreadId()
        assert ctypes.WinDLL("user32").PostThreadMessageW(thread, wm_app_test, 0, 0)
        assert pump(lambda: bool(seen), timeout=5)
    finally:
        qapp.removeNativeEventFilter(f)
    assert seen == [(NATIVE_WINDOW_MESSAGE, wm_app_test)]


class _Block:
    """A recording ``ShutdownBlock`` and ``MoveMutex`` (no user32, no kernel32)."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.block = ShutdownBlock(
            lambda hwnd, reason: self.calls.append(("create", hwnd, reason)) or 1,
            lambda hwnd: self.calls.append(("destroy", hwnd)) or 1,
        )
        self.mutex = MoveMutex(
            lambda name: self.calls.append(("mutex", name)) or 99,
            lambda handle: self.calls.append(("close", handle)) or 1,
        )


def _blocked_window(backend: FakeBackend, block: _Block) -> MainWindow:
    w = MainWindow(
        backend, runner=InlineRunner(), shutdown_block=block.block, move_mutex=block.mutex
    )
    w.messages = []  # type: ignore[attr-defined]
    w.notify = lambda level, text: w.messages.append((level, text))  # type: ignore[attr-defined,method-assign]
    return w


def test_move_registers_a_shutdown_block_reason_while_it_runs(qapp: QApplication) -> None:
    from whereismygb.trash.model import ItemResult, Outcome

    block = _Block()
    during: list[bool] = []

    def recycled(it: Any) -> ItemResult:
        during.append(block.block.active and block.mutex.active)
        return ItemResult(it, Outcome.RECYCLED, recycle_path="C:\\$Recycle.Bin\\S-1\\$R1")

    backend = FakeBackend(outcomes={f"{UID_C[:6]}:9": recycled})
    w = _blocked_window(backend, block)
    w.show_results(backend.data)
    w.ask_confirm = lambda c: True  # type: ignore[method-assign]
    w.request_move()
    hwnd = int(w.winId())
    reason = "WhereIsMyGB is moving items to the Recycle Bin. Wait until it finishes."
    assert during == [True]
    assert block.calls == [
        ("create", hwnd, reason),
        ("mutex", MOVE_MUTEX_NAME),
        ("destroy", hwnd),
        ("close", 99),
    ]
    assert not block.block.active and not block.mutex.active and w.busy is None
    # a refused run (and any failed one) removes both too
    block.calls.clear()
    w.show_results(backend.data)
    assert w.results_model is not None and w.results_model.set_item(f"{UID_C}:5", True)
    w.backend.refuse = CleanRefusedError("elevated", code="elevated")  # type: ignore[attr-defined]
    w.request_move()
    assert [c[0] for c in block.calls] == ["create", "mutex", "destroy", "close"]
    block.calls.clear()
    w.backend.refuse = None  # type: ignore[attr-defined]
    w.backend.fail_execute = RuntimeError("stopped")  # type: ignore[attr-defined]
    w.show_results(backend.data)
    assert w.results_model is not None and w.results_model.set_item(f"{UID_C}:6", True)
    w.request_move()
    assert [c[0] for c in block.calls] == ["create", "mutex", "destroy", "close"]
    w.close()
    ko = _Block()
    k = _blocked_window(FakeBackend(lang="ko"), ko)
    k.show_results(k.backend.data)  # type: ignore[attr-defined]
    k.ask_confirm = lambda c: True  # type: ignore[method-assign]
    k.request_move()
    assert ko.calls[0][2].startswith("WhereIsMyGB가 항목을 휴지통으로 옮기고 있어요")
    k.close()


def test_no_shutdown_block_outside_a_native_windows_window(win: MainWindow) -> None:
    # offscreen tests: the default block and mutex never call user32 or kernel32
    assert not win.shutdown_block.enabled and not win.move_mutex.enabled
    win.show_results(win.backend.data)  # type: ignore[attr-defined]
    win.ask_confirm = lambda c: True  # type: ignore[method-assign]
    win.request_move()
    assert not win.shutdown_block.active and not win.move_mutex.active


class _CountdownRunner(InlineRunner):
    """Busy until ``process_events`` was called ``left`` times."""

    def __init__(self, left: int) -> None:
        self.left = left
        self.waits: list[int] = []

    @property  # type: ignore[override]
    def busy(self) -> bool:
        return self.left > 0

    def wait(self, msecs: int) -> bool:
        self.waits.append(msecs)
        return False


def test_finish_tasks_waits_until_the_runner_is_idle(qapp: QApplication) -> None:
    runner = _CountdownRunner(3)
    block = _Block()
    w = MainWindow(FakeBackend(), runner=runner, shutdown_block=block.block, move_mutex=block.mutex)
    cancel = threading.Event()
    w._cancel = cancel
    block.block.start(7, "moving")
    block.mutex.acquire()

    def process_events() -> None:
        runner.left -= 1

    w.finish_tasks(process_events)
    assert runner.waits == [MainWindow.FINISH_STEP_MS] * 3 and runner.left == 0
    assert w.closing and cancel.is_set()
    assert block.calls[-2:] == [("destroy", 7), ("close", 99)]
    assert not block.block.active and not block.mutex.active
    w.close()


def test_finish_tasks_keeps_a_real_thread_alive_until_it_ends(qapp: QApplication) -> None:
    """The event loop has returned while a task still runs: finish_tasks waits for the
    QThread and releases it on this thread (no "destroyed while running" abort)."""
    backend = _SlowBackend()
    w = MainWindow(backend)  # the real ThreadRunner
    w.notify = lambda level, text: None  # type: ignore[method-assign]
    settle(w)
    w.run_diagnostics()
    assert backend.started.wait(5) and w.runner.busy
    threading.Timer(0.3, backend.release.set).start()
    w.finish_tasks(QCoreApplication.processEvents)
    assert not w.runner.busy and w.busy is None
    assert w.about.summary.text() == "Checking..."  # closing: the late failure is not shown
    w.close()


def test_thread_runner_wait_returns_without_the_gui_event_loop(qapp: QApplication) -> None:
    """quit() runs on the task thread, so wait() returns as soon as the task ends even
    though the GUI thread is blocked in it (it used to time out after the full wait)."""
    from PySide6.QtCore import QObject

    owner = QObject()
    runner = ThreadRunner(owner)
    results: list[object] = []
    runner.run(lambda _p: 42, done=results.append, failed=results.append)
    start = time.monotonic()
    assert runner.wait(3000)
    assert time.monotonic() - start < 1.5
    assert results == []  # delivered on the GUI thread only, once its loop runs
    assert pump(lambda: not runner.busy) and results == [42]

    def boom(_progress: Callable[[object], None]) -> None:
        raise ValueError("broken")

    runner.run(boom, done=results.append, failed=results.append)
    start = time.monotonic()
    assert runner.wait(3000) and time.monotonic() - start < 1.5
    assert pump(lambda: not runner.busy) and isinstance(results[-1], ValueError)
    owner.deleteLater()


def test_closing_after_a_quick_task_does_not_wait_for_the_timeout(qapp: QApplication) -> None:
    class Quick(FakeBackend):
        def diagnostics(self) -> Any:
            time.sleep(0.2)
            return super().diagnostics()

    accepted: list[bool] = []

    class Window(MainWindow):
        def closeEvent(self, event: Any) -> None:  # noqa: N802
            super().closeEvent(event)
            accepted.append(event.isAccepted())

    w = Window(Quick())  # the real ThreadRunner, CLOSE_WAIT_MS = 3 s
    w.notify = lambda level, text: None  # type: ignore[method-assign]
    w.show()
    settle(w)
    w.run_diagnostics()
    start = time.monotonic()
    assert w.close() is True and accepted == [True]
    assert time.monotonic() - start < 2.0
    assert pump(lambda: not w.runner.busy)


# --- review round 2 ------------------------------------------------------------------------


class DeferredRunner(InlineRunner):
    """Keeps tasks until :meth:`flush` (a task "in flight")."""

    def __init__(self) -> None:
        self.pending: list[tuple[Any, ...]] = []

    @property  # type: ignore[override]
    def busy(self) -> bool:
        return bool(self.pending)

    def run(self, task: Any, *, done: Any, failed: Any, progress: Any = None) -> None:
        self.pending.append((task, done, failed, progress))

    def flush(self) -> None:
        while self.pending:
            task, done, failed, progress = self.pending.pop(0)
            InlineRunner.run(self, task, done=done, failed=failed, progress=progress)


def deferred_window(backend: FakeBackend) -> tuple[MainWindow, DeferredRunner]:
    runner = DeferredRunner()
    w = MainWindow(backend, runner=runner, opener=lambda p: None, theme="light")
    w.messages = []  # type: ignore[attr-defined]
    w.notify = lambda level, text: w.messages.append((level, text))  # type: ignore[attr-defined,method-assign]
    runner.flush()  # the drive list
    return w, runner


def test_moved_items_stay_moved_when_the_results_are_opened_again(qapp: QApplication) -> None:
    backend = FakeBackend()
    w = results_window(backend)
    w.ask_confirm = lambda c: True  # type: ignore[method-assign]
    w.request_move()
    assert w.moved_ids == {f"{UID_C}:{n}" for n in (7, 8, 9)}
    w.show_drives()
    w.show_results(backend.data)  # e.g. "open the last results" again
    model = w.results_model
    assert model is not None and model.selected == frozenset() and model.initial == frozenset()
    chrome = next(r.key for r in model.rows if r.title == "Chrome cache")
    assert model.row_state(chrome) == "locked" and not model.set_item(f"{UID_C}:9", True)
    assert w.results.selection.text() == "0 selected"
    w.close()


def test_a_failed_drive_stays_visible_after_a_cancel(qapp: QApplication) -> None:
    backend = FakeBackend(
        fail_scan={
            "C:\\": OSError(5, "Access is denied"),
            "D:\\": WhereIsMyGBError("stopped", code="cancelled"),
        }
    )
    w = make_window(backend)
    w.start_drive_scan(["C:\\", "D:\\"])
    assert backend.scans == ["C:\\", "D:\\"]
    assert w.stack.currentWidget() is w.scanning
    assert w.scanning.cards[0].error.text() == "Access is denied"
    assert w.scanning.cards[1].state.text() == "Cancelled"
    assert w.scanning.title.text() == "Some scans failed"
    assert not w.scanning.results_button.isVisibleTo(w.scanning)  # nothing finished
    assert w.messages[-1][0] == "info"  # type: ignore[attr-defined]
    # C: finished, D: failed, then a cancel before E: would start: results still offered
    backend.fail_scan = {"D:\\": OSError(5, "Access is denied")}
    w.drives.cards["C:\\"].set_checked(True)
    original = backend.scan

    def scan_then_cancel(root: str, **kw: Any) -> Any:
        if root == "D:\\":
            kw["cancel"].set()
        return original(root, **kw)

    backend.scan = scan_then_cancel  # type: ignore[method-assign]
    w._run_scans([*scan_targets(w.drives.models[:2]), folder_target("C:\\x")])
    assert w.stack.currentWidget() is w.scanning
    assert w.scanning.results_button.isVisibleTo(w.scanning)
    w.close()


def test_rows_and_drive_cards_expose_their_checked_state(qapp: QApplication) -> None:
    w = results_window(FakeBackend())
    lm = w.results.list_model
    keys = [r.key for r in lm.rows]
    chrome = lm.index(next(n for n, r in enumerate(lm.rows) if r.title == "Chrome cache"))
    venv = lm.index(next(n for n, r in enumerate(lm.rows) if r.title.startswith("Python")))
    game = lm.index(next(n for n, r in enumerate(lm.rows) if r.title == "Cyberpunk 2077"))
    tox = lm.index(next(n for n, r in enumerate(lm.rows) if r.title == "Tox environments"))
    assert lm.data(chrome, Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Checked
    assert lm.data(chrome, Qt.ItemDataRole.AccessibleTextRole).endswith(", checked")
    assert lm.data(venv, Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Unchecked
    assert lm.data(game, Qt.ItemDataRole.CheckStateRole) is None
    assert lm.data(game, Qt.ItemDataRole.AccessibleTextRole).endswith("cannot be moved")
    assert lm.data(tox, Qt.ItemDataRole.AccessibleTextRole).endswith("pick its items one by one")
    w.results.toggle_row(keys[venv.row()])
    assert lm.data(venv, Qt.ItemDataRole.AccessibleTextRole).endswith(", checked")
    w.close()
    k = make_window(FakeBackend(lang="ko"))
    c, e = k.drives.cards["C:\\"], k.drives.cards["E:\\"]
    assert c.isCheckable() and c.isChecked() and c.accessibleName().endswith(", 선택됨")
    c.set_checked(False)
    assert c.accessibleName().endswith(", 선택 안 됨")
    assert not e.isCheckable() and "선택" not in e.accessibleName()
    k.close()


def test_ampersands_in_names_are_shown_literally(qapp: QApplication) -> None:
    import dataclasses

    data = space_data()
    items = tuple(
        dataclasses.replace(i, explanation=dataclasses.replace(i.explanation, title="R&D builds"))
        if i.id.endswith(":10")
        else i
        for i in data.view.items
    )
    backend = FakeBackend(
        data=dataclasses.replace(data, view=dataclasses.replace(data.view, items=items))
    )

    def inside(scan_uid: str, path: str, view: Any) -> Any:
        from whereismygb.session.space import Inside, InsideEntry

        return Inside(path, 1, (InsideEntry(f"{path}\\R&D", "R&D", True, 1, 1),), ())

    backend.inside = inside  # type: ignore[method-assign]
    backend.suggestions = lambda: [Suggestion("dev", "C:\\R&D")]  # type: ignore[method-assign]
    w = results_window(backend)
    page = w.results
    tox = next(r.key for r in page.list_model.rows if r.group and r.items[0].id.endswith(":10"))
    page.select_key(tox)
    members = page.detail.members
    assert members.data(members.index(0), Qt.ItemDataRole.DisplayRole).startswith("R&D builds")
    game = next(r.key for r in page.list_model.rows if r.title == "Cyberpunk 2077")
    page.select_key(game)
    assert page.detail.inside_button is not None
    page.detail.inside_button.click()
    links = [b.text() for b in page.detail.findChildren(QtWidgets.QPushButton)]
    assert "R&&D" in links
    w.drives._fill_menu()
    assert w.drives.folder_menu.actions()[0].text().endswith("C:\\R&&D")
    w.close()


def test_the_confirmation_is_prepared_off_the_ui_thread(qapp: QApplication) -> None:
    backend = FakeBackend()
    w, runner = deferred_window(backend)
    w.show_results(backend.data)
    asked: list[ConfirmContent] = []
    w.ask_confirm = lambda c: asked.append(c) is None and False  # type: ignore[method-assign]
    w.request_move()
    assert w.busy == "prepare" and asked == [] and len(runner.pending) == 1
    assert not w.results.move_button.isEnabled()
    assert not any(b.isEnabled() for b in w.nav.buttons.values())
    w.request_move()  # a second click while it is prepared: ignored
    assert len(runner.pending) == 1
    runner.flush()
    assert len(asked) == 1 and w.busy is None and backend.executed == []
    assert w.results.move_button.isEnabled() and w.nav.buttons["drives"].isEnabled()

    def broken(items: Any) -> Any:
        raise OSError(21, "The device is not ready")

    backend.capacity = broken  # type: ignore[method-assign]
    w.request_move()
    runner.flush()
    assert "not ready" in w.messages[-1][1] and w.busy is None  # type: ignore[attr-defined]
    w.close()


def test_results_that_age_past_a_day_disable_moving(qapp: QApplication) -> None:
    w = results_window(FakeBackend())
    asked: list[ConfirmContent] = []
    w.ask_confirm = lambda c: asked.append(c) or True  # type: ignore[method-assign]
    model = w.results_model
    assert model is not None and w.results.move_button.isEnabled()
    model.clock = lambda: time.time() + 25 * 3600
    w.request_move()
    assert asked == [] and w.backend.executed == []  # type: ignore[attr-defined]
    assert not w.results.move_button.isEnabled()
    assert any("hours old" in t for t in labels(w.results))
    w.close()


def test_drill_down_only_changes_after_a_successful_load(qapp: QApplication) -> None:
    backend = FakeBackend()
    w, runner = deferred_window(backend)
    w.show_results(backend.data)
    page = w.results
    game = next(r.key for r in page.list_model.rows if r.title == "Cyberpunk 2077")
    page.select_key(game)
    path = "D:\\SteamLibrary\\steamapps\\common\\Cyberpunk 2077"
    w.show_inside(UID_D, path)
    assert w.inside_stack == [] and w.busy == "inside"
    w.inside_down(path + "\\cache")  # clicks while it loads are ignored
    w.show_inside(UID_D, path + "\\other")
    assert len(runner.pending) == 1 and w.messages == []  # type: ignore[attr-defined]
    runner.flush()
    assert w.inside_stack == [(UID_D, path)] and backend.inside_of == [(UID_D, path)]
    # another row becomes current while a drill-down loads: the late result is dropped
    w.inside_down(path + "\\cache")
    page.select_key(next(r.key for r in page.list_model.rows if r.title == "Windows system folder"))
    runner.flush()
    assert w.inside_stack == [] and page.detail.inside_anchor is None
    w.close()


def test_a_closed_window_stops_following_the_colour_scheme(qapp: QApplication) -> None:
    calls: list[str] = []

    class Window(MainWindow):
        def apply_theme(self, name: str | None = None) -> None:
            calls.append("theme")
            super().apply_theme(name)

    w = Window(FakeBackend(), runner=InlineRunner(), theme="light")
    hints = QGuiApplication.styleHints()
    calls.clear()
    w._scheme_changed(Qt.ColorScheme.Dark)
    assert calls == ["theme"]
    w.close()
    calls.clear()
    hints.colorSchemeChanged.emit(Qt.ColorScheme.Light)
    assert calls == [] and w._hints is None
    w.apply_theme("light")


def test_unsupported_drive_cards_are_compact(win: MainWindow) -> None:
    win.resize(1280, 820)
    win.show()
    QCoreApplication.processEvents()
    c, e = win.drives.cards["C:\\"], win.drives.cards["E:\\"]
    assert e.height() == wd.DriveCardWidget.COMPACT < c.height() == wd.DriveCardWidget.HEIGHT
    grid = win.drives.grid  # strips stacked full width, each keeps its own height
    tall, low, gap = wd.DriveCardWidget.HEIGHT, wd.DriveCardWidget.COMPACT, grid.gap
    n = len(grid.items)
    assert (
        grid.heightForWidth(700)
        == grid.heightForWidth(320)
        == sum(w.height() for w in grid.items) + gap * (n - 1)
    )
    assert sorted({w.height() for w in grid.items}) == [low, tall]
    assert all(abs(w.width() - grid.width()) <= 1 for w in grid.items)
    hint = win.drives.hint.parentWidget()
    assert hint is not None and abs(hint.width() - grid.width()) <= 1  # aligned


def test_diagnostics_use_plain_titles(win: MainWindow) -> None:
    win.show_about()
    win.run_diagnostics()
    names = labels(win.about)
    assert "Running as administrator" in names and "Elevation" not in names


def test_drive_filter_is_underline_tabs(qapp: QApplication) -> None:
    w = results_window(FakeBackend())
    tabs = w.results.chip_buttons
    assert all(b.property("kind") == "tab" and b.isCheckable() for b in tabs.values())
    assert all(b.focusPolicy() == Qt.FocusPolicy.TabFocus for b in tabs.values())
    assert tabs[""].isChecked() and not tabs["C:"].isChecked()  # the selected state
    tabs["C:"].click()
    assert tabs["C:"].isChecked() and not tabs[""].isChecked()
    assert w.results.tabbar.isVisibleTo(w.results)
    w.close()
    single = make_window(FakeBackend(data=space_data(single=True)))
    single.show_results(single.backend.data)  # type: ignore[attr-defined]
    assert not single.results.tabbar.isVisibleTo(single.results)
    single.close()


def test_status_marks_have_no_background(qapp: QApplication) -> None:
    from PySide6.QtGui import QImage, QPainter

    image = QImage(200, 24, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    p = QPainter(image)
    wd.draw_chip(p, QRectF(0, 0, 200, 24), "Safe · Browser cache", "safe", icon="safe")
    p.end()
    assert image.pixelColor(199, 1).alpha() == 0  # nothing painted behind the text
    assert image.pixelColor(199, 22).alpha() == 0
    assert wd.chip_width("x") < wd.chip_width("xxxx")
    assert wd.BAR_RADIUS * 2 < 8  # bars are never capsules


def test_detail_pane_starts_at_the_top_for_a_new_item(qapp: QApplication) -> None:
    w = results_window(FakeBackend())
    w.resize(1280, 640)
    w.show()
    QCoreApplication.processEvents()
    page = w.results
    bar = page.detail_scroll.verticalScrollBar()
    game = next(r.key for r in page.list_model.rows if r.title == "Cyberpunk 2077")
    page.select_key(game)
    QCoreApplication.processEvents()
    assert bar.maximum() > 0
    bar.setValue(bar.maximum())  # the user scrolled down this item's explanation
    page.select_key(next(r.key for r in page.list_model.rows if r.title == "Chrome cache"))
    pump(lambda: False, timeout=0.3)  # let the new content lay out
    assert bar.value() == 0
    page.bins[0].click()  # a filter change that keeps or changes the current row
    pump(lambda: False, timeout=0.3)
    assert bar.value() == 0
    w.close()


# --- responsiveness: rapid clicks on large results ------------------------------------------------

#: Generous bound for one interaction on the UI thread (the target is 50 ms; before the
#: fix, selecting a 3,000-member group took seconds). The best of a few tries is checked,
#: so a scheduler hiccup on a busy machine does not fail the test; an O(members) cost does.
UI_BUDGET_S = 0.1


def _best(action: Callable[[], None], tries: int = 3) -> float:
    best = float("inf")
    for _ in range(tries):
        start = time.perf_counter()
        action()
        QCoreApplication.processEvents()
        best = min(best, time.perf_counter() - start)
    return best


def large_window() -> MainWindow:
    from whereismygb.session.explain import Grade

    groups = [("pyc", 3000, Grade.CHECK, True, False), *BIG_GROUPS]
    backend = FakeBackend(data=big_space_data(groups=groups))
    w = make_window(backend)
    w.resize(1280, 820)
    w.show()
    w.show_results(backend.data)
    QCoreApplication.processEvents()
    return w


def test_rapid_interactions_on_a_large_result_stay_within_budget(qapp: QApplication) -> None:
    w = large_window()
    page = w.results
    model = w.results_model
    assert model is not None and len(model.view.items) == 4000
    rows = page.list_model.rows
    big = max(range(len(rows)), key=lambda n: len(rows[n].items))
    other = next(n for n, r in enumerate(rows) if not r.group and r.items[0].movable)
    assert len(rows[big].items) == 3000

    def select(n: int) -> Callable[[], None]:
        def run() -> None:
            page.list.setCurrentIndex(page.list_model.index(other if n == big else big))
            QCoreApplication.processEvents()
            page.list.setCurrentIndex(page.list_model.index(n))

        return run

    widths = iter(range(1000, 1400, 40))
    timings: dict[str, Callable[[], None]] = {
        "select the big group": select(big),
        "select a single row": select(other),
        "toggle the big group": lambda: page.toggle_row(rows[big].key),
        "toggle a single row": lambda: page.toggle_row(rows[other].key),
        "grade bin": page.bins[1].click,
        "drive tab": page.chip_buttons["C:"].click,
        "select all safe": page.safe_button.click,
        "clear": page.clear_button.click,
        "defaults": page.defaults.click,
        "resize": lambda: w.resize(next(widths), 760),
    }
    measured = {name: _best(action) for name, action in timings.items()}
    slow = {name: round(s * 1000) for name, s in measured.items() if s > UI_BUDGET_S}
    assert not slow, f"UI-thread interactions over {UI_BUDGET_S * 1000:.0f} ms: {slow}"
    # One item view for the members, not a widget per member.
    page.list.setCurrentIndex(page.list_model.index(page.list_model.row_of(rows[big].key)))
    assert page.detail.members.rowCount() == 3000
    from PySide6.QtCore import QEvent

    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)  # the old panes
    assert len(page.detail.findChildren(QtWidgets.QWidget)) < 100
    w.close()


def test_a_filter_click_builds_the_detail_pane_once(qapp: QApplication) -> None:
    w = results_window()
    page = w.results
    built: list[object] = []
    original = page.detail.show_view

    def counting(view: Any) -> None:
        built.append(view)
        original(view)

    page.detail.show_view = counting  # type: ignore[method-assign]
    page.bins[0].click()  # Safe: the current row (the game) is filtered out
    assert len(built) == 1 and page.detail.view is not None
    assert page.detail.view.key == page.current_key()
    built.clear()
    page.bins[0].click()  # every grade again: the current row stays, so does its pane
    assert built == []
    page.chip_buttons["D:"].click()  # the current row is on C: -> a new one, built once
    assert len(built) == 1
    w.close()


def test_rapid_drill_down_and_row_clicks_do_not_queue_work(qapp: QApplication) -> None:
    backend = FakeBackend()
    w, runner = deferred_window(backend)
    w.show_results(backend.data)
    page = w.results
    game = next(r.key for r in page.list_model.rows if r.title == "Cyberpunk 2077")
    other = next(r.key for r in page.list_model.rows if r.title == "Chrome cache")
    path = "D:\\SteamLibrary\\steamapps\\common\\Cyberpunk 2077"
    page.select_key(game)
    for n in range(50):  # a burst of "what's inside" and drill-down clicks
        assert page.detail.inside_button is not None
        page.detail.inside_button.click()
        w.inside_down(f"{path}\\sub{n}")
    assert len(runner.pending) == 1 and w.messages == []  # type: ignore[attr-defined]
    for _ in range(20):  # row changes while it loads: no task each, the late result dropped
        page.select_key(other)
        page.select_key(game)
    assert len(runner.pending) == 1
    runner.flush()
    assert backend.inside_of == [(UID_D, path)] and w.inside_stack == []
    assert page.detail.inside_anchor is None and w.busy is None
    w.close()


def test_open_folder_does_not_block_the_ui_thread(qapp: QApplication) -> None:
    release = threading.Event()
    calls: list[str] = []

    def slow_opener(path: str) -> None:
        calls.append(path)
        release.wait(5)
        if path.endswith("broken"):
            raise OSError(5, "Access is denied")

    w = make_window(FakeBackend(), opener=slow_opener, open_async=True)
    start = time.perf_counter()
    for _ in range(10):  # rapid clicks while Explorer has not answered
        w.open_path("C:\\x")
    assert time.perf_counter() - start < 1.0
    assert pump(lambda: len(calls) == 1)
    release.set()
    assert pump(lambda: not w._opening)
    assert calls == ["C:\\x"] and w.messages == []  # type: ignore[attr-defined]
    w.open_path("C:\\broken")
    assert pump(lambda: bool(w.messages))  # type: ignore[attr-defined]
    assert "denied" in w.messages[-1][1]  # type: ignore[attr-defined]
    w.close()


def test_busy_messages_are_never_stacked(win: MainWindow) -> None:
    shown: list[str] = []

    def notify(level: str, text: str) -> None:  # a modal box: clicks arrive while it is open
        shown.append(text)
        for _ in range(5):
            assert win._refuse_busy() is True

    win.notify = notify  # type: ignore[method-assign]
    win.busy = "history"
    assert win._refuse_busy() is True
    assert len(shown) == 1
    win.busy = None


def test_a_full_history_page_fills_quickly(qapp: QApplication) -> None:
    from fixtures.trash import NOW_S
    from whereismygb.trash.history import History, HistoryEntry

    entries = [
        HistoryEntry(
            NOW_S - k,
            f"{UID_C[:6]}:{k}",
            f"C:\\Users\\me\\AppData\\Local\\Temp\\folder-{k:04d}",
            "recycled",
            None,
            1024 * k,
            ("system.temp",),
            f"C:\\$Recycle.Bin\\S-1\\$R{k}",
            True,
        )
        for k in range(500)
    ]
    backend = FakeBackend()
    backend.history = lambda limit=500: History(entries, skipped=0)  # type: ignore[method-assign]
    w = make_window(backend)
    w.resize(1280, 820)
    w.show()
    start = time.perf_counter()
    w.nav.buttons["history"].click()
    QCoreApplication.processEvents()
    assert time.perf_counter() - start < 2.0  # was over 30 s (live ResizeToContents)
    table = w.history_page.table
    assert table.rowCount() == 500
    fm = QFontMetrics(table.font())
    texts = [table.item(r, 0).text() for r in range(500)]  # type: ignore[union-attr]
    assert table.columnWidth(0) >= max(fm.horizontalAdvance(t) for t in texts)
    assert _best(lambda: w.resize(1000, 700)) < UI_BUDGET_S
    w.close()


def test_member_and_confirmation_lists_paint_and_describe_their_rows(qapp: QApplication) -> None:
    w = results_window()
    w.resize(1280, 820)
    w.show()
    page = w.results
    model = w.results_model
    assert model is not None
    tox = next(r.key for r in page.list_model.rows if r.title == "Tox environments")
    page.select_key(tox)
    QCoreApplication.processEvents()
    view, members = page.detail.member_list, page.detail.members
    assert view is not None and view.height() == 2 * wd.MemberDelegate.HEIGHT + 2
    first = members.index(0)
    assert members.data(first, Qt.ItemDataRole.ToolTipRole).startswith("<qt>C:\\dev\\")
    assert members.data(first, Qt.ItemDataRole.DisplayRole).endswith("30.0 MB")
    assert members.data(members.index(9), Qt.ItemDataRole.DisplayRole) is None
    assert members.flags(members.index(9)) == Qt.ItemFlag.NoItemFlags
    assert members.rowCount(first) == 0
    for name in ("light", "dark"):
        w.apply_theme(name)
        page.select_key(tox)
        QCoreApplication.processEvents()
        assert page.detail.member_list is not None
        assert not page.detail.member_list.grab().isNull()
    model.set_item(f"{UID_C}:10", True)
    content = model.confirm([], None)
    dlg = ConfirmDialog(content, w)
    dlg.show()
    QCoreApplication.processEvents()
    assert not dlg.grab().isNull()
    rows = dlg.rows_model
    assert rows.data(rows.index(0), Qt.ItemDataRole.AccessibleTextRole).startswith("Safe: ")
    assert rows.data(rows.index(99), Qt.ItemDataRole.DisplayRole) is None
    assert rows.rowCount(rows.index(0)) == 0
    dlg.reject()
    dlg.deleteLater()
    w.apply_theme("light")
    w.close()


def test_locked_members_cannot_be_picked(qapp: QApplication) -> None:
    from whereismygb.gui.presenter import MemberView

    members = wd.MemberListModel()
    picked: list[tuple[str, bool]] = []
    members.on_toggle = lambda i, on: picked.append((i, on))
    rows = [
        MemberView("a", "A", "C:\\a", "1 MB", movable=False, checked=False),
        MemberView("b", "B", "C:\\b", "1 MB", movable=True, checked=False),
    ]
    members.set_rows(rows, lambda i: False, "en")
    locked, free = members.index(0), members.index(1)
    assert members.flags(locked) == Qt.ItemFlag.NoItemFlags
    assert members.data(locked, Qt.ItemDataRole.CheckStateRole) is None
    assert members.data(locked, Qt.ItemDataRole.AccessibleTextRole).endswith("cannot be moved")
    assert not members.setData(locked, Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole)
    assert not members.setData(
        members.index(7), Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole
    )
    assert members.data(locked, wd.MEMBER_ROLE) is rows[0]
    assert members.data(locked, Qt.ItemDataRole.FontRole) is None
    view = wd.MemberList()
    view.setModel(members)
    view.fit(2)
    view.resize(300, view.height())
    view.show()
    QCoreApplication.processEvents()
    for index in (locked, free):
        QTest.mouseClick(
            view.viewport(), Qt.MouseButton.LeftButton, pos=view.visualRect(index).center()
        )
    assert picked == []  # the view emits ``toggle``; nothing is connected to it here
    got: list[tuple[str, bool]] = []
    view.toggle.connect(lambda i, on: got.append((i, on)))
    QTest.mouseClick(
        view.viewport(), Qt.MouseButton.LeftButton, pos=view.visualRect(locked).center()
    )
    QTest.mouseDClick(
        view.viewport(), Qt.MouseButton.LeftButton, pos=view.visualRect(free).center()
    )
    QTest.mouseClick(
        view.viewport(), Qt.MouseButton.RightButton, pos=view.visualRect(free).center()
    )
    QTest.keyClick(view, Qt.Key.Key_Down)
    assert got and all(i == "b" for i, _ in got)  # the locked member never toggles
    assert not view.grab().isNull()
    members.changed()
    members.changed(["b", "zz"])
    members.set_rows([], lambda i: False)
    members.changed()  # nothing to repaint
    view.deleteLater()
