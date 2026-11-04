r"""``trash.shellop``: the IFileOperation executor and its progress sink (DESIGN §7.1 step 7).

The COM layer is a fake (:class:`FakeApi`) that replays the call sequences measured in
M0-S1; nothing is recycled. One Windows-only test builds the real pywin32 objects
(shell item, file operation, wrapped sink) without ever calling ``PerformOperations``.
"""

from __future__ import annotations

import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from storage_advisor.trash import shellop
from storage_advisor.trash.shellop import (
    E_ABORT,
    OPERATION_FLAGS,
    ComApi,
    RecycleSink,
    ShellRecycler,
    succeeded,
)

TARGET = r"C:\t\__pycache__"
R_PATH = r"C:\$Recycle.Bin\S-1-5-21-1\$RABC123"
S_DPC = 0x00270004  # COPYENGINE_S_DONT_PROCESS_CHILDREN (success)
S_NH = 0x00270003  # COPYENGINE_S_NOT_HANDLED (success)


class FakeComError(Exception):
    def __init__(self, hresult: object) -> None:
        super().__init__(hresult)
        self.hresult = hresult


class Abort(Exception):
    """What ``abort_error`` returns (stands for ``COMException(E_ABORT)``)."""


@dataclass
class FakeItem:
    path: str | None


Step = Callable[[RecycleSink], None]


@dataclass
class FakeOp:
    steps: list[Step]
    perform_error: object | None = None
    flags: int | None = None
    sink: object | None = None
    item: object | None = None

    def SetOperationFlags(self, flags: int) -> None:
        self.flags = flags

    def DeleteItem(self, item: object, sink: object) -> None:
        self.item, self.sink = item, sink

    def PerformOperations(self) -> None:
        assert isinstance(self.sink, RecycleSink)
        for step in self.steps:
            try:
                step(self.sink)
            except Abort:
                raise FakeComError(E_ABORT) from None
        if self.perform_error is not None:
            raise FakeComError(self.perform_error)


@dataclass
class FakeApi:
    op: FakeOp
    create_item_error: BaseException | None = None
    init_error: BaseException | None = None
    calls: list[str] = field(default_factory=list)
    threads: set[int] = field(default_factory=set)

    def api(self) -> ComApi:
        def co_initialize() -> None:
            self.calls.append("init")
            self.threads.add(threading.get_ident())
            if self.init_error is not None:
                raise self.init_error

        def create_item(path: str) -> FakeItem:
            self.threads.add(threading.get_ident())
            if self.create_item_error is not None:
                raise self.create_item_error
            return FakeItem(path)

        return ComApi(
            co_initialize=co_initialize,
            co_uninitialize=lambda: self.calls.append("uninit"),
            create_item=create_item,
            create_operation=lambda: self.op,
            wrap_sink=lambda sink: sink,
            item_path=lambda item: item.path if isinstance(item, FakeItem) else None,
            com_error=FakeComError,
            abort_error=Abort,
        )


def pre(flags: int, path: str = TARGET) -> Step:
    return lambda s: s.PreDeleteItem(flags, FakeItem(path))


def post(hr: int, newly: str | None, path: str | None = TARGET) -> Step:
    return lambda s: s.PostDeleteItem(
        0, FakeItem(path), hr, None if newly is None else FakeItem(newly)
    )


def run(steps: list[Step], **kw: object) -> tuple[shellop.ShellResult, FakeApi]:
    fake = FakeApi(FakeOp(steps), **kw)  # type: ignore[arg-type]
    with ShellRecycler(fake.api) as rec:
        result = rec.recycle(TARGET)
    return result, fake


def test_flags_are_exactly_the_design() -> None:
    assert OPERATION_FLAGS == 0x00180414
    result, fake = run([pre(0x282), post(S_DPC, R_PATH)])
    assert fake.op.flags == OPERATION_FLAGS
    assert result.performed and result.newly_created == R_PATH
    assert not result.alarm and not result.sink_refused and result.pre_calls == 1
    assert fake.calls == ["init", "uninit"]
    assert len(fake.threads) == 1 and threading.get_ident() not in fake.threads


def test_missing_recycle_flag_raises_abort() -> None:
    result, _ = run([pre(0x202), post(S_DPC, None)])
    assert not result.performed and result.sink_refused and result.hresult == E_ABORT
    assert result.stage == "perform" and not result.alarm


def test_child_without_recycle_flag_is_refused() -> None:
    """E5: the top-level call carries 0x80, only the per-child calls lose it."""
    result, _ = run([pre(0x282), pre(0x002, TARGET + r"\deep\x")])
    assert result.sink_refused and result.pre_calls == 2 and not result.performed


def test_post_success_without_new_item_is_the_alarm() -> None:
    result, _ = run([pre(0x282), post(S_NH, None)])
    assert result.alarm and not result.performed and result.hresult == E_ABORT
    result, _ = run([pre(0x282), post(-1, None)])  # E_ABORT as a signed value
    assert not result.alarm
    result, _ = run([pre(0x282), post(0x80004004, None)])  # unsigned failure
    assert not result.alarm


def test_newly_created_prefers_the_target_item() -> None:
    other = r"C:\$Recycle.Bin\S-1-5-21-1\$RCHILD"
    result, _ = run([post(S_DPC, other, TARGET + r"\child"), post(S_DPC, R_PATH)])
    assert result.newly_created == R_PATH
    result, _ = run([post(S_DPC, R_PATH), post(S_DPC, other, TARGET + r"\child")])
    assert result.newly_created == R_PATH  # first kept when no later match
    result, _ = run([post(S_DPC, other, None)])
    assert result.newly_created == other


def test_unexpected_operations_are_refused_and_others_ignored() -> None:
    sink = RecycleSink(TARGET, FakeApi(FakeOp([])).api())
    for name in ("PreRenameItem", "PreMoveItem", "PreCopyItem", "PreNewItem"):
        with pytest.raises(Abort):
            getattr(sink, name)(0, None)
    assert sink.refused
    for name in (
        "StartOperations",
        "FinishOperations",
        "PostRenameItem",
        "PostMoveItem",
        "PostCopyItem",
        "PostNewItem",
        "UpdateProgress",
        "ResetTimer",
        "PauseTimer",
        "ResumeTimer",
    ):
        assert getattr(sink, name)(0, 0) is None
    assert set(RecycleSink._public_methods_) >= {"PreDeleteItem", "PostDeleteItem"}


def test_perform_failure_and_prepare_failure() -> None:
    fake_steps = [pre(0x282)]
    result, _ = run(fake_steps)
    assert result.performed and result.newly_created is None
    fake = FakeApi(FakeOp(fake_steps, perform_error=-2144927711))
    with ShellRecycler(fake.api) as rec:
        result = rec.recycle(TARGET)
    assert not result.performed and result.hresult == -2144927711 and not result.sink_refused
    result, _ = run([], create_item_error=FakeComError(-2147024809))
    assert result.stage == "prepare" and result.hresult == -2147024809
    result, _ = run([], create_item_error=FakeComError("not an int"))
    assert result.stage == "prepare" and result.hresult is None


def test_unexpected_exception_does_not_kill_the_thread() -> None:
    fake = FakeApi(FakeOp([]), create_item_error=KeyError("boom"))
    with ShellRecycler(fake.api) as rec:
        first = rec.recycle(TARGET)
        second = rec.recycle(TARGET)
    assert first.stage == "unexpected" and first.error is not None and "boom" in first.error
    assert second.stage == "unexpected"


def test_recycler_lifecycle_errors() -> None:
    fake = FakeApi(FakeOp([]), init_error=OSError("CoInitializeEx failed"))
    with pytest.raises(OSError, match="CoInitializeEx"), ShellRecycler(fake.api):
        pass  # pragma: no cover - never entered
    idle = ShellRecycler(FakeApi(FakeOp([])).api)
    with pytest.raises(RuntimeError, match="not running"):
        idle.recycle(TARGET)
    idle.__exit__(None, None, None)  # not started: nothing to stop


def test_factory_errors_propagate() -> None:
    def missing() -> ComApi:
        raise ImportError("no pywin32")

    with pytest.raises(ImportError), ShellRecycler(missing):
        pass  # pragma: no cover - never entered


def test_succeeded() -> None:
    assert succeeded(0) and succeeded(S_DPC) and succeeded(0x7FFFFFFF)
    assert not succeeded(E_ABORT) and not succeeded(0x80004004) and not succeeded(-1)


@pytest.mark.skipif(sys.platform != "win32", reason="pywin32 COM glue")
def test_real_pywin32_glue_builds_objects_without_performing(tmp_path: Path) -> None:
    """Creates a shell item, a FileOperation and the wrapped sink on an STA thread and
    reads the item's path back. ``PerformOperations`` is never called: nothing moves."""
    import pywintypes

    target = tmp_path / "stadv-m3-glue.txt"
    target.write_text("glue")
    out: dict[str, object] = {}

    def worker() -> None:
        api = shellop.pywin32_api()
        api.co_initialize()
        try:
            item = api.create_item(str(target))
            op = api.create_operation()
            op.SetOperationFlags(OPERATION_FLAGS)
            sink = RecycleSink(str(target), api)
            out["wrapped"] = api.wrap_sink(sink) is not None
            out["path"] = api.item_path(item)
            out["abort"] = getattr(api.abort_error(), "hresult", None)

            class Broken:
                def GetDisplayName(self, _sigdn: int) -> str:
                    raise pywintypes.com_error(E_ABORT, "x", None, None)

            out["broken"] = api.item_path(Broken())
            out["com_error"] = api.com_error is pywintypes.com_error
            del item, op, sink
        finally:
            api.co_uninitialize()

    t = threading.Thread(target=worker)
    t.start()
    t.join()
    assert out == {
        "wrapped": True,
        "path": str(target),
        "abort": E_ABORT,
        "broken": None,
        "com_error": True,
    }
    assert target.read_text() == "glue"
