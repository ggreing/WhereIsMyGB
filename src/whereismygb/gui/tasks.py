"""Background work for the GUI (DESIGN §10.5): scans, plans and moves never run on the
Qt GUI thread.

:class:`ThreadRunner` runs each task on its own ``QThread``. The task gets a ``progress``
callable it may call from any thread (the scanner's worker threads included); progress,
the result and any exception are delivered to callbacks **on the GUI thread** through a
relay ``QObject`` that lives there (queued connections), so widgets are only ever touched
from the GUI thread. The task thread's event loop is quit from the task thread itself
(direct connection), so :meth:`ThreadRunner.wait` returns as soon as the task has ended,
even while the GUI thread is blocked in it. The recycle-bin executor keeps its own STA
thread for COM (``trash.shellop``); the task thread only calls ``trash.service.execute``.

:class:`InlineRunner` runs the task synchronously; tests use it to drive the window
without threads.

:class:`DaemonRunner` runs the AI work (labeller, engine, model download) on Python daemon
threads that never hold up closing; see its docstring.
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable
from typing import Any, Protocol

from PySide6.QtCore import QObject, Qt, QThread, Signal, Slot

__all__ = ["DaemonRunner", "InlineRunner", "Progress", "Task", "TaskRunner", "ThreadRunner"]

Progress = Callable[[object], None]
Task = Callable[[Progress], object]


class TaskRunner(Protocol):
    def run(
        self,
        task: Task,
        *,
        done: Callable[[Any], None],
        failed: Callable[[BaseException], None],
        progress: Callable[[Any], None] | None = None,
    ) -> None: ...

    @property
    def busy(self) -> bool: ...

    def wait(self, msecs: int) -> bool: ...

    def when_idle(self, callback: Callable[[], None]) -> None: ...


class _Worker(QObject):
    done = Signal(object)
    failed = Signal(object)
    progress = Signal(object)

    def __init__(self, task: Task) -> None:
        super().__init__()
        self._task = task

    @Slot()
    def run(self) -> None:
        try:
            result = self._task(self.progress.emit)
        except BaseException as exc:  # handed to the GUI thread, which shows it
            self.failed.emit(exc)
        else:
            self.done.emit(result)


class _Relay(QObject):
    """Lives on the GUI thread: its slots run there."""

    def __init__(
        self,
        done: Callable[[Any], None],
        failed: Callable[[BaseException], None],
        progress: Callable[[Any], None] | None,
        finished: Callable[[_Relay], None],
        parent: QObject,
    ) -> None:
        super().__init__(parent)
        self._done = done
        self._failed = failed
        self._progress = progress
        self._finished = finished
        self.thread_obj: QThread | None = None
        self.worker: _Worker | None = None

    @Slot(object)
    def on_done(self, value: object) -> None:
        self._done(value)

    @Slot(object)
    def on_failed(self, exc: object) -> None:
        self._failed(exc if isinstance(exc, BaseException) else RuntimeError(str(exc)))

    @Slot(object)
    def on_progress(self, value: object) -> None:
        if self._progress is not None:
            self._progress(value)

    @Slot()
    def on_thread_finished(self) -> None:
        self._finished(self)


class ThreadRunner:
    """Runs tasks on ``QThread`` s owned by ``parent`` (see module docstring)."""

    def __init__(self, parent: QObject) -> None:
        self._parent = parent
        self._active: list[_Relay] = []
        self._idle: list[Callable[[], None]] = []

    @property
    def busy(self) -> bool:
        return bool(self._active)

    def run(
        self,
        task: Task,
        *,
        done: Callable[[Any], None],
        failed: Callable[[BaseException], None],
        progress: Callable[[Any], None] | None = None,
    ) -> None:
        thread = QThread()
        worker = _Worker(task)
        worker.moveToThread(thread)
        relay = _Relay(done, failed, progress, self._forget, self._parent)
        relay.thread_obj, relay.worker = thread, worker
        worker.done.connect(relay.on_done)
        worker.failed.connect(relay.on_failed)
        worker.progress.connect(relay.on_progress)
        # Direct: ``quit`` runs on the task thread itself (QThread.quit is thread-safe). The
        # QThread object lives on the GUI thread, so a queued quit would wait for the GUI
        # event loop, and ``wait`` (closing, session end) would block until its timeout.
        direct = Qt.ConnectionType.DirectConnection
        worker.done.connect(thread.quit, direct)
        worker.failed.connect(thread.quit, direct)
        thread.started.connect(worker.run)
        thread.finished.connect(relay.on_thread_finished)
        self._active.append(relay)
        thread.start()

    def _forget(self, relay: _Relay) -> None:
        if relay in self._active:
            self._active.remove(relay)
        if relay.thread_obj is not None:
            # ``finished`` is emitted just before the thread ends: let it end before the
            # QThread object can be released.
            relay.thread_obj.wait()
        if relay.worker is not None:
            relay.worker.deleteLater()
        relay.deleteLater()
        if not self._active:
            callbacks, self._idle = self._idle, []
            for callback in callbacks:
                callback()

    def when_idle(self, callback: Callable[[], None]) -> None:
        """Call ``callback`` (on the GUI thread) once no task runs any more."""
        if self._active:
            self._idle.append(callback)
        else:
            callback()

    def wait(self, msecs: int) -> bool:
        """Wait for every running task's thread; False if one is still running."""
        ok = True
        for relay in list(self._active):
            if relay.thread_obj is not None:
                ok = relay.thread_obj.wait(msecs) and ok
        return ok


class _DaemonRelay(QObject):
    """Lives on the GUI thread; its signals are emitted from a daemon thread, so Qt queues
    them to its slots here (the receiver's thread decides at emit time)."""

    done = Signal(object)
    failed = Signal(object)
    progress = Signal(object)

    def __init__(
        self,
        done: Callable[[Any], None],
        failed: Callable[[BaseException], None],
        progress: Callable[[Any], None] | None,
        finished: Callable[[_DaemonRelay], None],
        parent: QObject,
    ) -> None:
        super().__init__(parent)
        self._done_cb = done
        self._failed_cb = failed
        self._progress_cb = progress
        self._finished = finished
        self.done.connect(self.on_done)
        self.failed.connect(self.on_failed)
        self.progress.connect(self.on_progress)

    @Slot(object)
    def on_done(self, value: object) -> None:
        self._finished(self)
        self._done_cb(value)

    @Slot(object)
    def on_failed(self, exc: object) -> None:
        self._finished(self)
        self._failed_cb(exc if isinstance(exc, BaseException) else RuntimeError(str(exc)))

    @Slot(object)
    def on_progress(self, value: object) -> None:
        if self._progress_cb is not None:
            self._progress_cb(value)


class DaemonRunner:
    """Runs tasks on Python **daemon** threads that never hold up closing the app (DESIGN
    §10.5 〔AI GUI 결정〕): the AI labeller, the local engine and the model download. Such a
    task touches no data the app needs to finish writing (``state.db`` writes are single
    short transactions, a model download keeps its ``.part`` to resume), so the window
    closes without waiting for it; tasks are told to stop through their own cancel event.
    Results and progress reach the GUI thread through a relay ``QObject`` (queued). Several
    tasks may run at once; none of them takes the window's ``busy`` slot."""

    def __init__(self, parent: QObject) -> None:
        self._parent = parent
        self._active: list[_DaemonRelay] = []
        self._idle: list[Callable[[], None]] = []

    @property
    def busy(self) -> bool:
        return bool(self._active)

    def run(
        self,
        task: Task,
        *,
        done: Callable[[Any], None],
        failed: Callable[[BaseException], None],
        progress: Callable[[Any], None] | None = None,
    ) -> None:
        relay = _DaemonRelay(done, failed, progress, self._forget, self._parent)
        self._active.append(relay)

        def emit(signal: Any, value: object) -> None:
            # RuntimeError: the window (and the relay) is gone: nobody to tell
            with contextlib.suppress(RuntimeError):
                signal.emit(value)

        def body() -> None:
            try:
                result = task(lambda value: emit(relay.progress, value))
            except BaseException as exc:
                emit(relay.failed, exc)
            else:
                emit(relay.done, result)

        threading.Thread(target=body, name="whereismygb-ai", daemon=True).start()

    def _forget(self, relay: _DaemonRelay) -> None:
        if relay in self._active:
            self._active.remove(relay)
            relay.deleteLater()
        if not self._active:
            callbacks, self._idle = self._idle, []
            for callback in callbacks:
                callback()

    def when_idle(self, callback: Callable[[], None]) -> None:
        if self._active:
            self._idle.append(callback)
        else:
            callback()

    def wait(self, msecs: int) -> bool:
        """Daemon tasks are never waited for (see class docstring)."""
        return not self._active


class InlineRunner:
    """Runs each task immediately on the calling thread (tests)."""

    busy = False

    def run(
        self,
        task: Task,
        *,
        done: Callable[[Any], None],
        failed: Callable[[BaseException], None],
        progress: Callable[[Any], None] | None = None,
    ) -> None:
        def report(value: object) -> None:
            if progress is not None:
                progress(value)

        try:
            result = task(report)
        except Exception as exc:
            failed(exc)
        else:
            done(result)

    def wait(self, msecs: int) -> bool:
        return True

    def when_idle(self, callback: Callable[[], None]) -> None:
        callback()
