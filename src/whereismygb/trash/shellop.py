r"""The IFileOperation executor (DESIGN §7.1 step 7, ADR-0004; measured in M0-S1).

* One dedicated STA thread (:class:`ShellRecycler`) runs **one IFileOperation per item**
  with exactly ``FOFX_RECYCLEONDELETE | FOF_NOCONFIRMATION | FOF_NOERRORUI | FOF_SILENT |
  FOFX_EARLYFAILURE``. ``FOF_WANTNUKEWARNING`` is deliberately absent (it shows UI).
* The IShellItem is created from the verified canonical path, never a ``\\?\`` path
  (``SHCreateItemFromParsingName`` rejects it, E4).
* A per-item progress sink (:class:`RecycleSink`, attached with ``DeleteItem(item,
  sink)`` and wrapped with ``pythoncom.WrapObject(DefaultPolicy(sink), IID)``, because
  ``win32com.server.util.wrap`` fails for this interface in pywin32 312):

  - ``PreDeleteItem``: on **every** call, including the per-child calls that only appear
    when Windows falls back to a permanent delete (E5), a missing
    ``TSF_DELETE_RECYCLE_IF_POSSIBLE`` (0x80) **raises** ``COMException(E_ABORT)``.
    pywin32 ignores returned HRESULTs (E6), so nothing is ever returned instead.
  - ``PostDeleteItem``: ``SUCCEEDED(hrDelete)`` with ``psiNewlyCreated == NULL`` is the
    permanent-delete alarm (NULL alone is not: cancelled items report NULL too, A3). The
    sink records the alarm and raises E_ABORT; the caller aborts the rest of the batch.
    Otherwise the ``$R`` path of ``psiNewlyCreated`` is recorded.
  - Any other ``Pre*`` operation (move, copy, rename, new) is not expected for a recycle
    and is refused the same way.

* ``GetAnyOperationsAborted`` is never consulted (it reports False after a cancel, E6).
  :class:`ShellResult` only reports what happened; the caller classifies the outcome
  from it plus the file system (target gone, ``$R`` present).

The pywin32 calls go through :class:`ComApi` so that unit tests can inject fakes; only
:func:`pywin32_api` imports pywin32 (Windows).
"""

from __future__ import annotations

import queue
import threading
from collections.abc import Callable
from dataclasses import dataclass
from types import TracebackType
from typing import Any, Self

__all__ = [
    "E_ABORT",
    "OPERATION_FLAGS",
    "TSF_DELETE_RECYCLE_IF_POSSIBLE",
    "ComApi",
    "RecycleSink",
    "RecycleTimeoutError",
    "ShellRecycler",
    "ShellResult",
    "pywin32_api",
]

FOF_SILENT = 0x0004
FOF_NOCONFIRMATION = 0x0010
FOF_NOERRORUI = 0x0400
FOFX_RECYCLEONDELETE = 0x00080000
FOFX_EARLYFAILURE = 0x00100000
#: DESIGN §7.1 step 7 (0x00180414).
OPERATION_FLAGS = (
    FOFX_RECYCLEONDELETE | FOF_NOCONFIRMATION | FOF_NOERRORUI | FOF_SILENT | FOFX_EARLYFAILURE
)
TSF_DELETE_RECYCLE_IF_POSSIBLE = 0x80
#: ``E_ABORT`` (0x80004004) as pywin32 represents HRESULTs (signed 32-bit).
E_ABORT = -2147467260


def succeeded(hr: int) -> bool:
    """``SUCCEEDED(hr)`` for signed or unsigned 32-bit HRESULT values."""
    return (hr & 0xFFFFFFFF) < 0x80000000


@dataclass(frozen=True, slots=True)
class ComApi:
    """The pywin32 surface the executor uses (tests inject fakes)."""

    co_initialize: Callable[[], None]
    """``CoInitializeEx(COINIT_APARTMENTTHREADED)`` on the executor thread."""
    co_uninitialize: Callable[[], None]
    create_item: Callable[[str], Any]
    """``SHCreateItemFromParsingName(path, None, IID_IShellItem)``."""
    create_operation: Callable[[], Any]
    """``CoCreateInstance(CLSID_FileOperation, ..., IID_IFileOperation)``."""
    wrap_sink: Callable[[RecycleSink], Any]
    """``WrapObject(DefaultPolicy(sink), IID_IFileOperationProgressSink)``."""
    item_path: Callable[[Any], str | None]
    """``IShellItem.GetDisplayName(SIGDN_FILESYSPATH)``, None on failure."""
    com_error: type[Exception]
    abort_error: Callable[[], Exception]
    """A new ``COMException(hresult=E_ABORT)`` to raise from a sink method."""


class RecycleSink:
    """``IFileOperationProgressSink`` for one item (see module docstring)."""

    _public_methods_ = (
        "StartOperations",
        "FinishOperations",
        "PreRenameItem",
        "PostRenameItem",
        "PreMoveItem",
        "PostMoveItem",
        "PreCopyItem",
        "PostCopyItem",
        "PreDeleteItem",
        "PostDeleteItem",
        "PreNewItem",
        "PostNewItem",
        "UpdateProgress",
        "ResetTimer",
        "PauseTimer",
        "ResumeTimer",
    )

    def __init__(self, target: str, api: ComApi) -> None:
        self._target = target.casefold()
        self._api = api
        self.pre_calls = 0
        self.refused = False
        """PreDeleteItem (or an unexpected operation) was cancelled by this sink."""
        self.alarm = False
        """PostDeleteItem reported success without a Recycle Bin item."""
        self.newly_created: str | None = None
        self.post_hresults: list[int] = []

    def _abort(self) -> Exception:
        self.refused = True
        return self._api.abort_error()

    def PreDeleteItem(self, dwFlags: int, item: object) -> None:
        self.pre_calls += 1
        if not dwFlags & TSF_DELETE_RECYCLE_IF_POSSIBLE:
            raise self._abort()

    def PostDeleteItem(
        self,
        dwFlags: int,
        item: object,
        hrDelete: int,
        psiNewlyCreated: object,
    ) -> None:
        self.post_hresults.append(hrDelete)
        if psiNewlyCreated is None:
            if succeeded(hrDelete):
                self.alarm = True
                raise self._api.abort_error()
            return
        created = self._api.item_path(psiNewlyCreated)
        source = self._api.item_path(item) if item is not None else None
        if self.newly_created is None or (source is not None and source.casefold() == self._target):
            self.newly_created = created

    def PreRenameItem(self, *_args: object) -> None:
        raise self._abort()

    def PreMoveItem(self, *_args: object) -> None:
        raise self._abort()

    def PreCopyItem(self, *_args: object) -> None:
        raise self._abort()

    def PreNewItem(self, *_args: object) -> None:
        raise self._abort()

    def StartOperations(self, *_args: object) -> None:
        """Not used (never called for per-item sinks, M0-S1)."""

    def FinishOperations(self, *_args: object) -> None:
        """Not used."""

    def PostRenameItem(self, *_args: object) -> None:
        """Not used."""

    def PostMoveItem(self, *_args: object) -> None:
        """Not used."""

    def PostCopyItem(self, *_args: object) -> None:
        """Not used."""

    def PostNewItem(self, *_args: object) -> None:
        """Not used."""

    def UpdateProgress(self, *_args: object) -> None:
        """Not used."""

    def ResetTimer(self, *_args: object) -> None:
        """Not used."""

    def PauseTimer(self, *_args: object) -> None:
        """Not used."""

    def ResumeTimer(self, *_args: object) -> None:
        """Not used."""


@dataclass(frozen=True, slots=True)
class ShellResult:
    """What one IFileOperation reported (facts only; see module docstring)."""

    performed: bool
    """PerformOperations returned without an error."""
    hresult: int | None = None
    """The error HRESULT of the failed call, if any."""
    stage: str = "perform"
    """``"prepare"`` (item/operation creation) or ``"perform"``."""
    pre_calls: int = 0
    sink_refused: bool = False
    alarm: bool = False
    newly_created: str | None = None
    error: str | None = None
    """An unexpected (non-COM) failure, as text."""


def pywin32_api() -> ComApi:
    """The real :class:`ComApi` (imports pywin32; Windows only).

    Raises:
        ImportError: pywin32 is not available.
    """
    import pythoncom
    import pywintypes
    from win32com.server.exception import COMException
    from win32com.server.policy import DefaultPolicy
    from win32com.shell import shell, shellcon

    def co_initialize() -> None:
        pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)

    def create_item(path: str) -> Any:
        return shell.SHCreateItemFromParsingName(path, None, shell.IID_IShellItem)

    def create_operation() -> Any:
        return pythoncom.CoCreateInstance(
            shell.CLSID_FileOperation, None, pythoncom.CLSCTX_ALL, shell.IID_IFileOperation
        )

    def wrap_sink(sink: RecycleSink) -> Any:
        sink._com_interfaces_ = [shell.IID_IFileOperationProgressSink]  # type: ignore[attr-defined]
        return pythoncom.WrapObject(DefaultPolicy(sink), shell.IID_IFileOperationProgressSink)

    def item_path(item: Any) -> str | None:
        try:
            return str(item.GetDisplayName(shellcon.SIGDN_FILESYSPATH))
        except pywintypes.com_error:
            return None

    def abort_error() -> Exception:
        return COMException(hresult=E_ABORT)  # type: ignore[no-any-return]

    return ComApi(
        co_initialize=co_initialize,
        co_uninitialize=pythoncom.CoUninitialize,
        create_item=create_item,
        create_operation=create_operation,
        wrap_sink=wrap_sink,
        item_path=item_path,
        com_error=pywintypes.com_error,
        abort_error=abort_error,
    )


_STOP = object()

#: Generous upper bounds: one recycle normally takes milliseconds (a same-volume rename).
ITEM_TIMEOUT_S = 600.0
JOIN_TIMEOUT_S = 60.0


class RecycleTimeoutError(Exception):
    """The shell operation did not return within the per-item timeout. The executor
    thread is abandoned (it is a daemon thread) and the recycler accepts no more work."""


class ShellRecycler:
    """A dedicated STA thread that recycles one path per :meth:`recycle` call.

    Use as a context manager; the thread initializes COM once and uninitializes it when
    the context exits. COM objects are created and released on that thread only.
    Waiting is bounded: ``item_timeout`` per :meth:`recycle` (then
    :class:`RecycleTimeoutError`), ``join_timeout`` for start-up and shutdown, so a hung
    shell call never keeps the data-folder lock forever.

    Raises (from ``__enter__``):
        ImportError: pywin32 is missing (from the default ``api_factory``).
        RecycleTimeoutError: the thread did not start in time.
        Exception: ``CoInitializeEx`` failed on the executor thread.
    """

    def __init__(
        self,
        api_factory: Callable[[], ComApi] = pywin32_api,
        *,
        item_timeout: float = ITEM_TIMEOUT_S,
        join_timeout: float = JOIN_TIMEOUT_S,
    ) -> None:
        self._factory = api_factory
        self._item_timeout = item_timeout
        self._join_timeout = join_timeout
        self._jobs: queue.Queue[object] = queue.Queue()
        self._results: queue.Queue[object] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._hung = False

    def __enter__(self) -> Self:
        api = self._factory()
        self._thread = threading.Thread(
            target=self._run, args=(api,), name="whereismygb-recycle-sta", daemon=True
        )
        self._thread.start()
        try:
            ready = self._results.get(timeout=self._join_timeout)
        except queue.Empty:
            self._thread = None
            raise RecycleTimeoutError("the recycle-bin executor did not start") from None
        if isinstance(ready, BaseException):
            self._thread.join(self._join_timeout)
            self._thread = None
            raise ready
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._thread is not None:
            self._jobs.put(_STOP)
            self._thread.join(self._join_timeout)  # a hung daemon thread is abandoned
            self._thread = None

    def recycle(self, path: str) -> ShellResult:
        """Recycle ``path`` (a verified canonical path) and report what happened.

        Raises:
            RecycleTimeoutError: no result within ``item_timeout``.
            RuntimeError: not running, or an earlier call timed out.
        """
        if self._thread is None or self._hung:
            raise RuntimeError("ShellRecycler is not running (use it as a context manager)")
        self._jobs.put(path)
        try:
            result = self._results.get(timeout=self._item_timeout)
        except queue.Empty:
            self._hung = True
            raise RecycleTimeoutError(f"no result after {self._item_timeout:g} s") from None
        assert isinstance(result, ShellResult)  # noqa: S101 - internal protocol
        return result

    def _run(self, api: ComApi) -> None:
        try:
            api.co_initialize()
        except Exception as exc:  # reported to __enter__
            self._results.put(exc)
            return
        self._results.put(True)
        try:
            while True:
                job = self._jobs.get()
                if not isinstance(job, str):
                    break
                self._results.put(_recycle_one(api, job))
        finally:
            api.co_uninitialize()


def _hresult(exc: BaseException) -> int | None:
    hr = getattr(exc, "hresult", None)
    return hr if isinstance(hr, int) else None


def _recycle_one(api: ComApi, path: str) -> ShellResult:
    sink = RecycleSink(path, api)

    def result(performed: bool, stage: str, hr: int | None, error: str | None) -> ShellResult:
        return ShellResult(
            performed=performed,
            hresult=hr,
            stage=stage,
            pre_calls=sink.pre_calls,
            sink_refused=sink.refused,
            alarm=sink.alarm,
            newly_created=sink.newly_created,
            error=error,
        )

    try:
        try:
            item = api.create_item(path)
            op = api.create_operation()
            op.SetOperationFlags(OPERATION_FLAGS)
            op.DeleteItem(item, api.wrap_sink(sink))
        except api.com_error as exc:
            return result(False, "prepare", _hresult(exc), None)
        try:
            op.PerformOperations()
        except api.com_error as exc:
            return result(False, "perform", _hresult(exc), None)
        return result(True, "perform", None, None)
    except Exception as exc:  # never let the executor thread die
        return result(False, "unexpected", None, repr(exc))
