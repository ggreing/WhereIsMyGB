r"""The bundled local engine: llama.cpp's ``llama-server`` as a child process (DESIGN §8.5).

**Where it is** (:func:`locate_engine`): ``WHEREISMYGB_ENGINE_DIR`` (dev runs) or, in the
installed app, the ``engine\`` folder next to the app exe. The installer places the
upstream llama.cpp release b12360 ``win-cpu-x64`` files there (ADR-0014); nothing is
downloaded at run time.

**How it runs** (:class:`EngineManager`):

* ``llama-server -m <model> --host 127.0.0.1 --port <random free port> -c 4096 -np 1
  -t <max(1, physical cores // 2)> --reasoning off --no-webui``. ``--reasoning off`` is
  the documented server option that turns Qwen's thinking off (b12360 README:
  ``-rea, --reasoning [on|off|auto]``, env ``LLAMA_ARG_REASONING``).
* A random per-start API key goes in the environment variable ``LLAMA_API_KEY``, the
  documented env of ``--api-key`` (b12360 README), never on the command line. Provider
  API key variables (``ANTHROPIC_API_KEY``, ``OPENAI_API_KEY``...) and every
  ``LLAMA_ARG_*`` override are removed from the child's environment.
* No console window, ``BELOW_NORMAL`` priority, EcoQoS (power throttling) where Windows
  allows it, and a Job Object with ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`` that holds the
  only handle: when WhereIsMyGB exits, even by a crash, Windows ends the engine. The
  process is assigned right after ``CreateProcess`` returns (``subprocess`` cannot start
  it suspended and resume its thread), so a crash of WhereIsMyGB within that moment could
  leave it running until the engine's own idle exit; a failed assignment is logged and
  the engine then ends with :meth:`EngineManager.stop` only.
* ``GET /health`` is polled until it answers 200 (503 while the model loads) or the
  timeout; :meth:`EngineManager.check_idle` stops an engine unused for the idle time;
  :meth:`EngineManager.stop` ends it (terminate, then kill).

**Failures** never crash the app: :class:`EngineError` carries one of
``missing_engine``, ``missing_model``, ``blocked`` (Windows refused to run it: Smart App
Control, an application control policy, antivirus), ``start_failed`` (it exited at once,
e.g. a missing runtime or an unsupported CPU) or ``health_timeout``.
"""

from __future__ import annotations

import http.client
import logging
import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from whereismygb.platform import sysinfo

_log = logging.getLogger(__name__)

__all__ = [
    "API_KEY_ENV",
    "ENGINE_DIR_ENV",
    "ENGINE_ERROR_CODES",
    "ENGINE_EXE",
    "PROVIDER_KEY_ENVS",
    "EngineError",
    "EngineHandle",
    "EngineManager",
    "child_env",
    "engine_args",
    "engine_threads",
    "locate_engine",
]

ENGINE_DIR_ENV = "WHEREISMYGB_ENGINE_DIR"
ENGINE_EXE = "llama-server.exe" if sys.platform == "win32" else "llama-server"
API_KEY_ENV = "LLAMA_API_KEY"
ENGINE_ERROR_CODES = (
    "missing_engine",
    "missing_model",
    "blocked",
    "start_failed",
    "health_timeout",
)
#: Removed from the engine's environment (it never needs a provider's key).
PROVIDER_KEY_ENVS = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "OPENAI_API_KEY",
    "AZURE_OPENAI_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "MISTRAL_API_KEY",
    "GROQ_API_KEY",
    "OPENROUTER_API_KEY",
    "DEEPSEEK_API_KEY",
    "HF_TOKEN",
    "HUGGING_FACE_HUB_TOKEN",
    API_KEY_ENV,
    "LLAMA_ARG_API_KEY_FILE",
)
#: Windows errors meaning "you may not run this" (access denied, policy, Smart App
#: Control / WDAC, virus).
_BLOCKED_WINERRORS = frozenset({5, 225, 1260, 4551, 4556})
_CREATE_NO_WINDOW = 0x08000000
_BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
_START_ATTEMPTS = 3


class EngineError(Exception):
    """``code`` is one of :data:`ENGINE_ERROR_CODES`."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code


@dataclass(frozen=True, slots=True)
class EngineHandle:
    base_url: str
    api_key: str = field(repr=False)


def locate_engine(
    env: Mapping[str, str] | None = None, *, exe_dir: Path | None = None
) -> Path | None:
    """The ``llama-server`` executable, or None (see module docstring)."""
    env = os.environ if env is None else env
    override = env.get(ENGINE_DIR_ENV, "").strip()
    if override:
        folder = Path(override)
    elif exe_dir is not None:
        folder = exe_dir / "engine"
    elif sysinfo.is_frozen():
        folder = Path(sys.executable).parent / "engine"
    else:
        return None
    exe = folder / ENGINE_EXE
    return exe if exe.is_file() else None


def engine_threads(physical_cores: int | None = None) -> int:
    cores = physical_cores if physical_cores is not None else sysinfo.physical_core_count()
    return max(1, cores // 2)


def engine_args(exe: Path, model: Path, port: int, threads: int) -> list[str]:
    return [
        str(exe),
        "-m",
        str(model),
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "-c",
        "4096",
        "-np",
        "1",
        "-t",
        str(threads),
        "--reasoning",
        "off",
        "--no-webui",
    ]


def child_env(base: Mapping[str, str], api_key: str) -> dict[str, str]:
    """``base`` without provider keys and ``LLAMA_ARG_*`` overrides, plus the engine key."""
    drop = {n.casefold() for n in PROVIDER_KEY_ENVS}
    env = {
        k: v
        for k, v in base.items()
        if k.casefold() not in drop and not k.casefold().startswith("llama_arg_")
    }
    env[API_KEY_ENV] = api_key
    return env


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _health(port: int, api_key: str, timeout_s: float = 2.0) -> int | None:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout_s)
    try:
        conn.request("GET", "/health", headers={"Authorization": f"Bearer {api_key}"})
        resp = conn.getresponse()
        resp.read(4096)
        return resp.status
    except (OSError, http.client.HTTPException):
        return None
    finally:
        conn.close()


class Process(Protocol):
    pid: int

    def poll(self) -> int | None: ...
    def terminate(self) -> None: ...
    def kill(self) -> None: ...
    def wait(self, timeout: float | None = None) -> int: ...


Popen = Callable[..., Process]


# --- Windows process controls (best effort) -------------------------------------------------

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _CreateJobObjectW = _k32.CreateJobObjectW
    _CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    _CreateJobObjectW.restype = wintypes.HANDLE
    _SetInformationJobObject = _k32.SetInformationJobObject
    _SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    _SetInformationJobObject.restype = wintypes.BOOL
    _AssignProcessToJobObject = _k32.AssignProcessToJobObject
    _AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _AssignProcessToJobObject.restype = wintypes.BOOL
    _OpenProcess = _k32.OpenProcess
    _OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _OpenProcess.restype = wintypes.HANDLE
    _CloseHandle = _k32.CloseHandle
    _CloseHandle.argtypes = [wintypes.HANDLE]
    _CloseHandle.restype = wintypes.BOOL
    _SetProcessInformation = _k32.SetProcessInformation
    _SetProcessInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    _SetProcessInformation.restype = wintypes.BOOL

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [(n, ctypes.c_ulonglong) for n in ("r", "w", "o", "rb", "wb", "ob")]

    class _BASIC_LIMIT(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _EXTENDED_LIMIT(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BASIC_LIMIT),
            ("IoInfo", _IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    class _POWER_THROTTLING(ctypes.Structure):
        _fields_ = [
            ("Version", wintypes.ULONG),
            ("ControlMask", wintypes.ULONG),
            ("StateMask", wintypes.ULONG),
        ]

    _JOB_EXTENDED_LIMIT_INFORMATION = 9
    _KILL_ON_JOB_CLOSE = 0x2000
    _PROCESS_TERMINATE = 0x0001
    _PROCESS_SET_QUOTA = 0x0100
    _PROCESS_SET_INFORMATION = 0x0200
    _PROCESS_POWER_THROTTLING = 4

    def _kill_on_close_job(pid: int) -> int | None:
        """A job holding ``pid`` that kills it when its handle closes; None on failure."""
        job = _CreateJobObjectW(None, None)
        if not job:
            return None
        info = _EXTENDED_LIMIT()
        info.BasicLimitInformation.LimitFlags = _KILL_ON_JOB_CLOSE
        proc = _OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, pid)
        ok = bool(proc) and bool(
            _SetInformationJobObject(
                job, _JOB_EXTENDED_LIMIT_INFORMATION, ctypes.byref(info), ctypes.sizeof(info)
            )
        )
        ok = ok and bool(_AssignProcessToJobObject(job, proc))
        if proc:
            _CloseHandle(proc)
        if not ok:
            _CloseHandle(job)
            return None
        return int(job)

    def _eco_qos(pid: int) -> None:
        proc = _OpenProcess(_PROCESS_SET_INFORMATION, False, pid)
        if not proc:
            return
        try:
            state = _POWER_THROTTLING(1, 1, 1)
            _SetProcessInformation(
                proc, _PROCESS_POWER_THROTTLING, ctypes.byref(state), ctypes.sizeof(state)
            )
        finally:
            _CloseHandle(proc)

    def _close_job(job: int) -> None:
        _CloseHandle(wintypes.HANDLE(job))

else:

    def _kill_on_close_job(pid: int) -> int | None:
        return None

    def _eco_qos(pid: int) -> None:
        return None

    def _close_job(job: int) -> None:
        return None


# --- the manager ----------------------------------------------------------------------------


class EngineManager:
    """See module docstring. Thread-safe: the GUI's worker and its idle timer may both
    call it."""

    def __init__(
        self,
        engine_exe: Path | None,
        model_path: Path | None,
        *,
        threads: int | None = None,
        health_timeout_s: float = 120.0,
        idle_timeout_s: float = 600.0,
        popen: Popen | None = None,
        health: Callable[[int, str], int | None] = _health,
        env: Mapping[str, str] | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        use_job: bool = True,
    ) -> None:
        self._exe = engine_exe
        self._model = model_path
        self._threads = threads
        self._health_timeout = health_timeout_s
        self._idle_timeout = idle_timeout_s
        self._popen: Popen = popen if popen is not None else subprocess.Popen
        self._health = health
        self._env = env
        self._clock = clock
        self._sleep = sleep
        self._use_job = use_job
        self._lock = threading.RLock()
        self._proc: Process | None = None
        self._job: int | None = None
        self._handle: EngineHandle | None = None
        self._last_used = 0.0

    @property
    def running(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    @property
    def job_assigned(self) -> bool:
        return self._job is not None

    def start(self) -> EngineHandle:
        """Start the engine (or return the running one).

        Raises:
            EngineError: see module docstring.
        """
        with self._lock:
            if self._handle is not None and self.running:
                self.touch()
                return self._handle
            self._cleanup()
            if self._exe is None or not self._exe.is_file():
                raise EngineError("missing_engine", "the local AI engine is not installed")
            if self._model is None or not self._model.is_file():
                raise EngineError("missing_model", "the local AI model is not downloaded")
            last: EngineError | None = None
            for _ in range(_START_ATTEMPTS):
                try:
                    return self._start_once()
                except EngineError as exc:
                    self._cleanup()
                    if exc.code != "start_failed":
                        raise
                    last = exc  # perhaps the port was taken: try another one
            raise last or EngineError("start_failed")

    def _start_once(self) -> EngineHandle:
        if self._exe is None or self._model is None:
            raise EngineError("missing_engine")
        import secrets

        key = secrets.token_urlsafe(32)
        port = _free_port()
        threads = self._threads if self._threads is not None else engine_threads()
        args = engine_args(self._exe, self._model, port, threads)
        kwargs: dict[str, Any] = {
            "env": child_env(os.environ if self._env is None else self._env, key),
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "close_fds": True,
            "cwd": str(self._exe.parent),
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = _CREATE_NO_WINDOW | _BELOW_NORMAL_PRIORITY_CLASS
        try:
            proc = self._popen(args, **kwargs)
        except FileNotFoundError:
            raise EngineError("missing_engine", "the local AI engine is not installed") from None
        except OSError as exc:
            if getattr(exc, "winerror", None) in _BLOCKED_WINERRORS:
                raise EngineError("blocked", "Windows did not allow the AI engine to run") from None
            raise EngineError("start_failed", f"the AI engine did not start ({exc})") from None
        self._proc = proc
        if self._use_job and proc.pid != os.getpid():
            self._job = _kill_on_close_job(proc.pid)
            if self._job is None and sys.platform == "win32":
                _log.warning("the AI engine could not be tied to the app (Job Object)")
            _eco_qos(proc.pid)
        deadline = self._clock() + self._health_timeout
        while True:
            code = proc.poll()
            if code is not None:
                raise EngineError("start_failed", f"the AI engine stopped at once (exit {code})")
            if self._health(port, key) == 200:
                break
            if self._clock() >= deadline:
                self._terminate()
                raise EngineError("health_timeout", "the AI engine did not become ready")
            self._sleep(0.25)
        self._handle = EngineHandle(f"http://127.0.0.1:{port}", key)
        self.touch()
        return self._handle

    def touch(self) -> None:
        """Record use (resets the idle timer)."""
        self._last_used = self._clock()

    def check_idle(self) -> bool:
        """Stop the engine when it has been idle for the idle time; True if it stopped."""
        with self._lock:
            if self._proc is None or self._clock() - self._last_used < self._idle_timeout:
                return False
            self.stop()
            return True

    def _terminate(self) -> None:
        proc = self._proc
        if proc is None or proc.poll() is not None:
            return
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)

    def _cleanup(self) -> None:
        self._terminate()
        if self._job is not None:
            _close_job(self._job)
            self._job = None
        self._proc = None
        self._handle = None

    def stop(self) -> None:
        """End the engine (nothing when it is not running)."""
        with self._lock:
            self._cleanup()

    def __enter__(self) -> EngineManager:
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()
