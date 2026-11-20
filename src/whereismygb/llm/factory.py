"""Build the configured backend from :class:`~whereismygb.llm.settings.AISettings`.

* ``bundled``: :class:`~whereismygb.llm.openai_compat.OpenAICompatBackend` on the running
  engine (``llm.engine``), endpoint class ``bundled``, one item per request, the
  single-object schema with ``maxLength``, ``temperature: 0`` and
  ``chat_template_kwargs: {"enable_thinking": false}`` (Qwen; the engine also runs with
  ``--reasoning off``). The cache key's model is the GGUF manifest id.
* ``anthropic``: :class:`~whereismygb.llm.anthropic_backend.AnthropicBackend` with the
  key from the Credential Manager and the model's price.
* ``openai_compat``: the user's base URL and model, the optional stored key. A remote
  endpoint needs a price (from the table, or the most expensive one when the user set an
  explicit cap); a loopback one is free.

Raises :class:`~whereismygb.llm.backend.BackendError` (``no_key``, ``config``,
``sdk_missing``) or :class:`~whereismygb.llm.pricing.UnknownPriceError`.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from whereismygb.llm import keystore
from whereismygb.llm.anthropic_backend import DEFAULT_MODEL, AnthropicBackend
from whereismygb.llm.backend import BackendError, LLMBackend, Resolver, endpoint_class_for
from whereismygb.llm.engine import EngineHandle
from whereismygb.llm.openai_compat import OpenAICompatBackend, Quirks
from whereismygb.llm.pricing import ModelPrice, PriceTable, resolve_price
from whereismygb.llm.privacy import EndpointClass
from whereismygb.llm.settings import AISettings

__all__ = ["BUNDLED_QUIRKS", "create_backend"]

BUNDLED_QUIRKS = Quirks(
    send_temperature=True,
    extra_body={"chat_template_kwargs": {"enable_thinking": False}},
)


def create_backend(
    settings: AISettings,
    *,
    table: PriceTable,
    engine: EngineHandle | None = None,
    engine_model_id: str = "local",
    get_key: Callable[[str], str | None] = keystore.get_key,
    resolver: Resolver | None = None,
    http_client: Any = None,
) -> LLMBackend:
    """See module docstring."""
    if settings.provider == "bundled":
        if engine is None:
            raise BackendError("config", "the local engine is not running")
        return OpenAICompatBackend(
            engine.base_url,
            engine_model_id,
            api_key=engine.api_key,
            name="bundled",
            endpoint_class=EndpointClass.BUNDLED,
            quirks=BUNDLED_QUIRKS,
            max_batch=1,
        )
    if settings.provider == "anthropic":
        key = get_key("anthropic")
        if not key:
            raise BackendError("no_key", "no Anthropic API key is stored")
        model = settings.model or table.default_model or DEFAULT_MODEL
        price, _assumed = resolve_price(table, model, explicit_cap=settings.cost_cap_explicit)
        return AnthropicBackend(key, model, price=price, table=table, http_client=http_client)
    if settings.provider == "openai_compat":
        if not settings.base_url or not settings.model:
            raise BackendError("config", "set the endpoint URL and the model")
        endpoint = (
            endpoint_class_for(settings.base_url)
            if resolver is None
            else endpoint_class_for(settings.base_url, resolver=resolver)
        )
        remote_price: ModelPrice | None = None
        if endpoint is EndpointClass.REMOTE:
            remote_price, _assumed = resolve_price(
                table, settings.model, explicit_cap=settings.cost_cap_explicit
            )
        return OpenAICompatBackend(
            settings.base_url,
            settings.model,
            api_key=get_key("openai_compat"),
            endpoint_class=endpoint,
            price=remote_price,
        )
    raise BackendError("config", f"unknown provider {settings.provider!r}")
