"""OpenAI-compatible chat completions over the standard library (DESIGN §8.4, ADR-0014).

Used for the bundled llama-server and for endpoints the user configures (OpenAI, Ollama,
LM Studio, Gemini's OpenAI-compatible endpoint, vLLM). One non-streaming
``POST <base>/v1/chat/completions`` per request through ``http.client`` (no third-party
HTTP library). When the base URL already ends in ``/v1`` or ``/openai`` (Gemini:
``https://generativelanguage.googleapis.com/v1beta/openai``) only ``/chat/completions``
is appended.

**Output format ladder**: ``response_format`` ``json_schema`` -> ``json_object`` ->
prompt instruction only. Only a 400 / 422 whose message is about the response format or
the schema moves one step down (for the rest of this backend's life); any other 400 is a
configuration error and stops at once.

**Token limit parameter**: a 400 / 422 that is not about the schema but names
``max_tokens`` or ``max_completion_tokens`` (OpenAI reasoning models want the latter)
switches to ``max_completion_tokens`` with :data:`REASONING_OVERHEAD` more room, once, for
the rest of this backend's life; it is not a configuration error on the first try.

**Retries** (``max_attempts``, default 5; the factory uses 1 and lets the runner retry, so
every attempt is checked against the cost cap and the run's cancel event): network errors,
408, 409, 429 and 5xx are retried with exponential backoff and full jitter (1 s base, at
most 60 s); a ``retry-after`` header (in seconds) is used instead of the jitter when
present and is handed on in :attr:`BackendError.retry_after`. 401 / 403 stop at once. With
``retry_timeouts=False`` (the bundled engine: one request at a time, a timed-out one is
still running) a timeout is never retried. A :class:`threading.Event` cancels between
attempts, during the waits and **during a request**: setting it shuts the socket down.

An API key goes only in the ``Authorization`` header, never in a message or exception,
and never over plain HTTP to another computer (``insecure``).
"""

from __future__ import annotations

import http.client
import json
import random
import socket
import ssl
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from whereismygb.__about__ import __version__
from whereismygb.llm.backend import (
    BackendError,
    Reply,
    Request,
    Resolver,
    Usage,
    call_cancellable,
    endpoint_class_for,
    host_of,
    origin_of,
    parse_retry_after,
    scrub,
)
from whereismygb.llm.pricing import ModelPrice
from whereismygb.llm.privacy import EndpointClass

__all__ = ["REASONING_OVERHEAD", "STAGES", "OpenAICompatBackend", "Quirks", "chat_url"]

#: The output format ladder, strictest first.
STAGES = ("json_schema", "json_object", "prompt")
_RETRYABLE = frozenset({408, 409, 429})
_SCHEMA_WORDS = ("response_format", "json_schema", "json schema", "schema", "json_object")
_MAX_BODY = 4 * 1024 * 1024
_TOKEN_WORDS = ("max_tokens", "max_completion_tokens")
#: Extra output room once the endpoint asked for ``max_completion_tokens`` (reasoning).
REASONING_OVERHEAD = 1024
_BASE_DELAY_S = 1.0
_MAX_DELAY_S = 60.0


@dataclass(frozen=True, slots=True)
class Quirks:
    """Per-provider differences (DESIGN §8.4 quirks profile)."""

    max_tokens_param: str = "max_tokens"
    """``max_tokens`` or ``max_completion_tokens`` (OpenAI reasoning models)."""
    send_temperature: bool = False
    """Send ``temperature: 0`` (the bundled engine; many cloud reasoning models reject it)."""
    extra_body: Mapping[str, Any] = field(default_factory=dict)
    """Merged into every request body (llama-server: ``chat_template_kwargs``)."""
    reasoning_overhead_tokens: int = 0
    start_stage: str = "json_schema"


def chat_url(base_url: str) -> str:
    """The chat completions URL for a base URL (see module docstring)."""
    base = base_url.rstrip("/")
    path = urlsplit(base).path.casefold()
    if path.endswith(("/v1", "/openai")):
        return base + "/chat/completions"
    return base + "/v1/chat/completions"


class OpenAICompatBackend:
    """See module docstring."""

    def __init__(
        self,
        base_url: str,
        model: str,
        *,
        api_key: str | None = None,
        name: str = "openai_compat",
        endpoint_class: EndpointClass | None = None,
        quirks: Quirks | None = None,
        max_batch: int = 25,
        price: ModelPrice | None = None,
        timeout_s: float = 120.0,
        max_attempts: int = 5,
        cancel: threading.Event | None = None,
        rand: Callable[[], float] = random.random,
        resolver: Resolver | None = None,
        retry_timeouts: bool = True,
    ) -> None:
        parts = urlsplit(base_url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise BackendError("config", f"not an http(s) URL: {scrub(base_url, api_key)}")
        self.name = name
        self.model = model
        self.host = host_of(base_url)
        self.origin = origin_of(base_url)
        if endpoint_class is None:
            endpoint_class = (
                endpoint_class_for(base_url)
                if resolver is None
                else endpoint_class_for(base_url, resolver=resolver)
            )
        self.endpoint_class = endpoint_class
        self.quirks = quirks or Quirks()
        self.max_batch = max(1, max_batch)
        self.strict_schema = endpoint_class is not EndpointClass.BUNDLED
        self.price = price
        self._url = chat_url(base_url)
        self._key = api_key
        self._timeout = timeout_s
        self._attempts = max(1, max_attempts)
        self._cancel = cancel or threading.Event()
        self._rand = rand
        self._stage = STAGES.index(self.quirks.start_stage)
        self._retry_timeouts = retry_timeouts
        self._max_param = self.quirks.max_tokens_param
        self._overhead = self.quirks.reasoning_overhead_tokens

    @property
    def stage(self) -> str:
        """The current step of the output format ladder."""
        return STAGES[self._stage]

    def estimate_cost(self, input_tokens: int, max_output_tokens: int) -> float | None:
        if self.price is None:
            return None
        return self.price.cost(input_tokens, max_output_tokens + self._overhead)

    # -- HTTP --

    def _post(self, body: bytes) -> tuple[int, Mapping[str, str], bytes]:
        parts = urlsplit(self._url)
        if not parts.hostname:
            raise BackendError("config", "the URL has no host")
        conn: http.client.HTTPConnection
        if parts.scheme == "https":
            conn = http.client.HTTPSConnection(
                parts.hostname,
                parts.port,
                timeout=self._timeout,
                context=ssl.create_default_context(),
            )
        else:
            conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=self._timeout)
        target = parts.path + (f"?{parts.query}" if parts.query else "")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": f"WhereIsMyGB/{__version__}",
        }
        if self._key:
            headers["Authorization"] = f"Bearer {self._key}"

        def send() -> tuple[int, Mapping[str, str], bytes]:
            try:
                conn.request("POST", target, body=body, headers=headers)
                resp = conn.getresponse()
                data = resp.read(_MAX_BODY + 1)
                return resp.status, {k.casefold(): v for k, v in resp.getheaders()}, data
            finally:
                conn.close()

        def abort() -> None:
            sock = conn.sock
            if sock is not None:
                sock.shutdown(socket.SHUT_RDWR)

        # A cancel returns at once; the abandoned request ends on its own timeout.
        return call_cancellable(send, self._cancel, on_cancel=abort)

    def _body(self, request: Request) -> bytes:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": request.system},
                {"role": "user", "content": request.user},
            ],
            self._max_param: request.max_tokens + self._overhead,
            "stream": False,
        }
        if self.quirks.send_temperature:
            body["temperature"] = 0
        stage = STAGES[self._stage]
        if stage == "json_schema":
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "classification", "strict": True, "schema": request.schema},
            }
        elif stage == "json_object":
            body["response_format"] = {"type": "json_object"}
        body.update(self.quirks.extra_body)
        return json.dumps(body, ensure_ascii=False).encode("utf-8")

    def _message(self, data: bytes) -> str:
        try:
            doc = json.loads(data[:_MAX_BODY].decode("utf-8", "replace"))
            err = doc.get("error") if isinstance(doc, dict) else None
            if isinstance(err, dict):
                text = str(err.get("message", ""))
            elif isinstance(err, str):
                text = err
            else:
                text = json.dumps(doc)[:300]
        except ValueError:
            text = data[:300].decode("utf-8", "replace")
        return scrub(text[:300], self._key)

    def _wait(self, attempt: int, retry_after: str | None) -> None:
        delay = parse_retry_after(retry_after, _MAX_DELAY_S)
        if delay is None:
            delay = self._rand() * min(_MAX_DELAY_S, _BASE_DELAY_S * 2 ** (attempt - 1))
        if self._cancel.wait(delay):
            raise BackendError("cancelled")

    def classify(self, request: Request) -> Reply:
        if (
            self._key
            and urlsplit(self._url).scheme == "http"
            and self.endpoint_class is EndpointClass.REMOTE
        ):
            raise BackendError("insecure", "an API key is never sent over plain HTTP")
        attempt = 0
        while True:
            if self._cancel.is_set():
                raise BackendError("cancelled")
            try:
                status, headers, data = self._post(self._body(request))
            except (OSError, http.client.HTTPException) as exc:
                if self._cancel.is_set():
                    raise BackendError("cancelled") from None
                attempt += 1
                timed_out = isinstance(exc, TimeoutError)
                if attempt >= self._attempts or (timed_out and not self._retry_timeouts):
                    raise BackendError("network", scrub(str(exc), self._key)) from None
                self._wait(attempt, None)
                continue
            if status == 200:
                return self._reply(data)
            message = self._message(data)
            if status == 401:
                raise BackendError("auth", message, status=status)
            if status == 403:
                raise BackendError("forbidden", message, status=status)
            if status in (400, 422):
                folded = message.casefold()
                if self._max_param == "max_tokens" and any(w in folded for w in _TOKEN_WORDS):
                    self._max_param = "max_completion_tokens"  # a reasoning model
                    self._overhead += REASONING_OVERHEAD
                    continue
                if self._stage < len(STAGES) - 1 and any(w in folded for w in _SCHEMA_WORDS):
                    self._stage += 1
                    continue
                raise BackendError("config", message, status=status)
            if status == 404:
                raise BackendError("not_found", message, status=status)
            if status in _RETRYABLE or 500 <= status <= 599:
                attempt += 1
                if attempt >= self._attempts:
                    code = "rate_limited" if status == 429 else "server"
                    raise BackendError(
                        code,
                        message,
                        status=status,
                        retry_after=parse_retry_after(headers.get("retry-after")),
                    )
                self._wait(attempt, headers.get("retry-after"))
                continue
            raise BackendError("config", message, status=status)

    def _reply(self, data: bytes) -> Reply:
        if len(data) > _MAX_BODY:
            raise BackendError("bad_response", "the reply is too large")
        try:
            doc = json.loads(data.decode("utf-8"))
            choice = doc["choices"][0]
            message = choice.get("message") or {}
            content = message.get("content")
            finish = choice.get("finish_reason")
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise BackendError("bad_response", "the reply is not a chat completion") from None
        if isinstance(content, list):  # content parts
            content = "".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
        usage_doc = doc.get("usage") if isinstance(doc, dict) else None
        tin = tout = 0
        if isinstance(usage_doc, dict):
            tin = int(usage_doc.get("prompt_tokens") or 0)
            tout = int(usage_doc.get("completion_tokens") or 0)
        cost = self.price.cost(tin, tout) if self.price is not None else None
        refused = finish == "content_filter" or bool(message.get("refusal"))
        return Reply(
            text=content if isinstance(content, str) else "",
            refused=refused,
            truncated=finish == "length",
            usage=Usage(tin, tout, cost),
            model=str(doc.get("model") or self.model),
        )
