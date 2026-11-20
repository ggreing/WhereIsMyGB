"""Runs the advisory AI labeller for the results page (DESIGN §10.5 〔AI GUI 결정〕,
ADR-0001, ADR-0014).

:class:`AIController` belongs to the window. It never decides anything about a row: it
asks the ``AIService`` to prepare and run on the window's AI runner (daemon threads), and
hands each result to ``ResultsModel.apply_advisory``, which only replaces display items;
the results page then repaints just the rows that changed.

* AI **off** and there are items the rules cannot explain: a quiet notice line with
  "Open settings" (closable for the session). Labels shown earlier are removed.
* AI **on**: after the results are shown, ``prepare`` over the view without the items
  moved in this session (engine start only when something is not cached, backend with the
  run's cancel event, consent check; nothing is sent) then, after the user's consent
  where one is needed (Cancel is the default), ``run``; a slim line shows ``k/N`` with
  "Stop". Cached results arrive at once. Leaving the results page, new results and
  closing the app cancel the run; coming back starts it again (cached results reappear
  instantly). Errors become one plain line; the rules' results stay as they are.
* A ``QTimer`` asks the service to stop the local engine once it has been idle (never
  during a run); closing stops it (on a daemon thread with a short wait: the engine's
  Job Object ends it with the app anyway).
"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QObject, QTimer

from whereismygb.llm.runner import AIResult, RunStatus
from whereismygb.locales import tr

from .aiservice import AIError, AIService, Prepared, cap_for
from .aiview import (
    HIDDEN,
    StripView,
    cloud_consent,
    error_strip,
    notice_strip,
    progress_strip,
    status_strip,
)
from .tasks import TaskRunner

if TYPE_CHECKING:
    from .presenter import ResultsModel
    from .window import MainWindow

__all__ = ["AIController"]


class AIController(QObject):
    """See module docstring."""

    #: How often the idle engine check runs.
    IDLE_CHECK_MS = 60_000
    #: How long closing waits for the engine to stop.
    SHUTDOWN_WAIT_S = 2.0

    def __init__(self, win: MainWindow, service: AIService, runner: TaskRunner) -> None:
        super().__init__(win)
        self.win = win
        self.service = service
        self.runner = runner
        self.model: ResultsModel | None = None
        self.gen = 0
        """Bumped for new results and on close: older results are dropped."""
        self.epoch = 0
        """Bumped when a setting or key changes: a finished run may start again."""
        self.cancel_event: threading.Event | None = None
        self.running = False
        self.stopping = False
        self.done = 0
        self.total = 0
        self.settled: tuple[int, Any, int] | None = None
        """``(model id, settings, epoch)`` of the last run that ended (not cancelled)."""
        self.dismissed = False
        """The AI-off notice was closed: not shown again in this session."""
        self.closed = False
        self.strip = HIDDEN
        self.timer = QTimer(self)
        self.timer.setInterval(self.IDLE_CHECK_MS)
        self.timer.timeout.connect(self.idle_tick)
        self.timer.start()

    @property
    def lang(self) -> str:
        return self.win.lang

    def _show(self, view: StripView) -> None:
        self.strip = view
        self.win.results.ai_strip.show_view(view)

    # -- results and pages ---------------------------------------------------------------

    def results_changed(self, model: ResultsModel) -> None:
        """New results: whatever ran for the old ones stops and is ignored."""
        self.stop(quiet=True)
        self.model = model
        self.done = 0
        self.settled = None
        self._show(HIDDEN)

    def page_changed(self, on_results: bool) -> None:
        if on_results:
            self.maybe_start()
        else:
            self.stop(quiet=True)

    def invalidate(self) -> None:
        """A setting, a key or the model changed: the next visit runs again."""
        self.epoch += 1

    def maybe_start(self) -> None:
        model = self.model
        if model is None or self.closed:
            return
        s = self.service.settings()
        if not s.enabled:
            if model.advised:
                self.win.results.ai_rows_changed(model.clear_advisory())
            self.settled = None
            count, size = model.ai_candidates()
            self._show(HIDDEN if self.dismissed else notice_strip(count, size, self.lang))
            return
        if self.running:
            return
        token = (id(model), s, self.epoch)
        if self.settled == token:
            return
        count, _size = model.ai_candidates()
        if count == 0:
            self.settled = token
            self._show(HIDDEN)
            return
        self._start(model, token, min(count, cap_for(s.provider)))

    # -- a run ---------------------------------------------------------------------------

    def _start(self, model: ResultsModel, token: tuple[int, Any, int], total: int) -> None:
        self.gen += 1
        gen = self.gen
        cancel = threading.Event()
        self.cancel_event = cancel
        self.running = True
        self.stopping = False
        self.done = 0
        self.total = total
        service, view, lang = self.service, model.ai_view(), self.lang
        self._show(progress_strip(0, 0, lang))
        self.runner.run(
            lambda _progress: service.prepare(view, lang, cancel),
            done=lambda prepared: self._prepared(gen, token, prepared, cancel),
            failed=lambda exc: self._failed(gen, token, exc),
        )

    def _prepared(
        self,
        gen: int,
        token: tuple[int, Any, int],
        prepared: Prepared,
        cancel: threading.Event,
    ) -> None:
        if gen != self.gen or self.model is None:
            return
        if cancel.is_set():
            self._ended(gen, token, RunStatus("cancelled"))
            return
        self.total = prepared.candidates
        if prepared.consent is not None:
            agreed = self.win.ask_ai_consent(cloud_consent(prepared.consent, self.lang))
            if gen != self.gen:
                return
            if cancel.is_set():
                self._ended(gen, token, RunStatus("cancelled"))
                return
            if not agreed:  # nothing is sent; not asked again until a setting changes
                self.running = False
                self.cancel_event = None
                self.settled = token
                self._show(
                    StripView(
                        "message", tr(self.lang, "gui.ai.declined"), settings=True, close=True
                    )
                )
                return
        service, view, lang = self.service, self.model.ai_view(), self.lang

        def task(progress: Any) -> RunStatus:
            if prepared.consent is not None:
                service.grant_consent(prepared)
            return service.run(prepared, view, lang, progress, cancel)

        self._show(progress_strip(0, self.total, lang))
        self.runner.run(
            task,
            done=lambda status: self._ended(gen, token, status),
            failed=lambda exc: self._failed(gen, token, exc),
            progress=lambda result: self._result(gen, result),
        )

    def _result(self, gen: int, result: object) -> None:
        model = self.model
        if gen != self.gen or model is None or not isinstance(result, AIResult):
            return
        self.done += 1
        keys = model.apply_advisory([result])
        if keys:
            self.win.results.ai_rows_changed(keys)
        if self.running and not self.stopping:
            self._show(progress_strip(self.done, self.total, self.lang))

    def _ended(self, gen: int, token: tuple[int, Any, int], status: RunStatus) -> None:
        if gen != self.gen:
            return
        self.running = False
        self.stopping = False
        self.cancel_event = None
        self.settled = token  # cancelled runs only end here after "Stop": not again
        self._show(status_strip(status, self.done, self.lang))

    def _failed(self, gen: int, token: tuple[int, Any, int], exc: BaseException) -> None:
        if gen != self.gen:
            return
        self.running = False
        self.stopping = False
        self.cancel_event = None
        self.settled = token
        if not isinstance(exc, AIError):
            exc = AIError("ai.status.internal", type(exc).__name__)
        self._show(error_strip(exc, self.lang))

    # -- user actions --------------------------------------------------------------------

    def stop(self, *, quiet: bool = False) -> None:
        """Ask the running labeller to stop (between requests). ``quiet`` (another page,
        new results, AI turned off): the run is abandoned at once and its later results
        are dropped (they are in the cache: the next visit shows them instantly). Else
        (the "Stop" button) the line says so until the run has ended."""
        cancel = self.cancel_event
        if cancel is None or not self.running:
            return
        cancel.set()
        if quiet:
            self.gen += 1
            self.running = False
            self.stopping = False
            self.cancel_event = None
            return
        self.stopping = True
        self._show(progress_strip(self.done, self.total, self.lang, stopping=True))

    def close_strip(self) -> None:
        if self.strip.kind == "notice":
            self.dismissed = True
        self._show(HIDDEN)

    # -- the engine ----------------------------------------------------------------------

    def idle_tick(self) -> None:
        if self.running or self.closed:
            return
        service = self.service
        self.runner.run(
            lambda _progress: service.check_idle(),
            done=lambda _r: None,
            failed=lambda _e: None,
        )

    def shutdown(self) -> None:
        """Closing: cancel, drop later results and stop the engine (bounded wait)."""
        if self.closed:
            return
        self.closed = True
        self.timer.stop()
        if self.cancel_event is not None:
            self.cancel_event.set()
        self.gen += 1
        stopper = threading.Thread(
            target=self._stop_engine, name="whereismygb-ai-stop", daemon=True
        )
        stopper.start()
        stopper.join(self.SHUTDOWN_WAIT_S)

    def _stop_engine(self) -> None:
        try:
            self.service.shutdown()
        except Exception:  # the Job Object ends the engine with the app anyway
            return
