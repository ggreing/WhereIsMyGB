"""The AI parts of the GUI (DESIGN §10.5 〔AI GUI 결정〕, ADR-0001, ADR-0014), offscreen.

The window runs over ``fixtures.gui.FakeBackend`` and ``FakeAIService``: no model is
downloaded, no engine started, nothing is sent and no key reaches the Credential Manager.
AI work runs inline (``InlineRunner``) except in the tests of the daemon runner and of
closing during a run. ``SystemAIService`` is tested over the isolated data folder of
``conftest`` with fake keys, engine, backend and downloader.
"""

from __future__ import annotations

import dataclasses
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

from PySide6.QtCore import QCoreApplication, QModelIndex  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QPlainTextEdit  # noqa: E402

from fixtures.gui import (  # noqa: E402
    AI_ITEM,
    UID_C,
    UID_D,
    FakeAIService,
    FakeBackend,
    ai_result,
    consent_request,
    space_data,
)
from whereismygb.gui import app as gui_app  # noqa: E402
from whereismygb.gui import widgets as wd  # noqa: E402
from whereismygb.gui.aiservice import AIError, NullAIService, SystemAIService  # noqa: E402
from whereismygb.gui.aiview import cloud_consent, model_consent  # noqa: E402
from whereismygb.gui.aiwidgets import CloudConsentDialog, ModelConsentDialog  # noqa: E402
from whereismygb.gui.presenter import ResultsModel  # noqa: E402
from whereismygb.gui.tasks import DaemonRunner, InlineRunner  # noqa: E402
from whereismygb.gui.window import ConfirmDialog, MainWindow  # noqa: E402
from whereismygb.llm.runner import RunStatus  # noqa: E402
from whereismygb.llm.settings import AISettings  # noqa: E402
from whereismygb.session.space import SpaceView  # noqa: E402

ON = AISettings(enabled=True)


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    return gui_app.create_app([])


def make_window(
    ai: Any, backend: FakeBackend | None = None, *, ai_runner: Any = None, **kw: Any
) -> MainWindow:
    w = MainWindow(
        backend or FakeBackend(),
        runner=InlineRunner(),
        opener=lambda p: None,
        theme=kw.pop("theme", "light"),
        ai=ai,
        ai_runner=ai_runner if ai_runner is not None else InlineRunner(),
        **kw,
    )
    w.messages = []  # type: ignore[attr-defined]
    w.notify = lambda level, text: w.messages.append((level, text))  # type: ignore[attr-defined,method-assign]
    w.consents = []  # type: ignore[attr-defined]
    w.answer = False  # type: ignore[attr-defined]

    def consent(content: Any) -> bool:
        w.consents.append(content)  # type: ignore[attr-defined]
        return bool(w.answer)  # type: ignore[attr-defined]

    w.ask_ai_consent = consent  # type: ignore[method-assign]
    return w


@pytest.fixture
def close_all(qapp: QApplication) -> Iterator[list[MainWindow]]:
    windows: list[MainWindow] = []
    yield windows
    for w in windows:
        w.busy = None
        w.close()
        w.deleteLater()
    QCoreApplication.processEvents()


def results(w: MainWindow, data: Any = None) -> MainWindow:
    w.show_results(data if data is not None else w.backend.load_space([UID_C, UID_D]))  # type: ignore[attr-defined]
    return w


def texts(widget: Any) -> list[str]:
    out = [label.text() for label in widget.findChildren(QLabel)]
    out += [e.text() for e in widget.findChildren(QLineEdit)]
    out += [e.toPlainText() for e in widget.findChildren(QPlainTextEdit)]
    return out


def pump(cond: Callable[[], bool], timeout: float = 10.0) -> bool:
    end = time.monotonic() + timeout
    while not cond() and time.monotonic() < end:
        QCoreApplication.processEvents()
        time.sleep(0.005)
    return cond()


def model_state(m: ResultsModel) -> tuple[Any, ...]:
    return (
        [(r.key, r.grade, len(r.items)) for r in m.rows],
        [(i.id, i.grade, i.movable, i.preselected, i.bulk_ok) for i in m.view.items],
        m.selected,
        m.bulk_ok_ids(),
        [m.row_state(r.key) for r in m.rows],
        [b.size for b in m.bins()],
        m.selection_text(),
        [c.handle for c in m.confirmed()],
    )


# --- AI off ------------------------------------------------------------------------------------


def test_ai_off_shows_a_dismissible_notice_with_the_candidates(close_all: list) -> None:
    ai = FakeAIService()
    w = results(make_window(ai))
    close_all.append(w)
    strip = w.results.ai_strip
    assert strip.isVisibleTo(w.results)
    assert strip.label.text() == (
        "Large items the rules cannot explain: 1 (9.0 GB in total). Turn on AI "
        "sub-categories and WhereIsMyGB will guess what they are."
    )
    assert strip.settings_button.isVisibleTo(strip) and not strip.stop_button.isVisibleTo(strip)
    assert ai.calls == []  # nothing prepared, started or sent while AI is off
    strip.settings_button.click()
    assert w.stack.currentWidget() is w.settings_page
    assert w.nav.buttons["settings"].isChecked()
    w.show_results_page()
    strip.close_button.click()
    assert not strip.isVisibleTo(w.results)
    results(w)  # new results in the same session: still dismissed
    assert not w.results.ai_strip.isVisibleTo(w.results)


def test_ai_off_without_candidates_shows_nothing(close_all: list) -> None:
    data = space_data()
    view = data.view
    items = tuple(
        dataclasses.replace(i, subcategory_source="rule") if i.id == AI_ITEM else i
        for i in view.items
    )
    w = make_window(FakeAIService())
    close_all.append(w)
    results(w, dataclasses.replace(data, view=SpaceView(items, view.drives)))
    assert not w.results.ai_strip.isVisibleTo(w.results)


# --- AI on: rows, detail pane, the model -----------------------------------------------------


def test_ai_labels_update_only_their_row(close_all: list) -> None:
    ai = FakeAIService(current=ON)
    w = make_window(ai)
    close_all.append(w)
    resets: list[int] = []
    changed: list[tuple[int, int]] = []
    lm = w.results.list_model
    lm.modelReset.connect(lambda: resets.append(1))

    def on_changed(a: QModelIndex, b: QModelIndex, *_: Any) -> None:
        changed.append((a.row(), b.row()))

    lm.dataChanged.connect(on_changed)
    results(w)
    model = w.results_model
    assert model is not None
    key = model._row_of_item[AI_ITEM]
    n = lm.row_of(key)
    assert ai.calls == ["prepare", "run"] and ai.sent == [AI_ITEM]
    assert len(resets) == 1  # the list was built once, by show_model
    assert changed[-1] == (n, n)  # the AI result repainted its row only
    changed.clear()
    w.ai._result(w.ai.gen, ai_result(label="ml_model_or_dataset"))
    assert changed == [(n, n)] and len(resets) == 1
    assert lm.rows[n].advisory == "AI guess · AI model or dataset"
    w.ai._result(w.ai.gen, ai_result())
    row = lm.rows[n]
    assert row.advisory == "AI guess · Rebuildable cache"
    assert row.chip == "Needs a look"  # the grade alone; the AI label sits beside it
    assert "AI guess · Rebuildable cache" in lm.data(lm.index(n), 0)
    # the detail pane: the AI section with the fixed note
    w.results.select_key(key)
    pane = w.results.detail
    assert pane.ai_section is not None
    shown = texts(pane.ai_section)
    assert "AI guess (for reference)" in shown and "AI guess · Rebuildable cache" in shown
    assert "Grades and selections come from the rules. The AI only adds a description." in shown
    assert any("build cache" in s for s in shown)
    assert "added to 1 item(s)" in w.results.ai_strip.label.text()
    assert not w.grab().isNull()


def test_ai_results_never_change_grades_or_selection() -> None:
    data = space_data()
    # make one candidate movable too (an engine "unmatched" finding the user may check)
    view = data.view
    items = tuple(
        dataclasses.replace(i, subcategory_source="none") if i.id == f"{UID_C}:5" else i
        for i in view.items
    )
    model = ResultsModel(
        dataclasses.replace(data, view=SpaceView(items, view.drives)),
        "en",
        FakeBackend().status,
    )
    model.set_item(f"{UID_C}:5", True)
    before = model_state(model)
    keys = model.apply_advisory(
        [
            ai_result(AI_ITEM, "user_content_keep"),
            ai_result(f"{UID_C}:5", "regenerable_cache"),
            ai_result(f"{UID_C}:9", "regenerable_cache"),  # a rule item: ignored
            ai_result("nope:1", "regenerable_cache"),  # not listed: ignored
        ]
    )
    assert len(keys) == 2
    assert model_state(model) == before
    assert model.advised == {AI_ITEM, f"{UID_C}:5"}
    # the confirmation reads the rule items only
    content = model.confirm([], None)
    assert all("AI" not in r.title for r in content.rows)
    assert model.clear_advisory() == keys and not model.advised
    assert model_state(model) == before and all(not r.advisory for r in model.rows)


def test_confirm_dialog_never_shows_advisory_text(close_all: list) -> None:
    data = space_data()
    view = data.view
    items = tuple(
        dataclasses.replace(i, subcategory_source="none") if i.id == f"{UID_C}:5" else i
        for i in view.items
    )
    data = dataclasses.replace(data, view=SpaceView(items, view.drives))
    reason = "secret-model-reason-text"
    ai = FakeAIService(current=ON, results=[ai_result(f"{UID_C}:5", reason=reason)])
    w = results(make_window(ai, FakeBackend(data=data)), data)
    close_all.append(w)
    model = w.results_model
    assert model is not None and f"{UID_C}:5" in model.advised
    model.set_item(f"{UID_C}:5", True)
    seen: list[Any] = []
    w.ask_confirm = lambda content: seen.append(content) or False  # type: ignore[method-assign,func-returns-value]
    w.request_move()
    assert seen
    # every field of the confirmation content (rows included), not just the titles
    advised = model._advised[f"{UID_C}:5"]
    assert advised.advisory_label and advised.advisory_description
    content = repr(dataclasses.astuple(seen[0]))
    for needle in (advised.advisory_label, advised.advisory_description, reason):
        assert needle not in content
    assert "Python virtual environment" in content
    dialog = ConfirmDialog(seen[0], w)
    shown = texts(dialog)
    rows = dialog.rows_model
    shown += [str(rows.data(rows.index(n), wd.CONFIRM_ROLE)) for n in range(rows.rowCount())]
    joined = "\n".join(shown)
    for needle in ("AI guess", "Rebuildable cache", reason, "AI note", "confidence"):
        assert needle not in joined
    assert "Python virtual environment" in joined  # the rule title is there
    dialog.deleteLater()


# --- consent ---------------------------------------------------------------------------------


def test_cloud_runs_wait_for_consent(close_all: list) -> None:
    ai = FakeAIService(
        current=AISettings(enabled=True, provider="anthropic"), consent=consent_request()
    )
    w = make_window(ai)
    close_all.append(w)
    results(w)
    assert ai.calls == ["prepare"] and ai.sent == []  # declined (Cancel is the default)
    content = w.consents[0]  # type: ignore[attr-defined]
    assert content.title == "Send folder information to Claude (Anthropic)?"
    assert ("Sent to", "Claude (Anthropic) · api.anthropic.com") in content.rows
    assert ("Cost, at most", "$0.012 (your limit: $1.00)") in content.rows
    assert "<D:1a2b3c4d>" in content.payload
    assert w.results.ai_strip.label.text() == "Nothing was sent to the AI service."
    w.show_drives()
    w.show_results_page()  # not asked again until a setting changes
    assert ai.calls == ["prepare"]
    w.ai.invalidate()
    w.answer = True  # type: ignore[attr-defined]
    w.show_results_page()
    assert ai.calls == ["prepare", "prepare", "grant", "run"] and ai.sent == [AI_ITEM]


def test_consent_dialogs_default_to_cancel(close_all: list) -> None:
    w = make_window(FakeAIService())
    close_all.append(w)
    cloud = CloudConsentDialog(cloud_consent(consent_request(), "ko"), w)
    assert cloud.cancel_button.isDefault() and not cloud.confirm_button.isDefault()
    assert cloud.payload.isReadOnly() and "<D:1a2b3c4d>" in cloud.payload.toPlainText()
    assert cloud.confirm_button.text() == "보내기"
    status = FakeAIService(free=GB_SMALL).model_status()
    opened: list[str] = []
    dl = ModelConsentDialog(model_consent(status, "en"), opened.append, w)
    assert dl.cancel_button.isDefault() and not dl.confirm_button.isEnabled()
    assert "Not enough free space" in dl.problem.text()
    shown = texts(dl)
    for needle in ("Qwen3.5-2B · Q4_K_M", "1.2 GB", "Apache-2.0", "huggingface.co"):
        assert any(needle in s for s in shown), needle
    dl.page_button.click()
    assert opened == ["https://huggingface.co/unsloth/Qwen3.5-2B-GGUF"]
    for d in (cloud, dl):
        assert not d.grab().isNull()
        d.deleteLater()


GB_SMALL = 100 * 1024**2


# --- progress, stop, errors, pages -----------------------------------------------------------


def test_errors_are_one_plain_line_and_the_rest_works(close_all: list) -> None:
    ai = FakeAIService(current=ON, prepare_error=AIError("ai.engine.blocked", "winerror 4551"))
    w = results(make_window(ai))
    close_all.append(w)
    strip = w.results.ai_strip
    assert strip.label.text() == "The AI could not be used, so only the rule results are shown."
    assert strip.details_button.isVisibleTo(strip)
    strip.details_button.click()
    assert "Smart App Control" in strip.detail.text()
    assert w.results.move_button.isEnabled()  # the rules' results work as before
    # a missing model is a setting, not a failure
    ai.prepare_error = AIError("ai.engine.missing_model")
    w.ai.invalidate()
    w.show_drives()
    w.show_results_page()
    assert strip.label.text() == "The local AI model is not downloaded yet."
    assert strip.settings_button.isVisibleTo(strip) and not strip.details_button.isVisibleTo(strip)
    # a run that ends with an error code
    ai.prepare_error = None
    ai.status = RunStatus("error", error="auth", candidates=1)
    w.ai.invalidate()
    w.show_drives()
    w.show_results_page()
    assert "the API key was not accepted" in strip.detail.text()


def test_leaving_the_page_cancels_and_coming_back_restarts(close_all: list) -> None:
    ai = FakeAIService(current=ON, gate=threading.Event())
    w = make_window(ai, ai_runner=DaemonRunner(None))  # type: ignore[arg-type]
    close_all.append(w)
    results(w)
    assert pump(lambda: "run" in ai.calls)
    assert w.ai.running and "0/1" in w.results.ai_strip.label.text()
    w.show_drives()  # another page: cancelled at once, its late results are dropped
    assert not w.ai.running
    ai.gate.set()
    assert pump(lambda: not w.ai_runner.busy)
    assert w.results_model is not None and not w.results_model.advised
    w.show_results_page()  # back: runs again (the real service serves its cache)
    assert pump(lambda: w.results_model is not None and bool(w.results_model.advised))
    assert pump(lambda: not w.ai.running)
    assert ai.calls.count("run") == 2


def test_stop_button(close_all: list) -> None:
    ai = FakeAIService(current=ON, gate=threading.Event())
    w = make_window(ai, ai_runner=DaemonRunner(None))  # type: ignore[arg-type]
    close_all.append(w)
    results(w)
    assert pump(lambda: "run" in ai.calls)
    strip = w.results.ai_strip
    assert strip.stop_button.isVisibleTo(strip)
    strip.stop_button.click()
    assert strip.label.text() == "Stopping…"
    assert pump(lambda: not w.ai.running)
    assert strip.label.text() == "AI descriptions stopped (0 done)."
    w.show_drives()
    w.show_results_page()  # stopped by the user: not started again by itself
    assert ai.calls.count("run") == 1


def test_closing_during_a_run_does_not_wait_for_it(close_all: list) -> None:
    ai = FakeAIService(current=ON, gate=threading.Event())  # never opened by the test
    w = make_window(ai, ai_runner=DaemonRunner(None))  # type: ignore[arg-type]
    results(w)
    assert pump(lambda: "run" in ai.calls)
    started = time.monotonic()
    assert w.close()  # accepted at once: the AI never holds up closing
    assert time.monotonic() - started < 1.5
    assert w.closing and w.ai.closed and "shutdown" in ai.calls
    assert pump(lambda: not w.ai_runner.busy)  # the run saw the cancel and ended
    assert ai.sent == []
    w.deleteLater()
    QCoreApplication.processEvents()


def test_idle_check_never_during_a_run(close_all: list) -> None:
    ai = FakeAIService(current=ON)
    w = results(make_window(ai))
    close_all.append(w)
    w.ai.idle_tick()
    assert ai.calls[-1] == "idle"
    w.ai.running = True
    w.ai.idle_tick()
    assert ai.calls.count("idle") == 1
    w.ai.running = False
    w.finish_tasks(QCoreApplication.processEvents)
    assert "shutdown" in ai.calls


def test_turning_ai_off_removes_the_labels(close_all: list) -> None:
    ai = FakeAIService(current=ON)
    w = results(make_window(ai))
    close_all.append(w)
    assert w.results_model is not None and w.results_model.advised
    w.show_settings()
    w.settings_page.enable.click()
    assert ai.current.enabled is False
    w.show_results_page()
    assert not w.results_model.advised
    assert all(not r.advisory for r in w.results.list_model.rows)
    assert w.results.ai_strip.isVisibleTo(w.results)  # the notice again


def test_daemon_runner_delivers_on_the_gui_thread(qapp: QApplication) -> None:
    runner = DaemonRunner(None)  # type: ignore[arg-type]
    gui = threading.get_ident()
    seen: list[tuple[str, int, object]] = []
    runner.run(
        lambda progress: (progress(1), progress(2), "x")[-1],
        done=lambda v: seen.append(("done", threading.get_ident(), v)),
        failed=lambda e: seen.append(("failed", threading.get_ident(), e)),
        progress=lambda v: seen.append(("p", threading.get_ident(), v)),
    )
    assert runner.busy
    assert pump(lambda: not runner.busy)
    assert [s[0] for s in seen] == ["p", "p", "done"] and {s[1] for s in seen} == {gui}
    assert runner.wait(0)

    def boom(_p: Any) -> None:
        raise ValueError("x")

    runner.run(boom, done=lambda v: None, failed=lambda e: seen.append(("failed", 0, e)))
    assert pump(lambda: not runner.busy)
    assert isinstance(seen[-1][2], ValueError)


# --- the settings page -----------------------------------------------------------------------


def test_settings_page_defaults_and_changes(close_all: list) -> None:
    ai = FakeAIService()
    w = make_window(ai)
    close_all.append(w)
    w.show_settings()
    page = w.settings_page
    assert not page.enable.isChecked() and page.choices["bundled"].isChecked()
    assert page.local_panel.isVisibleTo(page) and not page.claude_panel.isVisibleTo(page)
    assert page.model_state.text() == "Not installed"
    assert page.download_button.isVisibleTo(page) and not page.remove_button.isVisibleTo(page)
    assert page.enable_hint.text().startswith("Adds an \u2018AI guess\u2019 description")
    page.enable.click()
    assert ai.current.enabled
    page.choices["anthropic"].click()
    assert ai.current.provider == "anthropic"
    assert page.claude_panel.isVisibleTo(page) and page.cost_panel.isVisibleTo(page)
    combo = page.claude_model
    assert combo.count() == 3 and combo.currentData() == "claude-opus-5-5"
    assert combo.itemText(0) == "Claude Opus 5.5 · $4 in / $20 out per 1M tokens"
    assert combo.itemText(2) == "Claude Haiku 5.5 · $0.10 in / $0.50 out per 1M tokens"
    combo.setCurrentIndex(1)
    combo.activated.emit(1)
    assert ai.current.model == "claude-sonnet-5-5"
    page.cost_cap.setValue(2.5)
    page.cost_cap.editingFinished.emit()
    assert ai.current.cost_cap_usd == 2.5 and ai.current.cost_cap_explicit
    page.choices["openai_compat"].click()
    assert ai.current.provider == "openai_compat" and ai.current.model is None
    page.base_url.setText("http://localhost:11434/v1")
    page.model_field.setText("qwen3:4b")
    page.model_field.editingFinished.emit()
    assert ai.current.base_url == "http://localhost:11434/v1" and ai.current.model == "qwen3:4b"
    for theme in ("dark", "light"):
        w.apply_theme(theme)
        assert not w.grab().isNull()


def test_api_keys_are_saved_but_never_shown(close_all: list) -> None:
    ai = FakeAIService(current=AISettings(provider="anthropic"))
    w = make_window(ai)
    close_all.append(w)
    w.show_settings()
    page = w.settings_page
    assert page.claude_key.echoMode() == QLineEdit.EchoMode.Password
    assert page.claude_key_status.text() == "No key saved"
    page.claude_key.setText("sk-ant-very-secret-123")
    page.save_key("anthropic")
    assert ai.keys == {"anthropic": "sk-ant-very-secret-123"}
    assert page.claude_key.text() == "" and page.claude_key_status.text() == "Saved"
    assert not any("very-secret" in s for s in texts(w))
    page.claude_key.setText("has a space")
    page.save_key("anthropic")
    assert page.claude_key_status.text() == "That does not look like an API key."
    page.delete_key("anthropic")
    assert ai.keys == {} and page.claude_key_status.text() == "No key saved"


def test_model_download_remove_and_location(close_all: list) -> None:
    ai = FakeAIService(partial=300 * 1024**2)
    w = make_window(ai)
    close_all.append(w)
    asked: list[Any] = []
    w.ask_model_download = lambda content: asked.append(content) or False  # type: ignore[method-assign,func-returns-value]
    w.show_settings()
    page = w.settings_page
    assert page.download_button.text() == "Continue download"
    assert page.remove_button.text() == "Delete model (frees 300.0 MB)"
    page.download_button.click()
    assert asked and "download" not in ai.calls  # declined: nothing downloaded
    rows = dict(asked[0].rows)
    assert rows["Licence"] == "Apache-2.0" and rows["Free space on C:"] == "200.0 GB"
    w.ask_model_download = lambda content: True  # type: ignore[method-assign]
    page.download_button.click()
    assert ai.calls.count("download") == 1
    assert page.model_state.text() == "Installed · 1.2 GB"
    assert page.model_message.text() == "The AI model is ready."
    assert not page.progress_row.isVisibleTo(page) and not page.download_button.isVisibleTo(page)
    page.remove_button.click()
    assert "remove" in ai.calls and page.model_state.text() == "Not installed"
    assert page.model_message.text() == "The AI model was deleted (1.2 GB freed)."
    # download errors are plain messages
    ai.download_error = AIError("ai.model.checksum")
    page.download_button.click()
    assert page.model_message.text() == "The downloaded AI model was damaged and was deleted."
    # another location (a parent folder), checked before it is saved
    w.pick_folder = lambda title: "D:\\nowhere"  # type: ignore[method-assign]
    page.move_button.click()
    assert page.model_message.text() == "This folder cannot hold the AI model."
    w.pick_folder = lambda title: "C:\\AI"  # type: ignore[method-assign]
    page.move_button.click()
    assert ai.current.model_dir == "C:\\AI"


def test_download_progress_and_cancel_on_close(qapp: QApplication) -> None:
    gate = threading.Event()

    class Slow(FakeAIService):
        def download_model(self, progress: Any, cancel: threading.Event) -> None:
            progress(10, 100)
            while not cancel.is_set() and not gate.is_set():
                time.sleep(0.01)
            from whereismygb.gui.aiservice import AIError as E

            raise E("ai.model.cancelled")

    ai = Slow()
    w = make_window(ai, ai_runner=DaemonRunner(None))  # type: ignore[arg-type]
    w.ask_model_download = lambda content: True  # type: ignore[method-assign]
    w.show_settings()
    page = w.settings_page
    page.download_button.click()
    assert pump(lambda: page.progress_bar.value() == 100)
    assert page.progress_label.text() == "10 B of 100 B"
    assert page.progress_row.isVisibleTo(page) and not page.download_button.isEnabled()
    page.cancel_download()
    assert pump(lambda: not page.downloading)
    assert page.model_message.text() == "The download was stopped. It can continue later."
    page.download_button.click()
    assert pump(lambda: page.downloading and page.progress_bar.value() == 100)
    assert w.close()  # closing cancels the download, never waits for it
    assert page._download_cancel is not None and page._download_cancel.is_set()
    assert pump(lambda: not w.ai_runner.busy)
    w.deleteLater()
    QCoreApplication.processEvents()


def test_korean_settings_and_strip(close_all: list) -> None:
    ai = FakeAIService()
    w = results(make_window(ai, FakeBackend(lang="ko")))
    close_all.append(w)
    assert w.nav.buttons["settings"].text() == "설정"
    assert w.results.ai_strip.label.text().startswith("규칙이 설명하지 못하는 큰 항목 1개")
    w.show_settings()
    page = w.settings_page
    assert page.enable.text() == "AI 세부 분류 사용"
    assert page.enable_hint.text() == (
        "규칙이 설명하지 못하는 100 MB 이상 항목에 \u2018AI 추정\u2019 설명을 붙여요. "
        "등급과 선택은 바뀌지 않아요."
    )
    assert [b.label for b in page.choices.values()] == [
        "내 PC에서 (내장 AI, 기본)",
        "Claude (내 API 키)",
        "OpenAI 호환 서버 (고급)",
    ]


def test_null_service_window_has_no_disk_access(qapp: QApplication) -> None:
    w = MainWindow(FakeBackend(), runner=InlineRunner(), opener=lambda p: None, theme="light")
    assert isinstance(w.ai_service, NullAIService)
    w.show_settings()
    w.settings_page.enable.click()
    assert w.ai_service.settings().enabled  # in memory only
    w.close()
    w.deleteLater()


# --- SystemAIService (isolated data folder, fakes for everything outside it) ----------------


class Keys:
    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    def get_key(self, provider: str) -> str | None:
        return self.store.get(provider)

    def has_key(self, provider: str) -> bool:
        return provider in self.store

    def set_key(self, provider: str, key: str) -> None:
        if not key.strip() or " " in key.strip():
            raise ValueError("bad")
        self.store[provider] = key.strip()

    def delete_key(self, provider: str) -> bool:
        return self.store.pop(provider, None) is not None


class FakeEngine:
    def __init__(self, exe: Path | None, model: Path | None) -> None:
        self.exe, self.model = exe, model
        self.calls: list[str] = []

    def start(self) -> Any:
        from whereismygb.llm.engine import EngineHandle

        self.calls.append("start")
        return EngineHandle("http://127.0.0.1:1", "k")

    def touch(self) -> None:
        self.calls.append("touch")

    def check_idle(self) -> bool:
        self.calls.append("check_idle")
        return False

    def stop(self) -> None:
        self.calls.append("stop")


def system_service(**kw: Any) -> tuple[SystemAIService, dict[str, Any]]:
    seen: dict[str, Any] = {"engines": []}

    def engine_factory(exe: Path | None, model: Path | None) -> FakeEngine:
        e = FakeEngine(exe, model)
        seen["engines"].append(e)
        return e

    service = SystemAIService(
        keys=kw.pop("keys", Keys()),
        engine_factory=engine_factory,
        engine_exe=kw.pop("engine_exe", lambda: None),
        ram=lambda: 16 * 1024**3,
        free_space=lambda p: 50 * 1024**3,
        sdk=lambda: True,
        **kw,
    )
    return service, seen


def test_system_service_settings_persist_and_status_creates_nothing() -> None:
    from whereismygb.core.appdirs import resolve_dirs

    service, _ = system_service()
    data = resolve_dirs().data
    status = service.model_status()
    assert not status.installed and status.spec.id == "qwen3.5-2b-q4_k_m"
    assert status.folder == str(data / "models") and status.free_bytes == 50 * 1024**3
    assert not data.exists()  # reading the status never creates a folder
    assert service.settings() == AISettings()
    service.save_settings(AISettings(enabled=True, provider="anthropic", cost_cap_usd=3.0))
    again, _ = system_service()
    assert again.settings().enabled and again.settings().cost_cap_usd == 3.0
    assert not (data / "models").exists()
    assert again.check_model_folder("relative\\path") == "ai.model.unsafe_location"


def test_system_service_download_and_remove(tmp_path: Path) -> None:
    from whereismygb.core.appdirs import resolve_dirs
    from whereismygb.llm.models import DEFAULT_MODEL

    calls: list[Any] = []

    def downloader(spec: Any, folder: Path, **kw: Any) -> Path:
        calls.append((spec.id, folder))
        kw["progress"](1, 2)
        (folder / spec.file).write_bytes(b"GGUF")
        return folder / spec.file

    service, seen = system_service(downloader=downloader)
    progress: list[tuple[int, int]] = []
    service.download_model(lambda a, b: progress.append((a, b)), threading.Event())
    folder = resolve_dirs().data / "models"
    assert calls == [(DEFAULT_MODEL.id, folder)] and progress == [(1, 2)]
    assert (folder / ".whereismygb-owned").is_file()  # claimed only now
    assert service.remove_model() == 4
    assert not (folder / DEFAULT_MODEL.file).exists()

    def failing(spec: Any, folder: Path, **kw: Any) -> Path:
        from whereismygb.llm.models import ModelError

        raise ModelError("no_space", "needs more")

    service, _ = system_service(downloader=failing)
    with pytest.raises(AIError) as info:
        service.download_model(lambda a, b: None, threading.Event())
    assert info.value.key == "ai.model.no_space"


def test_system_service_prepare_errors_are_message_keys() -> None:
    service, _ = system_service()
    view = SpaceView((), ())
    service.save_settings(AISettings(enabled=True))
    with pytest.raises(AIError) as info:
        service.prepare(view, "en")
    assert info.value.key == "ai.engine.missing_model"
    service.save_settings(AISettings(enabled=True, provider="anthropic"))
    with pytest.raises(AIError) as info:
        service.prepare(view, "en")
    assert info.value.key == "ai.error.no_key"
    service.save_settings(AISettings(enabled=True, provider="openai_compat"))
    with pytest.raises(AIError) as info:
        service.prepare(view, "en")
    assert info.value.key == "ai.error.config"
    service.save_settings(
        AISettings(
            enabled=True, provider="openai_compat", base_url="https://x.example/v1", model="m"
        )
    )
    with pytest.raises(AIError) as info:
        service.prepare(view, "en")
    assert info.value.key == "ai.status.unknown_price"


def _demo_scan() -> SpaceView:
    """A fabricated D: scan in the isolated cache folder (path strings only)."""
    from collections import Counter

    from fixtures.drive_db import write_tree
    from fixtures.system import make_ctx
    from fixtures.trees import TreeBuilder
    from whereismygb.core.appdirs import app_dirs
    from whereismygb.rules.loader import load_builtin_rules
    from whereismygb.session.space import load_space
    from whereismygb.store import queries
    from whereismygb.store.schema import SCAN_DB_NAME, open_scan_db

    catalog = [r for r in load_builtin_rules() if "windows" in r.platforms]
    db = app_dirs().cache / SCAN_DB_NAME
    b = TreeBuilder("D:\\")
    b.f("Work/ProjectX/renders/a.mp4", alloc=2 * 1024**3)
    b.f("Tools/Thing/blob.pak", alloc=1024**3)
    write_tree(db, b.build(), make_ctx(r"C:\Users\alice", scan_root="D:\\"), catalog)
    conn = open_scan_db(db, readonly=True)
    try:
        uid = queries.completed_scans(conn)[0].scan_uid
    finally:
        conn.close()
    return load_space(db, [uid], rules={r.id: r for r in catalog}, lang="en", processes=Counter)


class LocalBackend:
    name = "bundled"
    model = "qwen3.5-2b-q4_k_m"
    host = "127.0.0.1"
    max_batch = 1
    strict_schema = False

    def __init__(self) -> None:
        from whereismygb.llm.privacy import EndpointClass

        self.endpoint_class = EndpointClass.BUNDLED
        self.requests = 0

    def classify(self, request: Any) -> Any:
        from whereismygb.llm.backend import Reply

        self.requests += 1
        return Reply('{"label": "regenerable_cache", "confidence": "med", "reason": "x"}')

    def estimate_cost(self, i: int, o: int) -> float | None:
        return None


def _install_fake_model() -> Path:
    from whereismygb.core.appdirs import app_dirs
    from whereismygb.llm.models import DEFAULT_MODEL

    folder = app_dirs().data / "models"
    folder.mkdir(exist_ok=True)
    (folder / ".whereismygb-owned").write_text(
        (app_dirs().data / ".whereismygb-owned").read_text(encoding="utf-8"), encoding="utf-8"
    )
    path = folder / DEFAULT_MODEL.file
    with path.open("wb") as fh:
        fh.truncate(DEFAULT_MODEL.size)  # sparse: the right size, no real model
    return path


def test_system_service_bundled_engine_starts_only_for_a_cache_miss(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from whereismygb.gui import aiservice
    from whereismygb.llm.models import DEFAULT_MODEL

    verified: list[Path] = []
    monkeypatch.setattr(aiservice, "verify_model", lambda p, s, c=None: verified.append(p) or True)
    backend = LocalBackend()
    made: list[dict[str, Any]] = []

    def factory(settings: AISettings, **kw: Any) -> Any:
        made.append(kw)
        return backend

    service, seen = system_service(backend_factory=factory)
    path = _install_fake_model()
    service.save_settings(AISettings(enabled=True))
    # nothing to describe: the engine is not started
    prepared = service.prepare(SpaceView((), ()), "en")
    assert seen["engines"] == [] and made == [] and prepared.backend.name == "bundled"
    if sys.platform != "win32":
        return
    view = _demo_scan()
    # a damaged model file is never started
    monkeypatch.setattr(aiservice, "verify_model", lambda p, s, c=None: False)
    with pytest.raises(AIError) as info:
        service.prepare(view, "en")
    assert info.value.key == "ai.model.checksum" and seen["engines"] == []
    monkeypatch.setattr(aiservice, "verify_model", lambda p, s, c=None: verified.append(p) or True)
    cancel = threading.Event()
    prepared = service.prepare(view, "en", cancel)
    engine = seen["engines"][0]
    assert engine.calls == ["start"] and engine.model == path and verified == [path]
    assert made[0]["engine_model_id"] == DEFAULT_MODEL.id and made[0]["cancel"] is cancel
    status = service.run(prepared, view, "en", lambda r: None, threading.Event())
    assert status.code == "done" and backend.requests >= 1
    service.check_idle()
    assert engine.calls[-1] == "check_idle"
    # everything is cached now: the next visit does not start the engine again
    service.shutdown()
    assert engine.calls[-1] == "stop"
    again = service.prepare(view, "en")
    assert len(seen["engines"]) == 1 and engine.calls.count("start") == 1
    results: list[Any] = []
    assert service.run(again, view, "en", results.append, threading.Event()).code == "done"
    assert results and all(r.source == "cache" for r in results)


class Remote:
    name = "anthropic"
    model = "claude-opus-5-5"
    host = "api.anthropic.com"
    origin = "https://api.anthropic.com:443"
    max_batch = 25
    strict_schema = True

    def __init__(self, cost: float = 0.0) -> None:
        from whereismygb.llm.privacy import EndpointClass

        self.endpoint_class = EndpointClass.REMOTE
        self.requests: list[Any] = []
        self._key = "sk-ant-x"
        self.cost = cost

    def classify(self, request: Any) -> Any:
        from whereismygb.llm.backend import Reply, Usage

        self.requests.append(request)
        return Reply('{"items": []}', usage=Usage(10, 10, self.cost))

    def estimate_cost(self, i: int, o: int) -> float | None:
        return (i * 4 + o * 20) / 1e6


@pytest.mark.skipif(sys.platform != "win32", reason="Windows paths and catalog")
def test_system_service_never_sends_without_consent() -> None:
    """Over a real (fabricated) scan: a remote backend gets a consent request with the
    masked first request, and ``run`` sends nothing until the consent is recorded."""
    view = _demo_scan()
    backend = Remote()
    keys = Keys()
    keys.store["anthropic"] = "sk-ant-x"
    service, _ = system_service(backend_factory=lambda s, **kw: backend, keys=keys)
    service.save_settings(AISettings(enabled=True, provider="anthropic"))
    prepared = service.prepare(view, "en")
    c = prepared.consent
    assert c is not None and c.host == "api.anthropic.com" and c.items >= 1
    assert c.origin == "https://api.anthropic.com:443" and c.sends_key
    assert "ProjectX" not in c.payload and "<D:" in c.payload  # masked, as sent
    assert c.estimate_usd is not None and c.estimate_usd > 0 and c.cost_cap_usd == 1.0
    assert service.run(prepared, view, "en", lambda r: None, threading.Event()).code == (
        "no_consent"
    )
    assert backend.requests == []  # nothing left the PC
    service.grant_consent(prepared)
    status = service.run(prepared, view, "en", lambda r: None, threading.Event())
    assert status.code == "done" and len(backend.requests) == 1
    assert service.prepare(view, "en").consent is None  # asked once per endpoint
    # another origin (scheme, host or port) needs its own consent
    backend.origin = "https://api.anthropic.com:8443"
    assert service.prepare(view, "en").consent is not None


@pytest.mark.skipif(sys.platform != "win32", reason="Windows paths and catalog")
def test_system_service_keeps_one_cost_guard_per_endpoint() -> None:
    """Spending is counted for the app session: a revisit (a new run) never resets it."""
    view = _demo_scan()
    backend = Remote(cost=0.999)  # more than the worst case of the request: still counted
    keys = Keys()
    keys.store["anthropic"] = "sk-ant-x"
    service, _ = system_service(backend_factory=lambda s, **kw: backend, keys=keys)
    service.save_settings(AISettings(enabled=True, provider="anthropic"))
    prepared = service.prepare(view, "en")
    service.grant_consent(prepared)
    first = service.run(prepared, view, "en", lambda r: None, threading.Event())
    assert first.code == "done" and first.cost_usd == pytest.approx(0.999)
    # a second run (the page visited again, nothing cached: the reply had no items)
    second = service.run(service.prepare(view, "en"), view, "en", lambda r: None, threading.Event())
    assert second.code == "cost_cap" and len(backend.requests) == 1


def test_openai_compat_keys_belong_to_one_server_address(close_all: list) -> None:
    ai = FakeAIService(current=AISettings(provider="openai_compat", base_url=None, model="m"))
    w = make_window(ai)
    close_all.append(w)
    w.show_settings()
    page = w.settings_page
    assert not page.openai_key.isEnabled()
    assert page.openai_key_status.text().startswith("Enter the server address first")
    page.base_url.setText("https://one.example/v1")
    page.base_url.editingFinished.emit()
    page.openai_key.setText("sk-one")
    page.save_key("openai_compat")
    assert ai.keys == {"openai_compat/https://one.example:443": "sk-one"}
    assert page.openai_key_status.text() == "Saved"
    page.base_url.setText("http://other.example:8080/v1")
    page.base_url.editingFinished.emit()
    assert page.openai_key_status.text() == "No key saved"  # the key stays with its address


def test_model_location_cannot_change_while_a_model_is_there(close_all: list) -> None:
    ai = FakeAIService(installed=True)
    w = make_window(ai)
    close_all.append(w)
    picked: list[str] = []
    w.pick_folder = lambda title: picked.append(title) or "C:\\AI"  # type: ignore[method-assign,func-returns-value]
    w.show_settings()
    page = w.settings_page
    assert not page.move_button.isEnabled() and page.move_hint.isVisibleTo(page)
    assert page.move_hint.text() == "Delete the model first to keep it somewhere else."
    page.move_model()
    assert picked == [] and ai.current.model_dir is None
    page.remove_button.click()
    assert page.move_button.isEnabled() and not page.move_hint.isVisibleTo(page)


def test_moved_items_are_not_sent_to_the_ai(close_all: list) -> None:
    data = space_data()
    view = data.view
    items = tuple(
        dataclasses.replace(i, subcategory_source="none") if i.id == f"{UID_C}:5" else i
        for i in view.items
    )
    data = dataclasses.replace(data, view=SpaceView(items, view.drives))
    ai = FakeAIService(current=ON)
    w = make_window(ai, FakeBackend(data=data))
    close_all.append(w)
    w.moved_ids.add(f"{UID_C}:5")
    results(w, data)
    sent_view = ai.views[-1]
    assert f"{UID_C}:5" not in {i.id for i in sent_view.items}
    assert AI_ITEM in {i.id for i in sent_view.items}
    assert ai.cancels[-1] is not None  # the run's cancel event reaches the backend


def test_consent_screen_says_a_key_is_sent() -> None:
    content = cloud_consent(consent_request(sends_key=True), "en")
    assert ("API key", "Sent with every request (to this address only)") in content.rows
    assert all(label != "API key" for label, _ in cloud_consent(consent_request(), "en").rows)
