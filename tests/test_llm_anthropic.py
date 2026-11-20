"""The Claude backend over the official SDK with an httpx2 MockTransport (no network)."""

from __future__ import annotations

import builtins
import json
from collections.abc import Callable
from typing import Any

import pytest

anthropic = pytest.importorskip("anthropic")
httpx2 = pytest.importorskip("httpx2")

from whereismygb.llm import contract  # noqa: E402
from whereismygb.llm.anthropic_backend import FALLBACK_BETA, AnthropicBackend  # noqa: E402
from whereismygb.llm.backend import BackendError, Request  # noqa: E402
from whereismygb.llm.factory import create_backend  # noqa: E402
from whereismygb.llm.pricing import UnknownPriceError, load_price_table  # noqa: E402
from whereismygb.llm.privacy import EndpointClass  # noqa: E402
from whereismygb.llm.settings import AISettings  # noqa: E402

KEY = "sk-ant-test-SECRET-999"
TABLE = load_price_table()
REQ = Request("system", "user", contract.output_schema(batch=True, strict=True), True, 700)
GOOD = json.dumps({"items": [{"id": "f1", "label": "unknown", "confidence": "low", "reason": ""}]})


def message(
    text: str = GOOD,
    *,
    stop: str = "end_turn",
    usage: dict[str, Any] | None = None,
    model: str = "claude-opus-5-5",
    content: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": content if content is not None else [{"type": "text", "text": text}],
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": usage or {"input_tokens": 1000, "output_tokens": 500},
    }


Handler = Callable[[Any], Any]


def make(model: str, handler: Handler, *, max_retries: int = 0) -> AnthropicBackend:
    price = TABLE.get(model)
    assert price is not None
    client = anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler))
    return AnthropicBackend(
        KEY,
        model,
        price=price,
        table=TABLE,
        base_url="http://test.invalid",
        max_retries=max_retries,
        http_client=client,
    )


def capture(response: dict[str, Any], status: int = 200) -> tuple[list[Any], Handler]:
    seen: list[Any] = []

    def handler(request: Any) -> Any:
        seen.append(request)
        return httpx2.Response(status, json=response, headers={"request-id": "req_1"})

    return seen, handler


def test_request_shape_for_opus() -> None:
    seen, handler = capture(message())
    b = make("claude-opus-5-5", handler)
    assert b.endpoint_class is EndpointClass.REMOTE and b.strict_schema
    reply = b.classify(REQ)
    assert reply.text == GOOD and not reply.refused
    req = seen[0]
    body = json.loads(req.content)
    assert req.url.path == "/v1/messages"
    # anthropic 2.6.0 sends the key as a bearer token (older majors used x-api-key).
    assert KEY in (req.headers.get("x-api-key", ""), req.headers.get("authorization", "")[7:])
    assert FALLBACK_BETA in req.headers["anthropic-beta"]
    assert body["fallbacks"] == "default"
    assert body["model"] == "claude-opus-5-5"
    assert body["output_config"] == {
        "effort": "low",
        "format": {"type": "json_schema", "schema": REQ.schema},
    }
    # Never sent on these models: thinking off / budgets, sampling params, prefill.
    for forbidden in ("thinking", "temperature", "top_p", "top_k"):
        assert forbidden not in body
    assert [m["role"] for m in body["messages"]] == ["user"]
    assert body["system"] == "system"
    assert body["max_tokens"] > REQ.max_tokens  # room for adaptive thinking


def test_haiku_gets_no_fallback() -> None:
    seen, handler = capture(message(model="claude-haiku-5-5"))
    make("claude-haiku-5-5", handler).classify(REQ)
    body = json.loads(seen[0].content)
    assert "fallbacks" not in body
    assert FALLBACK_BETA not in seen[0].headers.get("anthropic-beta", "")


def test_cost_from_usage() -> None:
    _, handler = capture(message(usage={"input_tokens": 1_000_000, "output_tokens": 100_000}))
    reply = make("claude-opus-5-5", handler).classify(REQ)
    assert reply.usage.cost_usd == pytest.approx(4.0 + 2.0)


def test_cost_from_iterations_prices_each_attempt() -> None:
    usage = {
        "input_tokens": 10,
        "output_tokens": 10,
        "iterations": [
            {
                "type": "message",
                "model": "claude-opus-5-5",
                "input_tokens": 1_000_000,
                "output_tokens": 0,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 0,
            },
            {
                "type": "fallback_message",
                "model": "claude-opus-4-8",
                "input_tokens": 1_000_000,
                "output_tokens": 0,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 0,
            },
        ],
    }
    content = [
        {
            "type": "fallback",
            "from": {"model": "claude-opus-5-5"},
            "to": {"model": "claude-opus-4-8"},
        },
        {"type": "text", "text": GOOD},
    ]
    _, handler = capture(message(usage=usage, content=content, model="claude-opus-4-8"))
    reply = make("claude-opus-5-5", handler).classify(REQ)
    # Opus 5.5 at $4 + an unpriced fallback model at the most expensive known input price.
    assert reply.usage.cost_usd == pytest.approx(4.0 + TABLE.most_expensive().input_per_mtok)
    assert reply.text == GOOD  # the first *text* block, not content[0]


def test_refusal_is_reported_not_read() -> None:
    _, handler = capture(message(stop="refusal", content=[]))
    reply = make("claude-opus-5-5", handler).classify(REQ)
    assert reply.refused and reply.text == ""
    _, handler = capture(message(stop="max_tokens"))
    assert make("claude-opus-5-5", handler).classify(REQ).truncated


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (400, "config"),
        (401, "auth"),
        (403, "forbidden"),
        (404, "not_found"),
        (429, "rate_limited"),
        (500, "server"),
        (529, "server"),
        (402, "config"),
    ],
)
def test_typed_errors_map_to_codes_without_the_key(status: int, code: str) -> None:
    err = {"type": "error", "error": {"type": "x", "message": f"bad {KEY}"}}
    _, handler = capture(err, status)
    with pytest.raises(BackendError) as info:
        make("claude-opus-5-5", handler).classify(REQ)
    assert info.value.code == code
    assert KEY not in str(info.value) and KEY not in info.value.message


def test_connection_errors() -> None:
    def boom(request: Any) -> Any:
        raise httpx2.ConnectError("refused", request=request)

    with pytest.raises(BackendError) as info:
        make("claude-opus-5-5", boom).classify(REQ)
    assert info.value.code == "network"

    def slow(request: Any) -> Any:
        raise httpx2.ReadTimeout("slow", request=request)

    with pytest.raises(BackendError) as info:
        make("claude-opus-5-5", slow).classify(REQ)
    assert info.value.code == "network"


def test_sdk_retries_429_then_succeeds() -> None:
    calls: list[int] = []

    def handler(request: Any) -> Any:
        calls.append(1)
        if len(calls) == 1:
            return httpx2.Response(
                429,
                json={"type": "error", "error": {"type": "rate_limit_error", "message": "slow"}},
                headers={"retry-after-ms": "1"},
            )
        return httpx2.Response(200, json=message())

    assert make("claude-opus-5-5", handler, max_retries=2).classify(REQ).text == GOOD
    assert len(calls) == 2


def test_sdk_missing_and_no_key(monkeypatch: pytest.MonkeyPatch) -> None:
    price = TABLE.get("claude-opus-5-5")
    assert price is not None
    with pytest.raises(BackendError) as info:
        AnthropicBackend("", "claude-opus-5-5", price=price, table=TABLE)
    assert info.value.code == "no_key"
    real_import = builtins.__import__

    def fake_import(name: str, *args: Any, **kw: Any) -> Any:
        if name == "anthropic":
            raise ImportError("no anthropic")
        return real_import(name, *args, **kw)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(BackendError) as info:
        AnthropicBackend(KEY, "claude-opus-5-5", price=price, table=TABLE)
    assert info.value.code == "sdk_missing"


def test_factory_builds_backends() -> None:
    s = AISettings(enabled=True, provider="anthropic")
    b = create_backend(s, table=TABLE, get_key=lambda p: KEY)
    assert isinstance(b, AnthropicBackend) and b.model == "claude-opus-5-5"
    with pytest.raises(BackendError) as info:
        create_backend(s, table=TABLE, get_key=lambda p: None)
    assert info.value.code == "no_key"
    with pytest.raises(UnknownPriceError):
        create_backend(
            AISettings(provider="anthropic", model="claude-x"), table=TABLE, get_key=lambda p: KEY
        )
    oc = create_backend(
        AISettings(provider="openai_compat", base_url="http://127.0.0.1:11434", model="qwen"),
        table=TABLE,
        get_key=lambda p: None,
    )
    assert oc.endpoint_class is EndpointClass.LOOPBACK
    with pytest.raises(UnknownPriceError):
        create_backend(
            AISettings(provider="openai_compat", base_url="https://api.example.com", model="gpt"),
            table=TABLE,
            get_key=lambda p: KEY,
            resolver=lambda h: ["203.0.113.5"],
        )
    remote = create_backend(
        AISettings(
            provider="openai_compat",
            base_url="https://api.example.com",
            model="gpt",
            cost_cap_explicit=True,
        ),
        table=TABLE,
        get_key=lambda p: KEY,
        resolver=lambda h: ["203.0.113.5"],
    )
    assert remote.estimate_cost(1000, 100) is not None
    with pytest.raises(BackendError):
        create_backend(AISettings(provider="bundled"), table=TABLE)
