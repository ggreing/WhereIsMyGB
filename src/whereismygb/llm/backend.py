"""The small protocol every labelling backend implements (DESIGN §8.4).

Backends are synchronous (the GUI runs the labeller in a worker thread). A backend gets
one request (system prompt, user text, output schema, output token limit) and returns the
raw reply text, why the model stopped and the token usage; prompts, parsing and caching
are the runner's job (``llm.runner``), so every backend shares them.

Each backend has an :class:`~whereismygb.llm.privacy.EndpointClass`: ``bundled`` (our
engine), ``loopback`` (another server on this PC) or ``remote``. :func:`endpoint_class_for`
derives it from a URL **without any DNS lookup**: only a literal loopback address
(``127.0.0.0/8``, ``::1``) or ``localhost`` is loopback; every other name is remote. (A
name that resolves to loopback once could resolve elsewhere when the request connects, so
it never gets the loopback treatment: plain HTTP with a key, and no lookup happens before
the user's consent.)

Consent records and stored keys of a user-configured endpoint are per **origin**
(:func:`origin_of`: ``scheme://host:port``), so a changed URL needs a new consent and its
own key.

Failures are :class:`BackendError` with a small set of codes the GUI can turn into a
plain message. Messages never contain an API key (:func:`scrub`).
"""

from __future__ import annotations

import contextlib
import ipaddress
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlsplit

from whereismygb.llm.privacy import EndpointClass

__all__ = [
    "ERROR_CODES",
    "BackendError",
    "LLMBackend",
    "Reply",
    "Request",
    "Usage",
    "endpoint_class_for",
    "host_of",
    "origin_of",
    "call_cancellable",
    "parse_retry_after",
    "scrub",
]

#: Codes of :class:`BackendError`.
ERROR_CODES = (
    "auth",  # 401: the key is wrong or revoked
    "forbidden",  # 403: the key may not use this
    "not_found",  # 404: unknown model or endpoint
    "config",  # another 4xx: the request or the settings are wrong; retrying will not help
    "rate_limited",  # 429 after the retries
    "server",  # 5xx / overloaded after the retries
    "network",  # no connection, timeout
    "bad_response",  # the reply was not what the protocol says
    "sdk_missing",  # the optional SDK is not installed
    "no_key",  # no API key stored
    "insecure",  # an API key would go over plain HTTP to another computer
    "cancelled",
)


class BackendError(Exception):
    """A request failed (``code`` is one of :data:`ERROR_CODES`). ``retry_after``: the
    server's ``retry-after`` in seconds, when it sent one (the runner's backoff uses it)."""

    def __init__(
        self,
        code: str,
        message: str = "",
        *,
        status: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message or code)
        self.code = code
        self.message = message or code
        self.status = status
        self.retry_after = retry_after


def call_cancellable[T](
    fn: Callable[[], T], cancel: threading.Event | None, *, on_cancel: Callable[[], None]
) -> T:
    """``fn()`` on a helper daemon thread; returns its result or raises its exception, or
    raises ``BackendError("cancelled")`` as soon as ``cancel`` is set (then ``on_cancel``
    runs to abort the request where it can; the abandoned call ends on its own timeout).
    Python cannot interrupt a blocking socket read on Windows, so the caller does not wait
    for it."""
    if cancel is None:
        return fn()
    if cancel.is_set():
        raise BackendError("cancelled")
    done = threading.Event()
    box: dict[str, Any] = {}

    def work() -> None:
        try:
            box["value"] = fn()
        except BaseException as exc:  # handed to the caller
            box["error"] = exc
        finally:
            done.set()

    threading.Thread(target=work, name="whereismygb-ai-request", daemon=True).start()
    while not done.wait(0.05):
        if cancel.is_set():
            with contextlib.suppress(Exception):
                on_cancel()
            raise BackendError("cancelled")
    if "error" in box:
        raise box["error"]
    return box["value"]  # type: ignore[no-any-return]


def parse_retry_after(value: str | None, limit_s: float = 60.0) -> float | None:
    """A ``retry-after`` header in seconds (HTTP dates are ignored), at most ``limit_s``."""
    if not value:
        return None
    try:
        return min(limit_s, max(0.0, float(value)))
    except ValueError:
        return None


def scrub(text: str, *secrets: str | None) -> str:
    """``text`` with every given secret replaced by ``***`` (never log or raise a key)."""
    for s in secrets:
        if s:
            text = text.replace(s, "***")
    return text


@dataclass(frozen=True, slots=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float | None = None
    """Actual cost when the backend can price it (remote backends), else None."""


@dataclass(frozen=True, slots=True)
class Request:
    system: str
    user: str
    schema: dict[str, Any]
    batch: bool
    max_tokens: int


@dataclass(frozen=True, slots=True)
class Reply:
    text: str
    refused: bool = False
    """The provider declined (Anthropic ``stop_reason: refusal``, OpenAI content filter):
    the items become ``unknown``."""
    truncated: bool = False
    usage: Usage = Usage()
    model: str = ""


class LLMBackend(Protocol):
    """See module docstring."""

    name: str
    """``bundled``, ``anthropic`` or ``openai_compat``."""
    endpoint_class: EndpointClass
    model: str
    host: str
    """The host the requests go to (shown on the consent screen)."""
    max_batch: int
    """1 for the local engine (single-object schema), up to 25 for cloud backends."""
    strict_schema: bool
    """Send the strict structured-output subset (no ``maxLength``)."""

    def classify(self, request: Request) -> Reply: ...

    def estimate_cost(self, input_tokens: int, max_output_tokens: int) -> float | None:
        """Upper bound in USD for one request, or None when the backend is free or its
        price is unknown."""
        ...


Resolver = Callable[[str], Sequence[str]]
"""Kept for API compatibility: :func:`endpoint_class_for` no longer resolves names."""


def host_of(url: str) -> str:
    """The lower-case host of ``url`` (``""`` when there is none)."""
    return (urlsplit(url).hostname or "").casefold()


def origin_of(url: str) -> str:
    """``scheme://host:port`` of ``url`` (lower case, default port filled in; ``""`` when
    it has no host): what consent records and stored keys are bound to."""
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").casefold()
    if not host:
        return ""
    scheme = parts.scheme.casefold()
    try:
        port = parts.port
    except ValueError:
        port = None
    if port is None:
        port = 443 if scheme == "https" else 80
    shown = f"[{host}]" if ":" in host else host
    return f"{scheme}://{shown}:{port}"


def endpoint_class_for(url: str, *, resolver: Resolver | None = None) -> EndpointClass:
    """``loopback`` or ``remote`` for a user-configured URL, from the URL text alone (see
    module docstring; ``resolver`` is ignored)."""
    host = host_of(url)
    if not host:
        return EndpointClass.REMOTE
    if host == "localhost":
        return EndpointClass.LOOPBACK
    try:
        return (
            EndpointClass.LOOPBACK
            if ipaddress.ip_address(host).is_loopback
            else EndpointClass.REMOTE
        )
    except ValueError:
        return EndpointClass.REMOTE
