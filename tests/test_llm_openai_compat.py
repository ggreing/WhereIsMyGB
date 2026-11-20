"""The OpenAI-compatible backend against an in-process 127.0.0.1 server (no network)."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator

import pytest

from fixtures.llm import Scripted, ScriptedServer, chat_reply
from whereismygb.llm import contract
from whereismygb.llm.backend import BackendError, Request
from whereismygb.llm.factory import BUNDLED_QUIRKS
from whereismygb.llm.openai_compat import OpenAICompatBackend, chat_url
from whereismygb.llm.pricing import ModelPrice
from whereismygb.llm.privacy import EndpointClass

KEY = "sk-test-SECRET-123"
REQ = Request("system", "user", contract.output_schema(batch=False, strict=False), False, 140)
GOOD = '{"label": "regenerable_cache", "confidence": "high", "reason": "x"}'


@pytest.fixture
def server() -> Iterator[ScriptedServer]:
    s = ScriptedServer()
    yield s
    s.close()


def backend(server: ScriptedServer, **kw: object) -> OpenAICompatBackend:
    args: dict[str, object] = {"api_key": KEY, "rand": lambda: 0.0, "timeout_s": 5.0}
    args.update(kw)
    return OpenAICompatBackend(server.url, "test-model", **args)  # type: ignore[arg-type]


def test_chat_url() -> None:
    assert chat_url("http://127.0.0.1:8080") == "http://127.0.0.1:8080/v1/chat/completions"
    assert chat_url("https://api.openai.com/") == "https://api.openai.com/v1/chat/completions"
    assert chat_url("http://localhost:11434/v1") == "http://localhost:11434/v1/chat/completions"
    gemini = "https://generativelanguage.googleapis.com/v1beta/openai"
    assert chat_url(gemini) == gemini + "/chat/completions"


def test_request_shape_and_reply(server: ScriptedServer) -> None:
    server.responses.append(chat_reply(GOOD))
    price = ModelPrice("test-model", "openai", 1.0, 2.0)
    b = backend(server, price=price)
    assert b.endpoint_class is EndpointClass.LOOPBACK and b.host == "127.0.0.1"
    reply = b.classify(REQ)
    assert contract.parse_single(reply.text).label.value == "regenerable_cache"
    assert reply.usage.input_tokens == 100 and reply.usage.output_tokens == 20
    assert reply.usage.cost_usd == pytest.approx((100 * 1 + 20 * 2) / 1e6)
    got = server.received[0]
    assert got.path == "/v1/chat/completions"
    assert got.headers["authorization"] == f"Bearer {KEY}"
    assert got.body["response_format"]["type"] == "json_schema"
    assert got.body["response_format"]["json_schema"]["schema"] == REQ.schema
    assert got.body["max_tokens"] == 140 and "temperature" not in got.body
    assert [m["role"] for m in got.body["messages"]] == ["system", "user"]


def test_bundled_quirks(server: ScriptedServer) -> None:
    server.responses.append(chat_reply(GOOD))
    b = backend(server, quirks=BUNDLED_QUIRKS, endpoint_class=EndpointClass.BUNDLED, max_batch=1)
    assert not b.strict_schema
    b.classify(REQ)
    body = server.received[0].body
    assert body["temperature"] == 0
    assert body["chat_template_kwargs"] == {"enable_thinking": False}


def test_schema_400_walks_down_the_ladder(server: ScriptedServer) -> None:
    server.responses += [
        Scripted(400, {"error": {"message": "response_format json_schema is not supported"}}),
        Scripted(400, {"error": {"message": "Invalid response_format type json_object"}}),
        chat_reply(GOOD),
    ]
    b = backend(server)
    b.classify(REQ)
    formats = [r.body.get("response_format", {}).get("type") for r in server.received]
    assert formats == ["json_schema", "json_object", None]
    assert b.stage == "prompt"


def test_other_400_is_a_config_error_at_once(server: ScriptedServer) -> None:
    server.responses.append(Scripted(400, {"error": {"message": "model not supported " + KEY}}))
    with pytest.raises(BackendError) as info:
        backend(server).classify(REQ)
    assert info.value.code == "config" and KEY not in str(info.value)
    assert len(server.received) == 1


@pytest.mark.parametrize(
    ("status", "code"), [(401, "auth"), (403, "forbidden"), (404, "not_found")]
)
def test_auth_errors_stop_at_once(server: ScriptedServer, status: int, code: str) -> None:
    server.responses.append(Scripted(status, {"error": {"message": "nope"}}))
    with pytest.raises(BackendError) as info:
        backend(server).classify(REQ)
    assert info.value.code == code and len(server.received) == 1


def test_retries_with_retry_after_then_succeeds(server: ScriptedServer) -> None:
    server.responses += [
        Scripted(429, {"error": "slow down"}, {"retry-after": "0"}),
        Scripted(503, {"error": "busy"}),
        Scripted(408, {}),
        chat_reply(GOOD),
    ]
    reply = backend(server).classify(REQ)
    assert reply.text == GOOD and len(server.received) == 4


def test_retries_give_up(server: ScriptedServer) -> None:
    server.default = Scripted(500, {"error": "down"})
    with pytest.raises(BackendError) as info:
        backend(server, max_attempts=3).classify(REQ)
    assert info.value.code == "server" and len(server.received) == 3
    server.default = Scripted(429, {"error": "slow"}, {"retry-after": "0"})
    with pytest.raises(BackendError) as info:
        backend(server, max_attempts=2).classify(REQ)
    assert info.value.code == "rate_limited"


def test_full_jitter_bounds() -> None:
    waits: list[float] = []

    class Ev(threading.Event):
        def wait(self, timeout: float | None = None) -> bool:
            waits.append(float(timeout or 0))
            return False

    b = OpenAICompatBackend(
        "http://127.0.0.1:9", "m", rand=lambda: 1.0, cancel=Ev(), max_attempts=4
    )
    with pytest.raises(BackendError) as info:
        b.classify(REQ)  # nothing listens on port 9: network errors
    assert info.value.code == "network"
    assert waits == [1.0, 2.0, 4.0]


def test_cancel_during_backoff(server: ScriptedServer) -> None:
    server.default = Scripted(503, {})
    ev = threading.Event()
    ev.set()
    with pytest.raises(BackendError) as info:
        backend(server, cancel=ev).classify(REQ)
    assert info.value.code == "cancelled"


def test_refusal_truncation_and_bad_reply(server: ScriptedServer) -> None:
    server.responses += [
        chat_reply("", finish="content_filter"),
        chat_reply('{"label": "unk', finish="length"),
        Scripted(200, {"no": "choices"}),
        Scripted(200, b"not json"),
    ]
    b = backend(server)
    assert b.classify(REQ).refused
    assert b.classify(REQ).truncated
    for _ in range(2):
        with pytest.raises(BackendError) as info:
            b.classify(REQ)
        assert info.value.code == "bad_response"


def test_key_never_goes_over_plain_http_to_another_computer() -> None:
    b = OpenAICompatBackend(
        "http://192.168.1.20:11434", "m", api_key=KEY, resolver=lambda h: ["192.168.1.20"]
    )
    assert b.endpoint_class is EndpointClass.REMOTE
    with pytest.raises(BackendError) as info:
        b.classify(REQ)
    assert info.value.code == "insecure"


def test_bad_url_is_config() -> None:
    with pytest.raises(BackendError) as info:
        OpenAICompatBackend("ftp://x", "m")
    assert info.value.code == "config"


def test_batch_body_keeps_the_items_schema(server: ScriptedServer) -> None:
    schema = contract.output_schema(batch=True, strict=True)
    server.responses.append(chat_reply(json.dumps({"items": []})))
    backend(server).classify(Request("s", "u", schema, True, 400))
    sent = server.received[0].body["response_format"]["json_schema"]
    assert sent["strict"] is True and sent["schema"] == schema
