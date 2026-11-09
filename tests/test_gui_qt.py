"""Qt smoke tests of the GUI with ``QT_QPA_PLATFORM=offscreen`` (DESIGN §10.5).

The window runs over ``fixtures.gui.FakeBackend``: no scan, no Recycle Bin, no registry.
Tasks run inline (``InlineRunner``) except in the few tests of the real ``QThread``
runner (delivery, ``wait``, closing, ``finish_tasks``). Modal dialogs are replaced
through the window's ``notify`` / ``ask_confirm`` hooks, so nothing ever blocks. The end
of the session is tested by calling the native event filter with real ``MSG`` layouts
(and one message posted to this thread's own queue), with a recording ``ShutdownBlock``
and ``MoveMutex`` (no block reason or mutex is created). Skipped where PySide6 (or its Qt
libraries) cannot be imported.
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
    Qt,
)
from PySide6.QtWidgets import QApplication, QDialogButtonBox  # noqa: E402

from fixtures.gui import UID, FakeBackend, results_data  # noqa: E402
from storage_advisor.core.errors import LockBusyError, StadvError  # noqa: E402
from storage_advisor.gui import app as gui_app  # noqa: E402
from storage_advisor.gui.backend import CleanStatus  # noqa: E402
from storage_advisor.gui.presenter import ConfirmContent  # noqa: E402
from storage_advisor.gui.shutdown import (  # noqa: E402
    MOVE_MUTEX_NAME,
    MoveMutex,
    ShutdownBlock,
)
from storage_advisor.gui.tasks import InlineRunner, ThreadRunner  # noqa: E402
from storage_advisor.gui.window import ConfirmDialog, MainWindow, error_text  # noqa: E402
from storage_advisor.trash.service import CleanRefusedError  # noqa: E402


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
    w = MainWindow(backend, runner=InlineRunner(), opener=kw.pop("opener", lambda p: None))
    w.messages = []  # type: ignore[attr-defined]
    w.notify = lambda level, text: w.messages.append((level, text))  # type: ignore[attr-defined,method-assign]
    return w


def pump(cond: Callable[[], bool], timeout: float = 10.0) -> bool:
    end = time.monotonic() + timeout
    while not cond() and time.monotonic() < end:
        QCoreApplication.processEvents()
        time.sleep(0.005)
    return cond()


def test_window_basics(win: MainWindow, qapp: QApplication) -> None:
    assert win.windowTitle() == "Storage Advisor"
    assert win.stack.currentWidget() is win.home
    labels = [b.text() for b in win.home.suggestion_buttons]
    assert labels[0].startswith("Downloads\n") and "C:\\dev" in labels[1]
    assert not win.home.last.isVisible()
    assert qapp.style().name().casefold() == "fusion"
    assert not qapp.windowIcon().isNull()


def test_results_default_checks_are_safe_only(win: MainWindow) -> None:
    win.show_results(results_data())
    page = win.results
    assert win.stack.currentWidget() is page
    checked = Qt.CheckState.Checked
    states = {fid: page.tree_item(fid).checkState(0) for fid in (1, 2, 3, 4, 5)}  # type: ignore[union-attr]
    assert {f for f, s in states.items() if s == checked} == {1, 2}
    # rows that are not in the pool have no check box at all
    for item, row in page.all_rows():
        flagged = bool(item.flags() & Qt.ItemFlag.ItemIsUserCheckable)
        assert flagged is row.checkable
        if not row.checkable:
            assert page.tree_item(row.finding_id or -1) is None
    assert page.group_item("g3") is None  # REVIEW-only group: no group check box
    assert page.selection.text() == "Selected: 2 items, about 2.0 KB freed"
    assert page.move_button.isEnabled()
    assert page.summary.text().startswith("4.9 KB can be cleaned")
    assert (
        page.commands.rowCount() == 1 and page.commands.item(0, 0).text() == "docker system prune"
    )  # type: ignore[union-attr]


def test_clicks_follow_the_model(win: MainWindow) -> None:
    win.show_results(results_data())
    page = win.results
    review = page.tree_item(4)
    assert review is not None
    review.setCheckState(0, Qt.CheckState.Checked)  # explicit click on a REVIEW item
    assert win.results_model is not None and win.results_model.is_checked(4)
    group = page.group_item("g2")
    assert group is not None and group.checkState(0) == Qt.CheckState.PartiallyChecked
    group.setCheckState(0, Qt.CheckState.Checked)  # adds the bulk item (3) only
    assert win.results_model.selected == frozenset({1, 2, 3, 4})
    assert group.checkState(0) == Qt.CheckState.Checked
    group.setCheckState(0, Qt.CheckState.Unchecked)  # all bulk checked: clears the group
    assert win.results_model.selected == frozenset({1, 2})
    page.clear_button.click()
    assert not page.move_button.isEnabled()
    page.defaults.click()
    assert win.results_model.selected == frozenset({1, 2})


def test_elevated_banner_disables_the_move_button(qapp: QApplication) -> None:
    w = make_window(FakeBackend(status=CleanStatus(True, True)))
    w.show_results(results_data())
    assert not w.results.move_button.isEnabled()
    texts = [
        w.results.banners.itemAt(i).widget().findChild(QtWidgets.QLabel).text()  # type: ignore[union-attr]
        for i in range(w.results.banners.count())
    ]
    assert any("administrator" in t for t in texts)
    asked: list[ConfirmContent] = []
    w.ask_confirm = lambda c: asked.append(c) or True  # type: ignore[method-assign]
    w.request_move()
    assert asked == [] and w.backend.executed == []  # type: ignore[attr-defined]
    home_texts = [w.home.banners.itemAt(i).widget() for i in range(w.home.banners.count())]
    assert home_texts  # the home page shows the banner too
    w.close()


def test_stale_scan_disables_the_move_button(win: MainWindow) -> None:
    win.show_results(results_data(stale=True))
    assert not win.results.move_button.isEnabled()


def test_confirm_dialog_content_and_default_cancel(qapp: QApplication) -> None:
    w = make_window(FakeBackend())
    w.show_results(results_data())
    assert w.results_model is not None
    content = w.results_model.confirm(w.backend.capacity(w.results_model.selected_items()), 1)
    dlg = ConfirmDialog(content, w)
    assert dlg.windowTitle() == "Move to the Recycle Bin?"
    assert dlg.cancel_button.isDefault() and not dlg.move_button.isDefault()
    texts = [label.text() for label in dlg.note_labels]
    assert any("restore them from the Recycle Bin" in t for t in texts)
    assert any("after 1 day(s)" in t for t in texts)
    assert dlg.acknowledge is None and dlg.move_button.isEnabled()
    dlg.reject()
    big = make_window(FakeBackend())
    big.show_results(results_data(big=True))
    assert big.results_model is not None
    big_content = big.results_model.confirm([], None)
    bdlg = ConfirmDialog(big_content, big)
    assert bdlg.acknowledge is not None and not bdlg.move_button.isEnabled()
    bdlg.acknowledge.setChecked(True)
    assert bdlg.move_button.isEnabled()
    role = bdlg.findChild(QDialogButtonBox).buttonRole(bdlg.cancel_button)  # type: ignore[union-attr]
    assert role == QDialogButtonBox.ButtonRole.RejectRole
    for x in (dlg, bdlg):
        x.deleteLater()
    w.close()
    big.close()


def test_move_flow(win: MainWindow) -> None:
    backend: FakeBackend = win.backend  # type: ignore[assignment]
    win.show_results(results_data())
    asked: list[ConfirmContent] = []
    win.ask_confirm = lambda c: asked.append(c) is None and False  # type: ignore[method-assign]
    win.request_move()
    assert len(asked) == 1 and backend.executed == []  # cancelled: nothing moved
    win.ask_confirm = lambda c: True  # type: ignore[method-assign]
    win.request_move()
    assert backend.executed == [[f"{UID[:6]}:1", f"{UID[:6]}:2"]]
    page = win.executing
    assert win.stack.currentWidget() is page
    assert page.table.topLevelItemCount() == 2
    assert page.table.topLevelItem(0).text(0) == "Moved"  # type: ignore[union-attr]
    assert page.home_button.isEnabled() and win.busy is None
    assert win.last_report is not None and win.last_report.summary.recycled == 2
    page.history_button.click()
    assert win.stack.currentWidget() is win.history_page
    assert win.history_page.table.rowCount() == 1
    assert "1 malformed audit lines skipped" in win.history_page.info.text()
    assert "after 30 day(s)" in win.history_page.storage_sense.text()


def banner_texts(layout: Any) -> list[str]:
    return [
        layout.itemAt(i).widget().findChild(QtWidgets.QLabel).text() for i in range(layout.count())
    ]


def test_refused_run_is_not_completed(qapp: QApplication) -> None:
    """CleanRefusedError (elevated, scan too old) reaches the page: "Not completed", the
    progress bar is not at 100 % and nothing claims success."""
    for code, text in (
        ("elevated", "Running as administrator"),
        ("scan_too_old", "older than 24 hours"),
    ):
        w = make_window(FakeBackend(refuse=CleanRefusedError(code, code=code)))
        w.show_results(results_data())
        w.ask_confirm = lambda c: True  # type: ignore[method-assign]
        w.request_move()
        page = w.executing
        assert page.title.text() == "Not completed"
        assert page.bar.value() == 0 and page.bar.maximum() == 2
        assert any(text in t for t in banner_texts(page.banners))
        assert page.table.topLevelItemCount() == 0
        assert w.busy is None and page.home_button.isEnabled()
        w.close()


def test_interrupted_move_shows_the_unfinished_state(qapp: QApplication) -> None:
    from storage_advisor.trash.model import ItemResult, Outcome, Reason

    handle = f"{UID[:6]}:1"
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
    w = make_window(backend)
    w.show_results(results_data())
    w.ask_confirm = lambda c: True  # type: ignore[method-assign]
    w.request_move()
    page = w.executing
    assert page.title.text() == "Not completed"
    texts = banner_texts(page.banners)
    assert any("check the Recycle Bin" in t for t in texts)
    assert not any("deleted permanently" in t for t in texts)
    assert any("The move stopped" in t for t in texts)
    first = page.table.topLevelItem(0)
    assert first is not None and "check the Recycle Bin" in first.text(2)
    assert page.bar.value() == 2 and page.bar.maximum() == 2  # two reported, then the error
    w.close()


def test_timeout_with_the_target_gone_is_not_a_permanent_delete(qapp: QApplication) -> None:
    from storage_advisor.trash.model import ItemResult, Outcome, Reason

    handle = f"{UID[:6]}:2"
    backend = FakeBackend(
        outcomes={
            handle: lambda it: ItemResult(it, Outcome.TIMEOUT, Reason.TIMEOUT, target_present=False)
        }
    )
    w = make_window(backend)
    w.show_results(results_data())
    w.ask_confirm = lambda c: True  # type: ignore[method-assign]
    w.request_move()
    page = w.executing
    assert page.title.text() == "Done"
    texts = banner_texts(page.banners)
    assert any("check the Recycle Bin" in t for t in texts)
    assert not any("deleted permanently" in t for t in texts)
    w.close()


def test_scan_flow_and_sync_root_refusal(win: MainWindow) -> None:
    backend: FakeBackend = win.backend  # type: ignore[assignment]
    backend.problems["C:\\Users\\me\\OneDrive"] = "sync_root"
    backend.problems["\\\\server\\share"] = "remote"
    win.start_scan("C:\\Users\\me\\OneDrive")
    assert backend.scans == [] and win.messages[-1][0] == "warning"  # type: ignore[attr-defined]
    assert "sync folder" in win.messages[-1][1]  # type: ignore[attr-defined]
    win.start_scan("\\\\server\\share")
    assert backend.scans == []
    assert win.messages[-1][1] == "Network and mapped drives are never scanned."  # type: ignore[attr-defined]
    win.home.suggestion_buttons[1].click()  # C:\dev
    assert backend.scans == ["C:\\dev"]
    assert win.stack.currentWidget() is win.results
    assert win.results_model is not None and win.results_model.selected == frozenset({1, 2})


def test_scan_failures(qapp: QApplication) -> None:
    w = make_window(FakeBackend(fail_scan=LockBusyError("busy", code="lock_busy")))
    w.start_scan("C:\\dev")
    assert w.stack.currentWidget() is w.home
    assert w.messages[-1][0] == "error" and "Another Storage Advisor" in w.messages[-1][1]  # type: ignore[attr-defined]
    w.backend.fail_scan = StadvError("stopped", code="cancelled")  # type: ignore[attr-defined]
    w.start_scan("C:\\dev")
    assert w.messages[-1] == ("info", "The scan was cancelled; nothing was saved.")  # type: ignore[attr-defined]
    w.close()


def test_scan_page_progress_and_cancel(win: MainWindow) -> None:
    from storage_advisor.core.models import ScanProgress

    win.scanning.start("C:\\dev")
    win._scan_progress(ScanProgress(2, 3, 0, 4096, 0, 1.0, current="C:\\dev\\x"))
    assert win.scanning.counts.text() == "2 folders, 3 files, 4.0 KB"
    win._scan_progress("judging")
    assert win.scanning.speed.text() == "Applying the rules..."
    win._cancel = threading.Event()
    win.cancel_scan()
    assert win._cancel.is_set() and not win.scanning.cancel.isEnabled()


def test_last_scan_button_and_load_errors(qapp: QApplication) -> None:
    from fixtures.gui import scan_row

    backend = FakeBackend(last=scan_row())
    w = make_window(backend)
    assert not w.home.last.isHidden() and "C:\\work" in w.home.last.text()
    w.home.last.click()
    assert w.stack.currentWidget() is w.results

    def broken(scan_uid: str | None = None) -> Any:
        raise StadvError("no scan", code="no_scan")

    backend.load_results = broken  # type: ignore[method-assign]
    w.show_home()
    w.open_results(None)
    assert "There is no scan yet" in w.messages[-1][1]  # type: ignore[attr-defined]
    w.close()


def test_about_and_diagnostics(win: MainWindow) -> None:
    win.home.about_button.click()
    assert win.stack.currentWidget() is win.about
    win.about.run_button.click()
    assert win.about.tree.topLevelItemCount() == 1
    section = win.about.tree.topLevelItem(0)
    assert section is not None and section.isFirstColumnSpanned()
    assert section.text(0)  # the spanned column carries the section title
    assert win.about.summary.text() == "1 OK, 1 WARN, 0 FAIL, 0 INFO"
    win.go_back()
    assert win.stack.currentWidget() is win.home


def test_copy_command_and_open_in_explorer(qapp: QApplication) -> None:
    opened: list[str] = []
    w = make_window(FakeBackend(), opener=opened.append)
    w.show_results(results_data())
    w.results.copy_command("docker system prune")
    assert QApplication.clipboard().text() == "docker system prune"
    assert "Copied" in w.results.copied.text()
    item = w.results.tree_item(1)
    w.results.tree.setCurrentItem(item)
    assert w.results.open_button.isEnabled()
    w.results.open_button.click()
    assert opened == ["C:\\work\\a\\__pycache__"]
    w.results.tree.setCurrentItem(w.results.tree.topLevelItem(0))  # a group row
    assert not w.results.open_button.isEnabled()
    w.close()


def test_close_is_refused_while_moving(win: MainWindow) -> None:
    win.busy = "execute"
    assert not win.close()
    assert "Please wait" in win.messages[-1][1]  # type: ignore[attr-defined]
    win.busy = None


def test_korean_window(qapp: QApplication) -> None:
    w = make_window(FakeBackend(lang="ko"))
    w.show_results(results_data())
    assert w.results.move_button.text() == "휴지통으로 옮기기..."
    assert w.results.summary.text().startswith("정리 가능")
    w.close()


def test_error_text() -> None:
    assert error_text(StadvError("x", code="remote"), "en").startswith("Network")
    assert error_text(StadvError("x", code="not_one_scan"), "ko").startswith("선택한 항목이")
    assert error_text(StadvError("bad\u0007 thing", code="other"), "en") == "bad? thing"
    assert error_text(OSError(5, "Access is denied"), "en") == "Access is denied"
    assert error_text(RuntimeError(), "en") == "RuntimeError"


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
        from storage_advisor.gui.window import ShellSelect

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
    from storage_advisor.gui.window import select_in_explorer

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
    from storage_advisor.gui.window import select_in_explorer

    monkeypatch.setenv("SYSTEMROOT", "C:\\Windows")

    def broken(path: str) -> None:
        raise OSError("no shell")

    launched: list[str] = []
    select_in_explorer("C:\\dev\\a,b\\x y", shell=broken, launch=launched.append)
    assert launched == ['"C:\\Windows\\explorer.exe" /select,"C:\\dev\\a,b\\x y"']
    with pytest.raises(OSError, match="unusual"):
        select_in_explorer('C:\\a"b', shell=broken, launch=launched.append)
    assert len(launched) == 1


def test_open_path_reports_errors(win: MainWindow) -> None:
    def broken(path: str) -> None:
        raise OSError(2, "The system cannot find the file specified")

    win.opener = broken
    win.open_path("C:\\gone")
    assert win.messages[-1] == ("warning", "The system cannot find the file specified")  # type: ignore[attr-defined]


def test_shell_select_load_matches_the_platform() -> None:
    import sys

    from storage_advisor.gui.window import ShellSelect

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
    w.run_diagnostics()
    assert backend.started.wait(5)
    assert w.close() is False  # the task is still running: close is postponed
    assert accepted == [False] and not w.isVisible() and w.runner.busy and w.closing
    backend.release.set()
    assert pump(lambda: accepted[-1:] == [True])
    assert not w.runner.busy
    assert w.messages == []  # type: ignore[attr-defined]  # no popup after closing
    assert w.about.summary.text() == "Checking..."  # the late failure did not touch the UI


def test_closing_while_moving_is_refused(win: MainWindow) -> None:
    win.busy = "execute"
    assert not win.close()
    assert not win.closing
    win.busy = None


def test_history_and_diagnostics_wait_for_other_tasks(win: MainWindow) -> None:
    backend: FakeBackend = win.backend  # type: ignore[assignment]
    win.busy = "scan"
    win.show_history()
    assert backend.calls == [] and "still running" in win.history_page.info.text()
    win.show_about()
    win.run_diagnostics()
    assert backend.calls == [] and "still running" in win.about.summary.text()
    win.start_scan("C:\\dev")
    win.open_results(None)
    assert backend.scans == []
    assert win.messages[-1] == (
        "info",
        "Another task is still running. Try again when it has finished.",
    )  # type: ignore[attr-defined]
    win.busy = None
    win.run_diagnostics()
    assert backend.calls == ["diagnostics"] and win.busy is None


def test_tooltips_and_message_boxes_are_plain_text(win: MainWindow) -> None:
    from storage_advisor.gui.window import tip

    assert tip("<b>x</b> & y\nz") == "<qt>&lt;b&gt;x&lt;/b&gt; &amp; y<br>z</qt>"
    assert tip("") == ""
    win.show_results(results_data())
    item = win.results.tree_item(1)
    assert item is not None and item.toolTip(1) == tip("C:\\work\\a\\__pycache__")
    box = win.message_box("error", "<b>not bold</b>")
    assert box.textFormat() == Qt.TextFormat.PlainText and box.text() == "<b>not bold</b>"
    assert box.icon() == QtWidgets.QMessageBox.Icon.Critical
    assert win.message_box("info", "x").icon() == QtWidgets.QMessageBox.Icon.Information
    box.deleteLater()


def test_about_opens_bundled_or_tag_pinned_documents(qapp: QApplication) -> None:
    from storage_advisor import __version__

    opened: list[str] = []
    w = MainWindow(
        FakeBackend(), runner=InlineRunner(), url_opener=lambda u: opened.append(u.toString())
    )
    w.about.doc_buttons["lgpl"].click()
    w.about.doc_buttons["notices"].click()
    assert opened[0].endswith(f"/blob/v{__version__}/packaging/licenses/LGPL-3.0.txt")
    assert opened[1].endswith(f"/blob/v{__version__}/THIRD_PARTY_NOTICES.md")
    w.close()


def test_scan_warnings_are_localized(qapp: QApplication) -> None:
    from storage_advisor.core.models import Notice
    from storage_advisor.gui import window as window_module

    data = results_data()
    outcome = FakeBackend().scan(
        "C:\\dev", progress=lambda p: None, cancel=threading.Event(), on_phase=lambda p: None
    )
    outcome.preflight.warnings = (Notice("media_unknown", "storage medium unknown"),)  # type: ignore[attr-defined]
    noted = window_module._with_scan_notes(data, outcome, "ko")
    assert noted.warnings == ("저장 장치 종류를 알 수 없어 폴더를 하나씩 스캔했습니다.",)


def test_real_confirm_dialog_enter_cancels(qapp: QApplication) -> None:
    from PySide6.QtCore import QTimer
    from PySide6.QtTest import QTest

    w = make_window(FakeBackend())
    w.show_results(results_data())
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

    from storage_advisor import __version__
    from storage_advisor.gui import backend as gui_backend

    def touched(*args: object, **kwargs: object) -> Any:
        raise AssertionError("smoke mode touched the disk")

    monkeypatch.setattr(gui_backend, "suggest_folders", touched)
    monkeypatch.setattr(gui_backend, "open_scan_db", touched)
    monkeypatch.setattr(gui_backend, "run_scan", touched)
    monkeypatch.setattr(gui_app, "_set_app_id", touched)  # the smoke path returns earlier
    out = tmp_path / "smoke.json"
    assert gui_app.main(["--lang", "en", "--smoke-out", str(out)]) == 0
    info = json.loads(out.read_text(encoding="utf-8"))
    assert info["smoke"] == "ok" and info["version"] == __version__
    assert info["frozen"] is False and info["window_title"] == "Storage Advisor"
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
    monkeypatch.setattr(sys, "executable", str(tmp_path / "StorageAdvisor.exe"))
    out = tmp_path / "smoke.json"
    assert gui_app.smoke("ko", str(out)) == 0
    info = json.loads(out.read_text(encoding="utf-8"))
    assert info["frozen"] is True
    assert info["documents_found"] == ["lgpl", "license", "notices"]


def test_smoke_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("STADV_GUI_SMOKE", raising=False)
    assert gui_app._smoke_args([]) == (False, None)
    assert gui_app._smoke_args(["--smoke"]) == (True, None)
    assert gui_app._smoke_args(["--smoke-out", "a.json"]) == (True, "a.json")
    assert gui_app._smoke_args(["--smoke-out=b.json"]) == (True, "b.json")
    assert gui_app._smoke_args(["--smoke-out"]) == (False, None)
    monkeypatch.setenv("STADV_GUI_SMOKE", "1")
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

    from storage_advisor.gui.shutdown import NATIVE_WINDOW_MESSAGE, WM_QUERYENDSESSION

    f = gui_app.session_end_filter(win)
    query = _msg(WM_QUERYENDSESSION)
    other = _msg(0x0010)  # WM_CLOSE
    ptr = ctypes.addressof
    for busy in (None, "scan", "load", "history", "diagnostics"):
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

    from storage_advisor.gui.shutdown import NATIVE_WINDOW_MESSAGE, message_id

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
    from storage_advisor.trash.model import ItemResult, Outcome

    block = _Block()
    during: list[bool] = []

    def recycled(it: Any) -> ItemResult:
        during.append(block.block.active and block.mutex.active)
        return ItemResult(it, Outcome.RECYCLED, recycle_path="C:\\$Recycle.Bin\\S-1\\$R1")

    backend = FakeBackend(outcomes={f"{UID[:6]}:1": recycled})
    w = _blocked_window(backend, block)
    w.show_results(results_data())
    w.ask_confirm = lambda c: True  # type: ignore[method-assign]
    w.request_move()
    hwnd = int(w.winId())
    reason = "Storage Advisor is moving items to the Recycle Bin. Wait until it finishes."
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
    w.backend.refuse = CleanRefusedError("elevated", code="elevated")  # type: ignore[attr-defined]
    w.request_move()
    assert [c[0] for c in block.calls] == ["create", "mutex", "destroy", "close"]
    block.calls.clear()
    w.backend.refuse = None  # type: ignore[attr-defined]
    w.backend.fail_execute = RuntimeError("stopped")  # type: ignore[attr-defined]
    w.request_move()
    assert [c[0] for c in block.calls] == ["create", "mutex", "destroy", "close"]
    w.close()
    ko = _Block()
    k = _blocked_window(FakeBackend(lang="ko"), ko)
    k.show_results(results_data())
    k.ask_confirm = lambda c: True  # type: ignore[method-assign]
    k.request_move()
    assert ko.calls[0][2].startswith("Storage Advisor가 항목을 휴지통으로 옮기는 중입니다")
    k.close()


def test_no_shutdown_block_outside_a_native_windows_window(win: MainWindow) -> None:
    # offscreen tests: the default block and mutex never call user32 or kernel32
    assert not win.shutdown_block.enabled and not win.move_mutex.enabled
    win.show_results(results_data())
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
    w.run_diagnostics()
    start = time.monotonic()
    assert w.close() is True and accepted == [True]
    assert time.monotonic() - start < 2.0
    assert pump(lambda: not w.runner.busy)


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
    w.start_scan("C:\\dev")
    assert w.messages[-1] == (  # type: ignore[attr-defined]
        "error",
        "The scan could not run: There is not enough space on the disk",
    )
    w.backend.error = StadvError("stopped", code="cancelled")  # type: ignore[attr-defined]
    w.start_scan("C:\\dev")
    assert w.messages[-1] == ("info", "The scan was cancelled; nothing was saved.")  # type: ignore[attr-defined]
    w.backend.error = LockBusyError("busy", code="lock_busy")  # type: ignore[attr-defined]
    w.start_scan("C:\\dev")
    assert w.messages[-1][0] == "error"  # type: ignore[attr-defined]
    assert "Another Storage Advisor" in w.messages[-1][1]  # type: ignore[attr-defined]
    w.close()


def test_confirm_dialog_shows_both_sizes(qapp: QApplication) -> None:
    w = make_window(FakeBackend())
    w.show_results(results_data())
    assert w.results_model is not None
    dlg = ConfirmDialog(w.results_model.confirm([], None), w)
    texts = [label.text() for label in dlg.size_labels]
    assert texts[0].startswith("Size in the Recycle Bin: 8.0 KB")
    assert texts[1].startswith("Expected to free: about 2.0 KB")
    assert "about 2.0 KB freed" in w.results.selection.text()  # the same figure
    assert all(label.textFormat() == Qt.TextFormat.PlainText for label in dlg.size_labels)
    assert dlg.cancel_button.isDefault()
    dlg.deleteLater()
    w.close()
