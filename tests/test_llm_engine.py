"""The local engine manager with fake processes (the real llama-server is never started)."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from fixtures.llm import Scripted, ScriptedServer
from whereismygb.llm import engine as eng
from whereismygb.llm.engine import (
    API_KEY_ENV,
    ENGINE_DIR_ENV,
    ENGINE_EXE,
    EngineError,
    EngineManager,
    child_env,
    engine_args,
    engine_threads,
    locate_engine,
)


class FakeProc:
    def __init__(self, exit_code: int | None = None) -> None:
        self.pid = 999_999
        self.exit_code = exit_code
        self.terminated = False

    def poll(self) -> int | None:
        return self.exit_code

    def terminate(self) -> None:
        self.terminated = True
        self.exit_code = 1

    def kill(self) -> None:
        self.exit_code = 1

    def wait(self, timeout: float | None = None) -> int:
        return self.exit_code or 0


class FakePopen:
    def __init__(self, procs: list[FakeProc] | None = None, error: BaseException | None = None):
        self.calls: list[tuple[list[str], dict[str, Any]]] = []
        self.procs = procs or []
        self.error = error

    def __call__(self, args: list[str], **kw: Any) -> FakeProc:
        self.calls.append((args, kw))
        if self.error is not None:
            raise self.error
        return self.procs.pop(0) if self.procs else FakeProc()


@pytest.fixture
def files(tmp_path: Path) -> tuple[Path, Path]:
    folder = tmp_path / "engine"
    folder.mkdir()
    exe = folder / ENGINE_EXE
    exe.write_bytes(b"MZ fake")
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF fake")
    return exe, model


def test_locate_engine(files: tuple[Path, Path], tmp_path: Path) -> None:
    exe, _ = files
    assert locate_engine({ENGINE_DIR_ENV: str(exe.parent)}) == exe
    assert locate_engine({ENGINE_DIR_ENV: str(tmp_path / "none")}) is None
    assert locate_engine({}, exe_dir=tmp_path) == exe
    assert locate_engine({}) is None  # a dev run without the override has no engine


def test_args_threads_and_env() -> None:
    args = engine_args(Path("e.exe"), Path("m.gguf"), 4321, 3)
    joined = " ".join(args)
    for part in ("-m m.gguf", "--host 127.0.0.1", "--port 4321", "-c 4096", "-np 1", "-t 3"):
        assert part in joined
    assert "--reasoning off" in joined and "--no-webui" in joined
    assert "--api-key" not in joined  # the key goes through the environment
    assert engine_threads(8) == 4 and engine_threads(1) == 1 and engine_threads() >= 1
    env = child_env(
        {
            "PATH": "p",
            "ANTHROPIC_API_KEY": "a",
            "openai_api_key": "o",
            "LLAMA_ARG_HOST": "0.0.0.0",  # noqa: S104 - a value to strip
            API_KEY_ENV: "old",
        },
        "new-key",
    )
    assert env == {"PATH": "p", API_KEY_ENV: "new-key"}


def test_start_waits_for_health(files: tuple[Path, Path]) -> None:
    exe, model = files
    popen = FakePopen()
    answers = [None, 503, 200]
    m = EngineManager(
        exe,
        model,
        threads=2,
        popen=popen,
        health=lambda port, key: answers.pop(0),
        env={"PATH": "x", "OPENAI_API_KEY": "leak"},
        sleep=lambda s: None,
        use_job=False,
    )
    handle = m.start()
    assert handle.base_url.startswith("http://127.0.0.1:")
    assert m.running and m.start() is handle  # already running: same engine
    args, kw = popen.calls[0]
    assert args[0] == str(exe) and kw["env"][API_KEY_ENV] == handle.api_key
    assert "OPENAI_API_KEY" not in kw["env"] and handle.api_key not in " ".join(args)
    assert handle.api_key not in repr(handle)
    if sys.platform == "win32":
        assert kw["creationflags"] & 0x00004000 and kw["creationflags"] & 0x08000000
    m.stop()
    assert not m.running


def test_missing_files(files: tuple[Path, Path], tmp_path: Path) -> None:
    exe, model = files
    with pytest.raises(EngineError) as info:
        EngineManager(None, model).start()
    assert info.value.code == "missing_engine"
    with pytest.raises(EngineError) as info:
        EngineManager(exe, tmp_path / "nope.gguf").start()
    assert info.value.code == "missing_model"


class _Blocked(OSError):
    winerror = 4551


def test_blocked_and_failed_starts(files: tuple[Path, Path]) -> None:
    exe, model = files
    for error, code in (
        (_Blocked("blocked by policy"), "blocked"),
        (FileNotFoundError("gone"), "missing_engine"),
        (OSError("other"), "start_failed"),
    ):
        m = EngineManager(exe, model, popen=FakePopen(error=error), use_job=False)
        with pytest.raises(EngineError) as info:
            m.start()
        assert info.value.code == code


def test_early_exit_retries_then_fails(files: tuple[Path, Path]) -> None:
    exe, model = files
    popen = FakePopen([FakeProc(exit_code=0xC000001D) for _ in range(3)])
    m = EngineManager(exe, model, popen=popen, health=lambda p, k: None, use_job=False)
    with pytest.raises(EngineError) as info:
        m.start()
    assert info.value.code == "start_failed" and len(popen.calls) == 3


def test_health_timeout_stops_the_process(files: tuple[Path, Path]) -> None:
    exe, model = files
    now = [0.0]
    proc = FakeProc()
    m = EngineManager(
        exe,
        model,
        popen=FakePopen([proc]),
        health=lambda p, k: 503,
        health_timeout_s=5,
        clock=lambda: now[0],
        sleep=lambda s: now.__setitem__(0, now[0] + 1),
        use_job=False,
    )
    with pytest.raises(EngineError) as info:
        m.start()
    assert info.value.code == "health_timeout" and proc.terminated


def test_idle_shutdown(files: tuple[Path, Path]) -> None:
    exe, model = files
    now = [100.0]
    m = EngineManager(
        exe,
        model,
        popen=FakePopen(),
        health=lambda p, k: 200,
        idle_timeout_s=60,
        clock=lambda: now[0],
        use_job=False,
    )
    m.start()
    now[0] += 30
    assert not m.check_idle()
    m.touch()
    now[0] += 61
    assert m.check_idle() and not m.running
    assert not m.check_idle()


@pytest.fixture
def server() -> Iterator[ScriptedServer]:
    s = ScriptedServer()
    yield s
    s.close()


def test_health_probe_sends_the_key(server: ScriptedServer) -> None:
    server.responses += [
        Scripted(503, {"error": {"message": "Loading model"}}),
        Scripted(200, {"status": "ok"}),
    ]
    assert eng._health(server.port, "k1") == 503
    assert eng._health(server.port, "k1") == 200
    assert server.received[0].path == "/health"
    assert server.received[0].headers["authorization"] == "Bearer k1"
    assert eng._health(9, "k") is None  # nothing listens


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Objects")
def test_job_object_kills_the_child_when_closed(files: tuple[Path, Path]) -> None:
    """A harmless real child (Python sleeping), never the engine: closing the job ends it."""
    exe, model = files
    started: list[subprocess.Popen[bytes]] = []

    def popen(args: list[str], **kw: Any) -> subprocess.Popen[bytes]:
        kw["env"] = {**kw["env"], "SYSTEMROOT": __import__("os").environ.get("SYSTEMROOT", "")}
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], **kw)  # noqa: S603
        started.append(p)
        return p

    m = EngineManager(exe, model, popen=popen, health=lambda p, k: 200, use_job=True)
    try:
        m.start()
        assert m.job_assigned
        job = m._job
        assert job is not None
        m._job = None
        eng._close_job(job)
        assert started[0].wait(timeout=20) is not None
    finally:
        m.stop()
        for p in started:
            if p.poll() is None:
                p.kill()
