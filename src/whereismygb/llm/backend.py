"""The small protocol every labelling backend implements (DESIGN §8.4).

Backends are synchronous (the GUI runs the labeller in a worker thread). A backend gets
one request (system prompt, user text, output schema, output token limit) and returns the
raw reply text, why the model stopped and the token usage; prompts, parsing and caching
are the runner's job (``llm.runner``), so every backend shares them.

Each backend has an :class:`~whereismygb.llm.privacy.EndpointClass`: ``bundled`` (our
engine), ``loopback`` (another server on this PC) or ``remote``. :func:`endpoint_class_for`
derives it from a URL: a literal loopback address or ``localhost`` is loopback; any other
name is loopback only when it resolves *only* to loopback addresses; everything else,
including a name that does not resolve, is remote.

Failures are :class:`BackendError` with a small set of codes the GUI can turn into a
plain message. Messages never contain an API key (:func:`scrub`).
"""

from __future__ import annotations

import ipaddress
import socket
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
    """A request failed (``code`` is one of :data:`ERROR_CODES`)."""

    def __init__(self, code: str, message: str = "", *, status: int | None = None) -> None:
        super().__init__(message or code)
        self.code = code
        self.message = message or code
        self.status = status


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
    """The host the requests go to (consent records are per host)."""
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


def _resolve(host: str) -> Sequence[str]:
    infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    return [str(info[4][0]) for info in infos]


def host_of(url: str) -> str:
    """The lower-case host of ``url`` (``""`` when there is none)."""
    return (urlsplit(url).hostname or "").casefold()


def endpoint_class_for(url: str, *, resolver: Resolver = _resolve) -> EndpointClass:
    """``loopback`` or ``remote`` for a user-configured URL (see module docstring)."""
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
        pass
    try:
        addrs = list(resolver(host))
    except (OSError, UnicodeError):
        return EndpointClass.REMOTE
    try:
        if addrs and all(ipaddress.ip_address(a.split("%")[0]).is_loopback for a in addrs):
            return EndpointClass.LOOPBACK
    except ValueError:
        pass
    return EndpointClass.REMOTE
