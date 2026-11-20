"""Fixes from the phase 3 review of the AI labeller (slice A): cancel during a request,
reasoning-model token limits, no timeout retries against the bundled engine, the cost
guard's reservations, per-origin keys and consent, redirect checks and the model stamp.
Everything runs against in-process 127.0.0.1 servers or fakes: no network."""

from __future__ import annotations

import hashlib
import io
import json
import os
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from fixtures.llm import FileServer, Scripted, ScriptedServer, chat_reply
from whereismygb.core.appdirs import AppDirs, ensure_dirs
from whereismygb.llm import contract, keystore
from whereismygb.llm.backend import BackendError, Request, origin_of
from whereismygb.llm.factory import create_backend
from whereismygb.llm.models import ModelError, ModelSpec, download_model, model_dir, verify_model
from whereismygb.llm.openai_compat import REASONING_OVERHEAD, OpenAICompatBackend
from whereismygb.llm.pricing import CostCapError, CostGuard, load_price_table
from whereismygb.llm.settings import AISettings
from whereismygb.llm.state import ConsentStore, open_state_db

REQ = Request("system", "user", contract.output_schema(batch=False, strict=False), False, 140)
GOOD = '{"label": "regenerable_cache", "confidence": "high", "reason": "x"}'


@pytest.fixture
def server() -> Iterator[ScriptedServer]:
    s = ScriptedServer()
    yield s
    s.close()


# --- cancel, timeouts, token limits ----------------------------------------------------------


class _Slow:
    """A 127.0.0.1 server that accepts and never answers (a request in flight)."""

    def __init__(self) -> None:
        import socket

        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
        self.sock.settimeout(0.05)
        self.url = f"http://127.0.0.1:{self.sock.getsockname()[1]}"
        self.accepted: list[Any] = []
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True)
        self._t.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            self.accepted.append(conn)

    def close(self) -> None:
        self._stop.set()
        self._t.join(5)
        for c in self.accepted:
            c.close()
        self.sock.close()


def _wait_for_abandoned_requests(timeout: float = 10.0) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if not any(t.name == "whereismygb-ai-request" for t in threading.enumerate()):
            return
        time.sleep(0.02)


def test_cancel_ends_a_request_in_flight() -> None:
    slow = _Slow()
    try:
        cancel = threading.Event()
        b = OpenAICompatBackend(slow.url, "m", cancel=cancel, timeout_s=30.0, max_attempts=1)
        timer = threading.Timer(0.3, cancel.set)
        timer.start()
        started = time.monotonic()
        with pytest.raises(BackendError) as info:
            b.classify(REQ)
        assert info.value.code == "cancelled"
        assert time.monotonic() - started < 5.0  # not the 30 s timeout
        timer.join()
        with pytest.raises(BackendError) as info:
            b.classify(REQ)  # no further request once cancelled
        assert info.value.code == "cancelled" and len(slow.accepted) == 1
    finally:
        slow.close()
        _wait_for_abandoned_requests()
        import gc

        gc.collect()


def test_bundled_engine_never_retries_a_timeout() -> None:
    slow = _Slow()
    try:
        b = OpenAICompatBackend(
            slow.url, "m", timeout_s=0.3, max_attempts=5, retry_timeouts=False, rand=lambda: 0.0
        )
        with pytest.raises(BackendError) as info:
            b.classify(REQ)
        assert info.value.code == "network" and len(slow.accepted) == 1
    finally:
        slow.close()
        _wait_for_abandoned_requests()


def test_factory_gives_backends_the_cancel_and_no_retries(server: ScriptedServer) -> None:
    from whereismygb.llm.engine import EngineHandle

    cancel = threading.Event()
    table = load_price_table()
    local = create_backend(
        AISettings(),
        table=table,
        engine=EngineHandle(server.url, "k"),
        engine_model_id="m",
        cancel=cancel,
    )
    assert local._cancel is cancel and local._attempts == 1  # type: ignore[attr-defined]
    assert local._retry_timeouts is False  # type: ignore[attr-defined]
    oc = create_backend(
        AISettings(provider="openai_compat", base_url=server.url, model="m"),
        table=table,
        get_key=lambda p, origin=None: None,
        cancel=cancel,
    )
    assert oc._cancel is cancel and oc._attempts == 1  # type: ignore[attr-defined]


def test_reasoning_models_get_max_completion_tokens(server: ScriptedServer) -> None:
    msg = (
        "Unsupported parameter: 'max_tokens' is not supported with this model. "
        "Use 'max_completion_tokens' instead."
    )
    server.responses += [Scripted(400, {"error": {"message": msg}}), chat_reply(GOOD)]
    b = OpenAICompatBackend(server.url, "o-reasoner", max_attempts=1)
    reply = b.classify(REQ)
    assert contract.parse_single(reply.text).label.value == "regenerable_cache"
    first, second = (r.body for r in server.received)
    assert first["max_tokens"] == 140 and "max_completion_tokens" not in first
    assert second["max_completion_tokens"] == 140 + REASONING_OVERHEAD
    assert "max_tokens" not in second
    # only once: a second such error is a configuration error
    server.responses.append(Scripted(400, {"error": {"message": msg}}))
    with pytest.raises(BackendError) as info:
        b.classify(REQ)
    assert info.value.code == "config"


def test_retry_after_is_handed_to_the_runner(server: ScriptedServer) -> None:
    server.responses.append(Scripted(429, {"error": {"message": "slow"}}, {"retry-after": "3"}))
    b = OpenAICompatBackend(server.url, "m", max_attempts=1)
    with pytest.raises(BackendError) as info:
        b.classify(REQ)
    assert info.value.code == "rate_limited" and info.value.retry_after == 3.0


# --- the Claude backend --------------------------------------------------------------------


def test_claude_worst_case_includes_the_fallback_attempt() -> None:
    anthropic = pytest.importorskip("anthropic")
    httpx2 = pytest.importorskip("httpx2")
    from whereismygb.llm.anthropic_backend import AnthropicBackend

    table = load_price_table()
    calls: list[Any] = []

    def handler(request: Any) -> Any:
        calls.append(request)
        return httpx2.Response(500, json={"type": "error", "error": {"message": "boom"}})

    def make(model: str, cancel: threading.Event | None = None) -> AnthropicBackend:
        price = table.get(model)
        assert price is not None
        client = anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler))
        return AnthropicBackend(
            "sk-ant-x",
            model,
            price=price,
            table=table,
            base_url="http://test.invalid",
            http_client=client,
            cancel=cancel,
        )

    opus, haiku = make("claude-opus-5-5"), make("claude-haiku-5-5")
    worst = table.get("claude-opus-5-5").cost(1000, 100 + 2048)  # type: ignore[union-attr]
    fallback = table.most_expensive().cost(1000, 100 + 2048)
    assert opus.estimate_cost(1000, 100) == pytest.approx(worst + fallback)
    assert haiku.estimate_cost(1000, 100) == pytest.approx(
        table.get("claude-haiku-5-5").cost(1000, 2148)  # type: ignore[union-attr]
    )
    # no SDK retries: one HTTP request per classify call (the runner retries)
    with pytest.raises(BackendError) as info:
        opus.classify(Request("s", "u", {}, True, 100))
    assert info.value.code == "server" and len(calls) == 1
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(BackendError) as info:
        make("claude-opus-5-5", cancel).classify(Request("s", "u", {}, True, 100))
    assert info.value.code == "cancelled" and len(calls) == 1


# --- the cost guard ------------------------------------------------------------------------


def test_guard_reservations_are_shared_and_actual_cost_counts() -> None:
    g = CostGuard(1.0)
    g.reserve(0.6)  # an abandoned run's request still in flight
    with pytest.raises(CostCapError):
        g.reserve(0.5)  # the new run cannot pass the check meanwhile
    g.settle(0.9, 0.6)  # billed above its worst case (fallback attempt)
    assert g.spent_usd == pytest.approx(0.9) and g.reserved_usd == 0.0
    with pytest.raises(CostCapError):
        g.reserve(0.2)
    g.settle(None, 0.0)
    g.set_cap(2.0)  # the user raised the cap: what was spent stays counted
    g.reserve(0.2)
    g.settle(None, 0.2)  # a failed attempt is booked at its worst case
    assert g.spent_usd == pytest.approx(1.1)


# --- keys and consent per origin -------------------------------------------------------------


class _NotFound(Exception):
    winerror = 1168


class FakeCred:
    def __init__(self) -> None:
        self.store: dict[str, dict[str, Any]] = {}

    def CredWrite(self, cred: dict[str, Any], flags: int) -> None:  # noqa: N802 - pywin32 API
        self.store[cred["TargetName"]] = {
            **cred,
            "CredentialBlob": str(cred["CredentialBlob"]).encode("utf-16-le"),
        }

    def CredRead(self, target: str, typ: int, flags: int) -> dict[str, Any]:  # noqa: N802
        if target not in self.store:
            raise _NotFound()
        return self.store[target]

    def CredDelete(self, target: str, typ: int, flags: int) -> None:  # noqa: N802
        if target not in self.store:
            raise _NotFound()
        del self.store[target]


def test_openai_compatible_keys_are_bound_to_the_origin(
    monkeypatch: pytest.MonkeyPatch, server: ScriptedServer
) -> None:
    cred = FakeCred()
    monkeypatch.setattr(keystore, "cred_api", cred)
    one = origin_of("https://one.example/v1")
    assert one == "https://one.example:443"
    assert origin_of("HTTP://Box:8080/x") == "http://box:8080"
    assert origin_of("http://[::1]/v1") == "http://[::1]:80"
    keystore.set_key("openai_compat", "sk-one", one)
    assert "WhereIsMyGB/openai_compat/https://one.example:443" in cred.store
    assert keystore.get_key("openai_compat", one) == "sk-one"
    assert keystore.get_key("openai_compat", "https://two.example:443") is None
    with pytest.raises(ValueError):
        keystore.get_key("openai_compat")  # never a key without its origin
    # the factory asks for the key of the URL's own origin: a new URL gets no key
    seen: list[tuple[str, str | None]] = []

    def get_key(provider: str, origin: str | None = None) -> str | None:
        seen.append((provider, origin))
        return keystore.get_key(provider, origin)

    table = load_price_table()
    b = create_backend(
        AISettings(provider="openai_compat", base_url=server.url, model="m"),
        table=table,
        get_key=get_key,
    )
    assert seen == [("openai_compat", origin_of(server.url))] and b._key is None  # type: ignore[attr-defined]
    server.responses.append(chat_reply(GOOD))
    b.classify(REQ)
    assert "authorization" not in server.received[0].headers


def test_consent_is_per_origin(tmp_path: Path) -> None:
    base = tmp_path / "data"
    ensure_dirs(AppDirs(data=base, cache=base / "cache", log=base / "logs"))
    conn = open_state_db(base)
    try:
        store = ConsentStore(conn)
        store.grant("openai_compat", "https://box.example:443", "balanced")
        assert store.has("openai_compat", "https://box.example:443", "balanced")
        assert not store.has("openai_compat", "http://box.example:80", "balanced")
        assert not store.has("openai_compat", "https://box.example:8443", "balanced")
        assert not store.has("anthropic", "https://box.example:443", "balanced")
    finally:
        conn.close()


# --- model download: redirects, the verified stamp ------------------------------------------

DATA = b"GGUF" + os.urandom(200_000)


def _spec(data: bytes = DATA) -> ModelSpec:
    return ModelSpec(
        id="tiny",
        repo="test/tiny-GGUF",
        revision="0" * 40,
        file="tiny.gguf",
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        license="MIT",
    )


@pytest.fixture
def mdir(tmp_path: Path) -> Path:
    base = tmp_path / "data"
    ensure_dirs(AppDirs(data=base, cache=base / "cache", log=base / "logs"))
    return model_dir(base)


def test_every_redirect_hop_is_checked(mdir: Path, server: ScriptedServer) -> None:
    spec = _spec()
    server.default = Scripted(302, b"", {"Location": "http://example.invalid/tiny.gguf"})
    with pytest.raises(ModelError) as info:
        download_model(spec, mdir, base_url=server.url, free_space=lambda p: 10**12)
    assert info.value.code == "network" and len(server.received) == 1
    assert not (mdir / spec.file).exists()


def test_model_stamp_avoids_rehashing_and_catches_changes(mdir: Path) -> None:
    spec = _spec()
    path = f"/{spec.repo}/resolve/{spec.revision}/{spec.file}"
    srv = FileServer(path, DATA)
    try:
        final = download_model(spec, mdir, base_url=srv.base_url, free_space=lambda p: 10**12)
    finally:
        srv.close()
    stamp = json.loads((mdir / "tiny.gguf.verified").read_text(encoding="utf-8"))
    assert stamp["size"] == len(DATA) and stamp["sha256"] == spec.sha256
    hashed: list[int] = []
    import whereismygb.llm.models as models

    real = models._hash_file

    def counting(p: Path, h: Any, c: threading.Event) -> None:
        hashed.append(1)
        real(p, h, c)

    models._hash_file = counting  # type: ignore[assignment]
    try:
        assert verify_model(final, spec) and hashed == []  # the stamp is enough
        # same size, other bytes, another mtime: hashed again and refused
        final.write_bytes(b"GGUF" + b"\0" * (len(DATA) - 4))
        assert not verify_model(final, spec) and hashed == [1]
        # a download over a damaged file of the right size starts again
        srv = FileServer(path, DATA)
        try:
            again = download_model(spec, mdir, base_url=srv.base_url, free_space=lambda p: 10**12)
        finally:
            srv.close()
        assert again.read_bytes() == DATA
    finally:
        models._hash_file = real  # type: ignore[assignment]


def test_engine_zip_download_is_capped(tmp_path: Path) -> None:
    import importlib.util
    import sys

    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location(
        "_review_build", root / "packaging" / "build_installer.py"
    )
    assert spec is not None and spec.loader is not None
    build = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = build
    spec.loader.exec_module(build)
    read = [0]

    class Endless(io.RawIOBase):
        def read(self, n: int = -1) -> bytes:
            read[0] += n
            return b"x" * n

    with pytest.raises(SystemExit, match="does not match the pin"):
        build.fetch_engine_zip(
            tmp_path,
            url="https://example.invalid/e.zip",
            size=10,
            digest="0" * 64,
            opener=lambda u: Endless(),
        )
    assert read[0] == 11  # stopped after size + 1 bytes
