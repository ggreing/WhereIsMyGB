"""Claude through the official ``anthropic`` SDK (optional extra ``cloud``, ADR-0014).

The SDK is imported lazily: without the extra, constructing the backend raises
``BackendError("sdk_missing")`` and nothing else in WhereIsMyGB needs it.

Request shape (claude-api skill, Python README / structured outputs / Claude Opus 5.5
migration notes, read 2026-11-20):

* ``client.beta.messages.create`` with ``output_config={"effort": "low", "format":
  {"type": "json_schema", "schema": ...}}``: structured output with the raw schema form
  (``messages.parse`` needs a pydantic model; core stays without pydantic) and low effort.
  Thinking cannot be disabled on Claude Opus 5.5 (``thinking: disabled`` and
  ``budget_tokens`` are 400s), so ``thinking`` is never sent and ``max_tokens`` leaves
  room for it (``reasoning_overhead``).
* No ``temperature`` / ``top_p`` / ``top_k`` (400 on these models) and no assistant
  prefill.
* Server-side refusal fallback opted in: ``betas=["server-side-fallback-2026-07-01"]``,
  ``fallbacks="default"``, for models whose table entry says ``server_fallback`` (not
  Claude Haiku 5.5, which has none). The docs list no conflict between ``fallbacks`` and
  structured output, so both are sent.
* ``stop_reason == "refusal"`` is checked before the content is read: the items become
  ``unknown``. The reply text is the first ``text`` block (never ``content[0]``).
* Cost from ``usage``: per attempt from ``usage.iterations`` when present (a fallback
  attempt is priced at its own model's rate, or the table's most expensive price when that
  model has none), else the top-level counts.
* No SDK retries (``max_retries=0`` by default): the runner retries with backoff, checks
  its cancel event during the waits and reserves the worst case of every attempt against
  the cost cap (``llm.runner``), so "Stop" never leaves the SDK retrying for minutes. A
  ``retry-after`` header is handed to the runner (``BackendError.retry_after``). With a
  ``cancel`` event, setting it closes the HTTP client, which ends a request in flight.
* :meth:`AnthropicBackend.estimate_cost` is the worst case of one request **including the
  server-side fallback attempt** (the declined attempt and the fallback may both be
  billed; the fallback model is priced at the table's most expensive rate).
* Typed exceptions are caught most-specific first. The API key, the base URL, the timeout
  and the retry count are passed explicitly. The SDK can still read some ``ANTHROPIC_*``
  environment variables of the app's own process (for example extra headers); WhereIsMyGB
  never sets them and does not read them itself (ADR-0014): a user who sets them in their
  own environment changes their own requests only. The key is scrubbed from every message.
"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Any

from whereismygb.llm.backend import (
    BackendError,
    Reply,
    Request,
    Usage,
    call_cancellable,
    host_of,
    origin_of,
    parse_retry_after,
    scrub,
)
from whereismygb.llm.pricing import ModelPrice, PriceTable
from whereismygb.llm.privacy import EndpointClass

if TYPE_CHECKING:
    import anthropic

__all__ = ["DEFAULT_BASE_URL", "DEFAULT_MODEL", "FALLBACK_BETA", "AnthropicBackend"]

DEFAULT_BASE_URL = "https://api.anthropic.com"
DEFAULT_MODEL = "claude-opus-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
#: Room in ``max_tokens`` for adaptive thinking at effort ``low``.
REASONING_OVERHEAD = 2048
_CACHE_WRITE_FACTOR = 1.25


class AnthropicBackend:
    """See module docstring."""

    name = "anthropic"
    endpoint_class = EndpointClass.REMOTE
    strict_schema = True

    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        price: ModelPrice,
        table: PriceTable,
        base_url: str = DEFAULT_BASE_URL,
        max_batch: int = 25,
        max_retries: int = 0,
        timeout_s: float = 120.0,
        reasoning_overhead: int = REASONING_OVERHEAD,
        http_client: Any = None,
        cancel: threading.Event | None = None,
    ) -> None:
        if not api_key:
            raise BackendError("no_key", "no Anthropic API key is stored")
        try:
            import anthropic
        except ImportError:
            raise BackendError(
                "sdk_missing", "install the cloud extra: whereismygb[cloud]"
            ) from None
        self.model = model
        self.host = host_of(base_url)
        self.origin = origin_of(base_url)
        self.max_batch = max(1, max_batch)
        self._cancel = cancel
        self.price = price
        self._table = table
        self._key = api_key
        self._overhead = reasoning_overhead
        self._fallback = price.server_fallback
        self._client = anthropic.Anthropic(
            api_key=api_key,
            base_url=base_url,
            max_retries=max_retries,
            timeout=anthropic.Timeout(timeout_s, connect=10.0),
            http_client=http_client,
        )

    def estimate_cost(self, input_tokens: int, max_output_tokens: int) -> float | None:
        output = max_output_tokens + self._overhead
        worst = self.price.cost(input_tokens, output)
        if self._fallback:  # the declined attempt and the fallback attempt
            worst += self._table.most_expensive().cost(input_tokens, output)
        return worst

    def classify(self, request: Request) -> Reply:
        # A cancel returns at once and closes the client (no further request can follow);
        # the abandoned request is booked at its worst case by the runner.
        return call_cancellable(
            lambda: self._classify(request), self._cancel, on_cancel=self._client.close
        )

    def _classify(self, request: Request) -> Reply:
        import anthropic

        output_config: Any = {
            "effort": "low",
            "format": {"type": "json_schema", "schema": request.schema},
        }
        messages: Any = [{"role": "user", "content": request.user}]
        max_tokens = request.max_tokens + self._overhead
        try:
            if self._fallback:
                response = self._client.beta.messages.create(
                    model=self.model,
                    max_tokens=max_tokens,
                    system=request.system,
                    messages=messages,
                    output_config=output_config,
                    betas=[FALLBACK_BETA],
                    fallbacks="default",
                )
            else:
                response = self._client.beta.messages.create(
                    model=self.model,
                    max_tokens=max_tokens,
                    system=request.system,
                    messages=messages,
                    output_config=output_config,
                )
        except anthropic.AuthenticationError as e:
            raise BackendError("auth", self._msg(e), status=e.status_code) from None
        except anthropic.PermissionDeniedError as e:
            raise BackendError("forbidden", self._msg(e), status=e.status_code) from None
        except anthropic.NotFoundError as e:
            raise BackendError("not_found", self._msg(e), status=e.status_code) from None
        except anthropic.RateLimitError as e:
            raise BackendError(
                "rate_limited", self._msg(e), status=e.status_code, retry_after=self._after(e)
            ) from None
        except anthropic.BadRequestError as e:
            raise BackendError("config", self._msg(e), status=e.status_code) from None
        except anthropic.InternalServerError as e:
            raise BackendError(
                "server", self._msg(e), status=e.status_code, retry_after=self._after(e)
            ) from None
        except anthropic.APIStatusError as e:
            code = "server" if e.status_code >= 500 else "config"
            raise BackendError(
                code, self._msg(e), status=e.status_code, retry_after=self._after(e)
            ) from None
        except anthropic.APITimeoutError:
            raise BackendError("network", "the request timed out") from None
        except anthropic.APIConnectionError as e:
            raise BackendError("network", scrub(str(e), self._key)) from None
        except anthropic.AnthropicError as e:
            raise BackendError("bad_response", scrub(str(e), self._key)) from None
        tin, tout, cost = self._usage(response.usage)
        usage = Usage(tin, tout, cost)
        if response.stop_reason == "refusal":
            return Reply("", refused=True, usage=usage, model=str(response.model))
        text = next((str(getattr(b, "text", "")) for b in response.content if b.type == "text"), "")
        return Reply(
            text,
            truncated=response.stop_reason == "max_tokens",
            usage=usage,
            model=str(response.model),
        )

    def _msg(self, e: anthropic.APIStatusError) -> str:
        return scrub(str(e.message)[:300], self._key)

    @staticmethod
    def _after(e: anthropic.APIStatusError) -> float | None:
        headers = getattr(getattr(e, "response", None), "headers", None)
        return parse_retry_after(headers.get("retry-after") if headers is not None else None)

    def _price_of(self, model: str | None) -> ModelPrice:
        if not model or model == self.model:
            return self.price
        return self._table.get(model) or self._table.most_expensive()

    def _usage(self, usage: Any) -> tuple[int, int, float]:
        def tokens(u: Any) -> tuple[int, int]:
            tin = int(getattr(u, "input_tokens", 0) or 0)
            read = int(getattr(u, "cache_read_input_tokens", 0) or 0)
            write = int(getattr(u, "cache_creation_input_tokens", 0) or 0)
            return tin + read + round(write * _CACHE_WRITE_FACTOR), int(
                getattr(u, "output_tokens", 0) or 0
            )

        iterations = getattr(usage, "iterations", None) or []
        priced = [
            it for it in iterations if getattr(it, "type", "") in ("message", "fallback_message")
        ]
        if priced:
            total_in = total_out = 0
            cost = 0.0
            for it in priced:
                tin, tout = tokens(it)
                total_in += tin
                total_out += tout
                cost += self._price_of(getattr(it, "model", None)).cost(tin, tout)
            return total_in, total_out, cost
        tin, tout = tokens(usage)
        return tin, tout, self.price.cost(tin, tout)
