r"""What the GUI needs from the advisory AI labeller, without Qt (DESIGN §8, §10.5
〔AI GUI 결정〕, ADR-0001, ADR-0014).

:class:`AIService` is the second seam of the window, next to ``gui.backend.Backend``:
the settings page and the results page only call it, tests replace it with a fake, and
nothing here imports Qt. :class:`SystemAIService` is the real one over ``whereismygb.llm``:

* settings: ``llm.settings`` (``<data>\ai_settings.json``, AI **off** by default); API
  keys: ``llm.keystore`` (Windows Credential Manager only; a key is never read back into
  the GUI, only whether one is stored);
* the local model: ``llm.models`` (default chosen by RAM, download with consent, removal,
  another parent folder). Reading the status never creates a folder: the model folder is
  claimed (created with its owner marker) only when a download starts;
* :meth:`SystemAIService.prepare` (worker thread): builds the configured backend with the
  run's cancel event. For the bundled engine it first plans the run against the result
  cache and starts the engine (``llm.engine``, after checking the model file's stamp or
  hash, ``llm.models.verify_model``) only when at least one item is not cached. For any
  non-bundled endpoint without a consent record for its origin it returns a
  :class:`ConsentRequest` with the exact first request (``llm.runner.preview_payload``),
  the worst-case cost and whether an API key goes with it. Nothing is sent by ``prepare``;
* :meth:`SystemAIService.run` (worker thread): ``llm.runner.run_labelling``, which itself
  refuses to send to a non-bundled endpoint without the consent record. One
  :class:`~whereismygb.llm.pricing.CostGuard` per endpoint lives as long as the service
  (the app session): revisiting the results page never resets what was spent, and a run
  abandoned while its request is in flight counts against the same cap;
* API keys of an OpenAI-compatible server are stored per origin of its URL;
* :meth:`SystemAIService.check_idle` / :meth:`SystemAIService.shutdown`: stop the engine
  when idle (never during a run) and when the app closes.

Every method that can block (engine start, network, download, ``state.db``) is called on
a worker thread by the window. Failures come back as :class:`AIError` with a message key
(``ai.engine.*``, ``ai.error.*``, ``ai.model.*``, ``ai.status.*``, ``gui.ai.err.*``) and a
technical detail for "Details"; the app keeps working with the rule results.

:class:`NullAIService` keeps the settings in memory and has no engine, model or keys: the
window uses it when its backend offers no AI service (``--smoke``, tests), so nothing is
read or written on disk.
"""

from __future__ import annotations

import contextlib
import importlib.util
import shutil
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from whereismygb.core.appdirs import (
    AppDirs,
    ensure_dirs,
    resolve_dirs,
    validate_override_root,
)
from whereismygb.core.errors import UnsafeLocationError, WhereIsMyGBError
from whereismygb.llm import keystore
from whereismygb.llm.backend import BackendError, LLMBackend
from whereismygb.llm.engine import EngineError, EngineManager, locate_engine
from whereismygb.llm.factory import create_backend
from whereismygb.llm.features import CLOUD_CAP, LOCAL_CAP, select_candidates
from whereismygb.llm.models import (
    MANIFEST,
    MODELS_SUBDIR,
    OVERRIDE_SUBDIR,
    ModelError,
    ModelSpec,
    choose_model,
    download_model,
    installed_model,
    model_bytes,
    model_dir,
    remove_model,
    verify_model,
)
from whereismygb.llm.pricing import CostGuard, PriceTable, UnknownPriceError, load_price_table
from whereismygb.llm.privacy import (
    EndpointClass,
    PrivacyLevel,
    gather_identity,
    load_or_create_secret,
    needs_masking,
)
from whereismygb.llm.runner import (
    AIResult,
    RunStatus,
    consent_target,
    estimate_cost,
    plan_run,
    preview_payload,
    run_labelling,
)
from whereismygb.llm.settings import AISettings, load_settings, save_settings
from whereismygb.llm.state import ConsentStore, ResultCache, StateDbError, open_state_db
from whereismygb.platform import sysinfo
from whereismygb.session.space import SpaceView
from whereismygb.store.schema import SCAN_DB_NAME

__all__ = [
    "AIError",
    "AIService",
    "ConsentRequest",
    "ModelStatus",
    "NullAIService",
    "Prepared",
    "SystemAIService",
    "cap_for",
    "model_page_url",
]

Progress = Callable[[int, int], None]


class AIError(Exception):
    """Why the AI cannot be used now: ``key`` is a message key (see module docstring),
    ``detail`` a technical text for "Details" (never an API key)."""

    def __init__(self, key: str, detail: str = "") -> None:
        super().__init__(detail or key)
        self.key = key
        self.detail = detail


@dataclass(frozen=True, slots=True)
class ModelStatus:
    """The local model as the settings page shows it."""

    spec: ModelSpec
    """The installed model, else the default for this PC's RAM."""
    installed: bool
    folder: str
    """Where it is (or will be) stored."""
    on_disk: int
    """Bytes the model files and an unfinished download take (what deleting frees)."""
    partial: int
    """Bytes of an unfinished download (``.part``)."""
    free_bytes: int | None
    """Free space on the drive of :attr:`folder` (None when unknown)."""
    engine_found: bool
    """The bundled ``llama-server`` is present (installed app, or ``WHEREISMYGB_ENGINE_DIR``)."""
    folder_error: str | None = None
    """A message key when the configured folder cannot be used."""


@dataclass(frozen=True, slots=True)
class ConsentRequest:
    """What the consent dialog shows before the first request to a non-bundled endpoint."""

    provider: str
    """``anthropic`` or ``openai_compat``."""
    host: str
    privacy: str
    endpoint_class: str
    """``loopback`` or ``remote``."""
    payload: str
    """The first request exactly as it would be sent (system prompt, then user text)."""
    items: int
    """Items that could be sent."""
    requests: int
    estimate_usd: float | None
    """Worst case of the whole run (None: free or unknown)."""
    cost_cap_usd: float | None
    origin: str = ""
    """``scheme://host:port``: what the consent record is bound to."""
    sends_key: bool = False
    """An API key goes with the requests (shown on the consent screen)."""


@dataclass(frozen=True, slots=True)
class Prepared:
    """A run ready to start (built on a worker thread, consented on the GUI thread)."""

    settings: AISettings
    backend: Any = field(repr=False)
    """The ``LLMBackend`` (typed loosely so fakes need not implement the protocol)."""
    consent: ConsentRequest | None
    """Not None: ask the user before anything is sent."""
    candidates: int
    """Items the run looks at (after the per-run cap)."""
    skipped: int = 0


def cap_for(provider: str) -> int:
    """Candidates per run (DESIGN §8.1): local 20, cloud 200."""
    return LOCAL_CAP if provider == "bundled" else CLOUD_CAP


def model_page_url(spec: ModelSpec) -> str:
    return f"https://huggingface.co/{spec.repo}"


class AIService(Protocol):
    """See module docstring."""

    def settings(self) -> AISettings: ...

    def save_settings(self, settings: AISettings) -> None:
        """Raises ``AIError`` (``gui.ai.err.settings``)."""
        ...

    def price_table(self) -> PriceTable: ...

    def has_key(self, provider: str, origin: str | None = None) -> bool:
        """``origin``: the ``scheme://host:port`` an ``openai_compat`` key belongs to."""
        ...

    def set_key(self, provider: str, key: str, origin: str | None = None) -> None:
        """Raises ``ValueError`` (not a key) or ``AIError`` (``gui.ai.err.keystore``)."""
        ...

    def delete_key(self, provider: str, origin: str | None = None) -> bool: ...

    def sdk_available(self) -> bool: ...

    def model_status(self, settings: AISettings | None = None) -> ModelStatus: ...

    def check_model_folder(self, folder: str) -> str | None:
        """None when ``folder`` may hold the model (as a parent folder), else a key."""
        ...

    def download_model(self, progress: Progress, cancel: threading.Event) -> None: ...

    def remove_model(self) -> int: ...

    def prepare(
        self, view: SpaceView, lang: str, cancel: threading.Event | None = None
    ) -> Prepared:
        """``cancel``: the run's event, also given to the backend (it ends a request in
        flight)."""
        ...

    def grant_consent(self, prepared: Prepared) -> None: ...

    def run(
        self,
        prepared: Prepared,
        view: SpaceView,
        lang: str,
        on_result: Callable[[AIResult], None],
        cancel: threading.Event,
    ) -> RunStatus: ...

    def check_idle(self) -> None: ...

    def shutdown(self) -> None: ...


def _sdk_available() -> bool:
    try:
        return importlib.util.find_spec("anthropic") is not None
    except (ImportError, ValueError):
        return False


def _free_space(path: Path) -> int | None:
    """Free bytes of the volume holding ``path`` (its nearest existing ancestor)."""
    probe = path
    for _ in range(64):
        if probe.exists():
            break
        if probe.parent == probe:
            return None
        probe = probe.parent
    try:
        return shutil.disk_usage(probe).free
    except OSError:
        return None


class _LocalPlan:
    """Stands for the bundled backend while the engine is not started: it has the same
    cache identity (name, endpoint class, model) and refuses to classify."""

    name = "bundled"
    endpoint_class = EndpointClass.BUNDLED
    host = "127.0.0.1"
    max_batch = 1
    strict_schema = False

    def __init__(self, model: str) -> None:
        self.model = model

    def classify(self, request: Any) -> Any:
        raise BackendError("config", "the local engine is not running")

    def estimate_cost(self, input_tokens: int, max_output_tokens: int) -> float | None:
        return None


class SystemAIService:
    """The real :class:`AIService` (see module docstring). Thread-safe where the window
    needs it: the engine manager has its own lock, runs are counted under a lock."""

    def __init__(
        self,
        *,
        dirs: Callable[[], AppDirs] = resolve_dirs,
        ensure: Callable[[AppDirs], AppDirs] = ensure_dirs,
        keys: Any = keystore,
        backend_factory: Callable[..., LLMBackend] = create_backend,
        engine_factory: Callable[[Path | None, Path | None], Any] = EngineManager,
        engine_exe: Callable[[], Path | None] = locate_engine,
        ram: Callable[[], int | None] = sysinfo.total_ram_bytes,
        downloader: Callable[..., Path] = download_model,
        free_space: Callable[[Path], int | None] = _free_space,
        sdk: Callable[[], bool] = _sdk_available,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self._dirs = dirs
        self._ensure = ensure
        self._keys = keys
        self._backend_factory = backend_factory
        self._engine_factory = engine_factory
        self._engine_exe = engine_exe
        self._ram = ram
        self._downloader = downloader
        self._free_space = free_space
        self._sdk = sdk
        self._env = env
        self._lock = threading.Lock()
        self._engine: Any = None
        self._engine_model: Path | None = None
        self._runs = 0
        self._guards: dict[tuple[str, str], CostGuard] = {}

    # -- folders -------------------------------------------------------------------------

    def _owned(self) -> AppDirs:
        try:
            return self._ensure(self._dirs())
        except (OSError, WhereIsMyGBError) as exc:
            raise AIError("gui.ai.err.settings", str(exc)) from None

    def _scan_db(self) -> Path:
        return self._dirs().cache / SCAN_DB_NAME

    # -- settings and keys ----------------------------------------------------------------

    def settings(self) -> AISettings:
        try:
            return load_settings(self._dirs().data)
        except (OSError, WhereIsMyGBError):
            return AISettings()

    def save_settings(self, settings: AISettings) -> None:
        dirs = self._owned()
        try:
            save_settings(dirs.data, settings)
        except (OSError, WhereIsMyGBError) as exc:
            raise AIError("gui.ai.err.settings", str(exc)) from None

    def price_table(self) -> PriceTable:
        try:
            data: Path | None = self._dirs().data
        except WhereIsMyGBError:
            data = None
        return load_price_table(data)

    def has_key(self, provider: str, origin: str | None = None) -> bool:
        try:
            return bool(self._keys.has_key(provider, origin))
        except (keystore.KeyStoreError, ValueError):
            return False

    def set_key(self, provider: str, key: str, origin: str | None = None) -> None:
        try:
            self._keys.set_key(provider, key, origin)
        except keystore.KeyStoreError as exc:
            raise AIError("gui.ai.err.keystore", str(exc)) from None

    def delete_key(self, provider: str, origin: str | None = None) -> bool:
        try:
            return bool(self._keys.delete_key(provider, origin))
        except (keystore.KeyStoreError, ValueError) as exc:
            raise AIError("gui.ai.err.keystore", str(exc)) from None

    def sdk_available(self) -> bool:
        return self._sdk()

    # -- the local model -----------------------------------------------------------------

    def _model_folder(self, settings: AISettings) -> Path:
        """The model folder without creating it (``llm.models.model_dir`` claims it)."""
        data = self._dirs().data
        if settings.model_dir:
            try:
                return validate_override_root(settings.model_dir) / OVERRIDE_SUBDIR
            except UnsafeLocationError as exc:
                raise AIError("ai.model.unsafe_location", exc.code) from None
        return data / MODELS_SUBDIR

    def _default_spec(self) -> ModelSpec:
        try:
            ram = self._ram()
        except OSError:
            ram = None
        return choose_model(ram)

    def model_status(self, settings: AISettings | None = None) -> ModelStatus:
        s = settings or self.settings()
        error: str | None = None
        try:
            folder = self._model_folder(s)
        except AIError as exc:
            error = exc.key
            folder = self._dirs().data / MODELS_SUBDIR
        found = installed_model(folder) if folder.is_dir() else None
        partial = 0
        spec = found[0] if found is not None else self._default_spec()
        part = folder / (spec.file + ".part")
        with contextlib.suppress(OSError):
            if part.is_file() and not part.is_symlink():
                partial = part.stat().st_size
        on_disk = model_bytes(folder, MANIFEST) if folder.is_dir() else 0
        return ModelStatus(
            spec=spec,
            installed=found is not None,
            folder=str(folder),
            on_disk=on_disk,
            partial=partial,
            free_bytes=self._free_space(folder),
            engine_found=self._engine_exe() is not None,
            folder_error=error,
        )

    def check_model_folder(self, folder: str) -> str | None:
        try:
            validate_override_root(folder)
        except UnsafeLocationError:
            return "ai.model.unsafe_location"
        return None

    def download_model(self, progress: Progress, cancel: threading.Event) -> None:
        s = self.settings()
        dirs = self._owned()
        try:
            folder = model_dir(dirs.data, s.model_dir)
        except ModelError as exc:
            raise AIError(f"ai.model.{exc.code}", str(exc)) from None
        spec = self._default_spec()
        free = self._free_space

        def free_bytes(p: Path) -> int:
            value = free(p)
            return value if value is not None else 0

        try:
            self._downloader(spec, folder, progress=progress, cancel=cancel, free_space=free_bytes)
        except ModelError as exc:
            raise AIError(f"ai.model.{exc.code}", str(exc)) from None

    def remove_model(self) -> int:
        s = self.settings()
        folder = self._model_folder(s)
        self._stop_engine()  # the engine keeps the model file open
        if not folder.is_dir():
            return 0
        try:
            return remove_model(folder)
        except ModelError as exc:
            raise AIError(f"ai.model.{exc.code}", str(exc)) from None
        except OSError as exc:
            raise AIError("ai.model.io", str(exc)) from None

    # -- the engine ----------------------------------------------------------------------

    def _engine_for(self, model: Path) -> Any:
        with self._lock:
            if self._engine is not None and self._engine_model == model:
                return self._engine
            old, self._engine = self._engine, None
        if old is not None:
            old.stop()
        engine = self._engine_factory(self._engine_exe(), model)
        with self._lock:
            self._engine, self._engine_model = engine, model
        return engine

    def _stop_engine(self) -> None:
        with self._lock:
            engine = self._engine
        if engine is not None:
            engine.stop()

    def check_idle(self) -> None:
        with self._lock:
            engine, busy = self._engine, self._runs > 0
        if engine is not None and not busy:
            engine.check_idle()

    def shutdown(self) -> None:
        self._stop_engine()

    # -- runs ----------------------------------------------------------------------------

    def _all_cached(self, s: AISettings, backend: Any, view: SpaceView, lang: str) -> bool:
        """Every item the bundled engine would get is in the result cache (or never sent)."""
        try:
            plan = plan_run(
                view,
                self._scan_db(),
                backend,
                lang=lang,
                privacy=s.privacy,
                secret=None,
                identity=gather_identity(self._env),
            )
        except (OSError, WhereIsMyGBError, ValueError) as exc:
            raise AIError("gui.ai.err.scan", str(exc)) from None
        except Exception as exc:  # sqlite3.Error and friends: the scan cannot be read
            raise AIError("gui.ai.err.scan", type(exc).__name__) from None
        sendable = [p for p in plan.items if not p.features.forced_unknown]
        if not sendable:
            return True
        dirs = self._owned()
        try:
            conn = open_state_db(dirs.data)
        except (StateDbError, OSError, WhereIsMyGBError) as exc:
            raise AIError("gui.ai.err.state", str(exc)) from None
        try:
            cache = ResultCache(conn)
            return all(cache.get(p.key) is not None for p in sendable)
        finally:
            conn.close()

    def _bundled(
        self,
        s: AISettings,
        table: PriceTable,
        view: SpaceView,
        lang: str,
        cancel: threading.Event | None,
    ) -> Any:
        status = self.model_status(s)
        if status.folder_error is not None:
            raise AIError(status.folder_error)
        found = installed_model(Path(status.folder))
        if found is None:
            raise AIError("ai.engine.missing_model")
        spec, path = found
        stand_in = _LocalPlan(spec.id)
        if self._all_cached(s, stand_in, view, lang):
            return stand_in  # the cache answers everything: the engine is not started
        if not verify_model(path, spec, cancel):
            raise AIError("ai.model.checksum", path.name)
        engine = self._engine_for(path)
        try:
            handle = engine.start()
        except EngineError as exc:
            raise AIError(f"ai.engine.{exc.code}", str(exc)) from None
        try:
            return self._backend_factory(
                s, table=table, engine=handle, engine_model_id=spec.id, cancel=cancel
            )
        except BackendError as exc:
            raise AIError(f"ai.error.{exc.code}", exc.message) from None

    def _remote(self, s: AISettings, table: PriceTable, cancel: threading.Event | None) -> Any:
        try:
            return self._backend_factory(s, table=table, get_key=self._keys.get_key, cancel=cancel)
        except BackendError as exc:
            raise AIError(f"ai.error.{exc.code}", exc.message) from None
        except UnknownPriceError as exc:
            raise AIError("ai.status.unknown_price", str(exc)) from None
        except (keystore.KeyStoreError, ValueError) as exc:
            raise AIError("gui.ai.err.keystore", str(exc)) from None

    def prepare(
        self, view: SpaceView, lang: str, cancel: threading.Event | None = None
    ) -> Prepared:
        s = self.settings()
        table = self.price_table()
        if s.provider == "bundled":
            backend = self._bundled(s, table, view, lang, cancel)
        else:
            backend = self._remote(s, table, cancel)
        chosen, skipped = select_candidates(view.items, cap_for(s.provider))
        consent: ConsentRequest | None = None
        if backend.endpoint_class is not EndpointClass.BUNDLED and chosen:
            consent = self._consent_request(s, backend, view, lang)
        return Prepared(s, backend, consent, len(chosen), skipped)

    def _consent_request(
        self, s: AISettings, backend: LLMBackend, view: SpaceView, lang: str
    ) -> ConsentRequest | None:
        dirs = self._owned()
        level = (
            PrivacyLevel.BALANCED
            if needs_masking(backend.endpoint_class, s.privacy)
            else PrivacyLevel.OFF
        )
        try:
            conn = open_state_db(dirs.data)
        except (StateDbError, OSError, WhereIsMyGBError) as exc:
            raise AIError("gui.ai.err.state", str(exc)) from None
        try:
            if ConsentStore(conn).has(backend.name, consent_target(backend), level.value):
                return None
        finally:
            conn.close()
        secret = load_or_create_secret(dirs.data) if level is PrivacyLevel.BALANCED else None
        try:
            plan = plan_run(
                view,
                self._scan_db(),
                backend,
                lang=lang,
                privacy=s.privacy,
                secret=secret,
                identity=gather_identity(self._env),
            )
        except (OSError, WhereIsMyGBError, ValueError) as exc:
            raise AIError("gui.ai.err.scan", str(exc)) from None
        except Exception as exc:  # sqlite3.Error and friends: the scan cannot be read
            raise AIError("gui.ai.err.scan", type(exc).__name__) from None
        texts = preview_payload(plan, backend, lang)
        if not texts:
            return None
        sendable = sum(1 for p in plan.items if not p.features.forced_unknown)
        remote = backend.endpoint_class is EndpointClass.REMOTE
        return ConsentRequest(
            provider=s.provider,
            host=backend.host,
            privacy=plan.privacy.value,
            endpoint_class=backend.endpoint_class.value,
            payload=texts[0],
            items=sendable,
            requests=len(texts),
            estimate_usd=estimate_cost(plan, backend, lang),
            cost_cap_usd=s.cost_cap_usd if remote else None,
            origin=consent_target(backend),
            sends_key=bool(getattr(backend, "_key", None)),
        )

    def grant_consent(self, prepared: Prepared) -> None:
        c = prepared.consent
        if c is None:
            return
        dirs = self._owned()
        try:
            conn = open_state_db(dirs.data)
        except (StateDbError, OSError, WhereIsMyGBError) as exc:
            raise AIError("gui.ai.err.state", str(exc)) from None
        try:
            ConsentStore(conn).grant(prepared.backend.name, c.origin or c.host, c.privacy)
        finally:
            conn.close()

    def run(
        self,
        prepared: Prepared,
        view: SpaceView,
        lang: str,
        on_result: Callable[[AIResult], None],
        cancel: threading.Event,
    ) -> RunStatus:
        s = prepared.settings
        backend: LLMBackend = prepared.backend
        dirs = self._owned()
        masking = needs_masking(backend.endpoint_class, s.privacy)
        try:
            conn = open_state_db(dirs.data)
        except (StateDbError, OSError, WhereIsMyGBError) as exc:
            raise AIError("gui.ai.err.state", str(exc)) from None
        with self._lock:
            self._runs += 1
            engine = self._engine if backend.endpoint_class is EndpointClass.BUNDLED else None
            guard: CostGuard | None = None
            if backend.endpoint_class is EndpointClass.REMOTE and s.cost_cap_usd > 0:
                gkey = (backend.name, consent_target(backend))
                guard = self._guards.get(gkey)
                if guard is None:
                    guard = self._guards[gkey] = CostGuard(s.cost_cap_usd)

        def report(result: AIResult) -> None:
            if engine is not None:
                engine.touch()
            on_result(result)

        try:
            secret = load_or_create_secret(dirs.data) if masking else None
            return run_labelling(
                view,
                scan_db=self._scan_db(),
                backend=backend,
                state=conn,
                lang=lang,
                privacy=s.privacy,
                secret=secret,
                identity=gather_identity(self._env),
                on_result=report,
                cost_cap_usd=s.cost_cap_usd,
                cancel=cancel,
                guard=guard,
            )
        finally:
            conn.close()
            with self._lock:
                self._runs -= 1
            if engine is not None:
                engine.touch()


class NullAIService:
    """In-memory settings, no engine, model, keys or disk access (see module docstring)."""

    def __init__(self, settings: AISettings | None = None) -> None:
        self._settings = settings or AISettings()

    def settings(self) -> AISettings:
        return self._settings

    def save_settings(self, settings: AISettings) -> None:
        self._settings = settings

    def price_table(self) -> PriceTable:
        return load_price_table(None)

    def has_key(self, provider: str, origin: str | None = None) -> bool:
        return False

    def set_key(self, provider: str, key: str, origin: str | None = None) -> None:
        raise AIError("gui.ai.err.keystore")

    def delete_key(self, provider: str, origin: str | None = None) -> bool:
        return False

    def sdk_available(self) -> bool:
        return False

    def model_status(self, settings: AISettings | None = None) -> ModelStatus:
        return ModelStatus(
            spec=choose_model(None),
            installed=False,
            folder="",
            on_disk=0,
            partial=0,
            free_bytes=None,
            engine_found=False,
        )

    def check_model_folder(self, folder: str) -> str | None:
        return "ai.model.unsafe_location"

    def download_model(self, progress: Progress, cancel: threading.Event) -> None:
        raise AIError("ai.model.io")

    def remove_model(self) -> int:
        return 0

    def prepare(
        self, view: SpaceView, lang: str, cancel: threading.Event | None = None
    ) -> Prepared:
        raise AIError("ai.engine.missing_engine")

    def grant_consent(self, prepared: Prepared) -> None:
        return None

    def run(
        self,
        prepared: Prepared,
        view: SpaceView,
        lang: str,
        on_result: Callable[[AIResult], None],
        cancel: threading.Event,
    ) -> RunStatus:
        return RunStatus("no_candidates")

    def check_idle(self) -> None:
        return None

    def shutdown(self) -> None:
        return None
