"""Run the advisory labeller over a space view (DESIGN §8, ADR-0001, ADR-0014).

:func:`plan_run` picks the candidates (``llm.features.select_candidates``: local cap 20,
cloud cap 200, the rest counted as skipped by the cap), builds each one's feature record
from a read-only scan.db, renders it through the masker for the backend's endpoint class
and privacy level, and computes its cache key from exactly that text. Each item is
rendered with its own masker, so its text and key never depend on the other items of a
batch. :func:`preview_payload` returns the exact texts a run would send, for the consent
screen, and :func:`estimate_cost` the worst case they could cost.

:func:`run_labelling`:

1. serves cache hits first (``state.db``, 30 days);
2. items whose names look like instructions are ``unknown`` without a request;
3. refuses to send anything to a non-bundled backend without a consent record for its
   (provider, origin, privacy level) (:func:`consent_target`: the backend's ``origin``,
   ``scheme://host:port``, else its host), and to a remote backend without a price;
4. classifies the rest: one item per request locally, batches of up to 25 in the cloud;
   before **every attempt** of a remote request the cost guard reserves its worst case
   (settled with the actual cost, or the worst case when the attempt failed and may still
   have been billed); ``guard`` may be shared by every run of an app session, so an
   abandoned run still in flight and the next run count against the same cap;
5. retries ``network``, ``server`` and ``rate_limited`` failures of a non-bundled backend
   (5 attempts, exponential backoff with full jitter from ``retry_base_s``, at most 60 s,
   or the server's ``retry-after``); the bundled engine is never retried. Waits end at
   once when ``cancel`` is set, and no further request is sent;
6. applies the user-content cap, caches valid results, and reports every result through
   ``on_result`` as it arrives;
7. stops between requests when ``cancel`` is set (backends given the same event also end
   a request in flight).

It never raises into the caller: problems end the run with a :class:`RunStatus` code.
The runner writes only ``state.db`` (never scan.db, never ``finding``): results reach
the screen through ``session.advisory``, as display text only.
"""

from __future__ import annotations

import logging
import random
import sqlite3
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from whereismygb.core.models import ScanRow
from whereismygb.llm import contract
from whereismygb.llm.backend import BackendError, LLMBackend, Request
from whereismygb.llm.contract import Classification, Label
from whereismygb.llm.features import (
    CLOUD_CAP,
    LOCAL_CAP,
    Features,
    build_features,
    select_candidates,
)
from whereismygb.llm.pricing import CostCapError, CostGuard, estimate_tokens
from whereismygb.llm.privacy import (
    EndpointClass,
    Identity,
    Masker,
    PrivacyLevel,
    SecretKey,
    needs_masking,
)
from whereismygb.llm.prompt import Rendered, max_tokens_for, render_item, system_prompt, user_text
from whereismygb.llm.state import CacheMeta, ConsentStore, ResultCache, cache_key
from whereismygb.session.space import SpaceView
from whereismygb.store import queries
from whereismygb.store.schema import open_scan_db

__all__ = [
    "FATAL_ERRORS",
    "AIResult",
    "PlannedItem",
    "PlannedRequest",
    "RunPlan",
    "RunStatus",
    "consent_target",
    "estimate_cost",
    "plan_run",
    "preview_payload",
    "run_labelling",
]

_log = logging.getLogger(__name__)

#: Backend errors that end the run (anything else skips that request's items).
FATAL_ERRORS = frozenset(
    {
        "auth",
        "forbidden",
        "not_found",
        "config",
        "no_key",
        "sdk_missing",
        "insecure",
        "rate_limited",
        "server",
        "network",
    }
)
#: Backend errors retried by the runner (non-bundled backends only).
RETRYABLE_ERRORS = frozenset({"network", "server", "rate_limited"})
#: Attempts per request for a non-bundled backend (the bundled engine: one).
MAX_ATTEMPTS = 5
_MAX_DELAY_S = 60.0


def consent_target(backend: LLMBackend) -> str:
    """What a consent record is bound to: the backend's origin (``scheme://host:port``)
    when it has one, else its host."""
    origin = getattr(backend, "origin", None)
    return origin if isinstance(origin, str) and origin else backend.host


@dataclass(frozen=True, slots=True)
class AIResult:
    """One item's advisory result (display only)."""

    item_id: str
    classification: Classification
    """As validated and stored (a masked request's reason may hold tokens)."""
    reason: str
    """The reason for display: tokens resolved against the item's own names."""
    source: str
    """``cache``, ``model`` or ``local`` (an unsafe name, labelled without a request)."""


@dataclass(frozen=True, slots=True)
class RunStatus:
    code: str
    """``done``, ``cancelled``, ``no_candidates``, ``no_consent``, ``unknown_price``,
    ``cost_cap``, ``error`` (``error`` holds the backend code) or ``internal``."""
    error: str | None = None
    message: str = ""
    candidates: int = 0
    skipped_by_cap: int = 0
    cached: int = 0
    classified: int = 0
    local: int = 0
    unlabelled: int = 0
    """Candidates left without a result (the run stopped early or a request failed)."""
    estimate_usd: float | None = None
    cost_usd: float = 0.0


@dataclass(frozen=True, slots=True)
class PlannedItem:
    features: Features
    rendered: Rendered
    key: str
    masker: Masker = field(repr=False)


@dataclass(frozen=True, slots=True)
class PlannedRequest:
    ids: tuple[str, ...]
    """Request-local ids (``f1``...) for a batch, empty for a single item."""
    items: tuple[PlannedItem, ...]
    request: Request
    worst_cost_usd: float | None


@dataclass(frozen=True, slots=True)
class RunPlan:
    items: tuple[PlannedItem, ...]
    skipped_by_cap: int
    meta: CacheMeta
    privacy: PrivacyLevel
    missing: int = 0
    """Candidates scan.db no longer has."""


def _cap_for(backend: LLMBackend) -> int:
    return LOCAL_CAP if backend.endpoint_class is EndpointClass.BUNDLED else CLOUD_CAP


def plan_run(
    view: SpaceView,
    scan_db: Path,
    backend: LLMBackend,
    *,
    lang: str,
    privacy: PrivacyLevel,
    secret: SecretKey | None,
    identity: Identity,
    cap: int | None = None,
) -> RunPlan:
    """See module docstring. ``privacy`` is ignored for the bundled engine (raw paths).

    Raises:
        ValueError: masking is needed but ``secret`` is None.
        OSError / sqlite3.Error / ScanDbUnavailableError: scan.db cannot be read.
    """
    level = (
        PrivacyLevel.BALANCED
        if needs_masking(backend.endpoint_class, privacy)
        else PrivacyLevel.OFF
    )
    base = Masker(secret if level is PrivacyLevel.BALANCED else None, identity, level)
    meta = CacheMeta(
        backend=backend.name,
        endpoint_class=backend.endpoint_class.value,
        model=backend.model,
        privacy_level=level.value,
        key_id=base.key_id,
        lang=lang,
    )
    chosen, skipped = select_candidates(view.items, _cap_for(backend) if cap is None else cap)
    planned: list[PlannedItem] = []
    missing = 0
    if chosen:
        conn = open_scan_db(scan_db, readonly=True)
        try:
            scans: dict[str, ScanRow] = {}
            for item in chosen:
                scan = scans.get(item.scan_uid)
                if scan is None:
                    scan = queries.scan_by_uid(conn, item.scan_uid)
                    if scan is None:
                        missing += 1
                        continue
                    scans[item.scan_uid] = scan
                f = build_features(conn, scan, item)
                if f is None:
                    missing += 1
                    continue
                masker = base.new_request()
                rendered = render_item(f, masker)
                planned.append(
                    PlannedItem(f, rendered, cache_key(rendered.payload(f), meta), masker)
                )
        finally:
            conn.close()
    return RunPlan(tuple(planned), skipped, meta, level, missing)


def _requests(items: Sequence[PlannedItem], backend: LLMBackend, lang: str) -> list[PlannedRequest]:
    batch = backend.max_batch > 1
    schema = contract.output_schema(batch=batch, strict=backend.strict_schema)
    system = system_prompt(lang, batch=batch)
    out: list[PlannedRequest] = []
    size = backend.max_batch if batch else 1
    for start in range(0, len(items), size):
        group = tuple(items[start : start + size])
        if batch:
            ids = tuple(f"f{i + 1}" for i in range(len(group)))
            blocks = [
                render_item(p.features, p.masker.new_request(), rid)
                for rid, p in zip(ids, group, strict=True)
            ]
        else:
            ids = ()
            blocks = [p.rendered for p in group]
        user = user_text(blocks, batch=batch)
        req = Request(system, user, schema, batch, max_tokens_for(len(group), batch=batch))
        worst = backend.estimate_cost(estimate_tokens(system + user), req.max_tokens)
        out.append(PlannedRequest(ids, group, req, worst))
    return out


def preview_payload(plan: RunPlan, backend: LLMBackend, lang: str) -> list[str]:
    """The exact texts (system prompt, then user text) of every request a run would send
    for the items that are not cached or labelled locally (cache state not consulted:
    everything that *could* be sent)."""
    sendable = [p for p in plan.items if not p.features.forced_unknown]
    out: list[str] = []
    for r in _requests(sendable, backend, lang):
        out.append(f"{r.request.system}\n\n{r.request.user}")
    return out


def estimate_cost(plan: RunPlan, backend: LLMBackend, lang: str) -> float | None:
    """The pre-run worst case in USD of sending every item that *could* be sent (as
    :func:`preview_payload`; the consent screen shows it), with the retry factor; None for a
    backend that is not remote or has no price."""
    if backend.endpoint_class is not EndpointClass.REMOTE:
        return None
    sendable = [p for p in plan.items if not p.features.forced_unknown]
    worst = [r.worst_cost_usd for r in _requests(sendable, backend, lang)]
    if any(w is None for w in worst):
        return None
    return CostGuard.estimate([w or 0.0 for w in worst])


def _emit(on_result: Callable[[AIResult], None], result: AIResult) -> None:
    try:
        on_result(result)
    except Exception:
        _log.exception("advisory result callback failed")


def _result(p: PlannedItem, c: Classification, source: str, lang: str) -> AIResult:
    reason = p.masker.unmask(c.reason, p.features.path, p.features.children, lang)
    return AIResult(p.features.item_id, c, contract.sanitize_reason(reason), source)


def run_labelling(
    view: SpaceView,
    *,
    scan_db: Path,
    backend: LLMBackend,
    state: sqlite3.Connection,
    lang: str,
    privacy: PrivacyLevel,
    secret: SecretKey | None,
    identity: Identity,
    on_result: Callable[[AIResult], None],
    cost_cap_usd: float | None = None,
    cancel: threading.Event | None = None,
    cap: int | None = None,
    guard: CostGuard | None = None,
    retry_base_s: float = 1.0,
    rand: Callable[[], float] = random.random,
) -> RunStatus:
    """See module docstring. ``guard``: a cost guard shared with other runs (its cap is
    set to ``cost_cap_usd``); a fresh one when None."""
    try:
        return _run(
            view,
            scan_db=scan_db,
            backend=backend,
            state=state,
            lang=lang,
            privacy=privacy,
            secret=secret,
            identity=identity,
            on_result=on_result,
            cost_cap_usd=cost_cap_usd,
            cancel=cancel or threading.Event(),
            cap=cap,
            guard=guard,
            retry_base_s=retry_base_s,
            rand=rand,
        )
    except Exception as exc:  # never into the caller (the GUI worker)
        _log.exception("advisory labelling failed")
        return RunStatus("internal", message=type(exc).__name__)


def _run(
    view: SpaceView,
    *,
    scan_db: Path,
    backend: LLMBackend,
    state: sqlite3.Connection,
    lang: str,
    privacy: PrivacyLevel,
    secret: SecretKey | None,
    identity: Identity,
    on_result: Callable[[AIResult], None],
    cost_cap_usd: float | None,
    cancel: threading.Event,
    cap: int | None,
    guard: CostGuard | None,
    retry_base_s: float,
    rand: Callable[[], float],
) -> RunStatus:
    plan = plan_run(
        view,
        scan_db,
        backend,
        lang=lang,
        privacy=privacy,
        secret=secret,
        identity=identity,
        cap=cap,
    )
    n = len(plan.items)
    counts = {"cached": 0, "classified": 0, "local": 0}
    if not plan.items:
        return RunStatus("no_candidates", skipped_by_cap=plan.skipped_by_cap)
    cache = ResultCache(state)
    pending: list[PlannedItem] = []
    for p in plan.items:
        if p.features.forced_unknown:
            _emit(on_result, _result(p, contract.unknown(), "local", lang))
            counts["local"] += 1
            continue
        hit = cache.get(p.key)
        if hit is not None:
            _emit(on_result, _result(p, hit.classification, "cache", lang))
            counts["cached"] += 1
            continue
        pending.append(p)

    def status(code: str, **kw: object) -> RunStatus:
        done = counts["cached"] + counts["classified"] + counts["local"]
        return RunStatus(
            code,
            candidates=n,
            skipped_by_cap=plan.skipped_by_cap,
            cached=counts["cached"],
            classified=counts["classified"],
            local=counts["local"],
            unlabelled=n - done,
            **kw,  # type: ignore[arg-type]
        )

    if not pending:
        return status("done")
    bundled = backend.endpoint_class is EndpointClass.BUNDLED
    if not bundled and not ConsentStore(state).has(
        backend.name, consent_target(backend), plan.privacy.value
    ):
        return status("no_consent")
    requests = _requests(pending, backend, lang)
    estimate: float | None = None
    if backend.endpoint_class is EndpointClass.REMOTE:
        if any(r.worst_cost_usd is None for r in requests) or cost_cap_usd is None:
            return status("unknown_price")
        if guard is None:
            guard = CostGuard(cost_cap_usd)
        else:
            guard.set_cap(cost_cap_usd)
        estimate = CostGuard.estimate([r.worst_cost_usd or 0.0 for r in requests])
    else:
        guard = None
    spent_before = guard.spent_usd if guard is not None else 0.0
    attempts_max = 1 if bundled else MAX_ATTEMPTS

    def cost() -> float:
        return guard.spent_usd - spent_before if guard is not None else 0.0

    for r in requests:
        worst = r.worst_cost_usd or 0.0
        attempt = 0
        reply = None
        while reply is None:
            if cancel.is_set():
                return status("cancelled", estimate_usd=estimate, cost_usd=cost())
            if guard is not None:
                try:
                    guard.reserve(worst)
                except CostCapError as exc:
                    return status(
                        "cost_cap", message=str(exc), estimate_usd=estimate, cost_usd=cost()
                    )
            try:
                reply = backend.classify(r.request)
            except BackendError as exc:
                if guard is not None:
                    guard.settle(None, worst)  # a failed attempt may still have been billed
                if exc.code == "cancelled" or cancel.is_set():
                    return status("cancelled", estimate_usd=estimate, cost_usd=cost())
                attempt += 1
                if exc.code in RETRYABLE_ERRORS and attempt < attempts_max:
                    delay = exc.retry_after
                    if delay is None:
                        delay = rand() * min(_MAX_DELAY_S, retry_base_s * 2 ** (attempt - 1))
                    if cancel.wait(delay):
                        return status("cancelled", estimate_usd=estimate, cost_usd=cost())
                    continue
                if exc.code in FATAL_ERRORS:
                    return status(
                        "error",
                        error=exc.code,
                        message=exc.message,
                        estimate_usd=estimate,
                        cost_usd=cost(),
                    )
                break  # bad_response: these items stay unlabelled
        if reply is None:
            continue
        if guard is not None:
            guard.settle(reply.usage.cost_usd, worst)
        if reply.refused:
            results = {p.key: contract.unknown() for p in r.items}
            cacheable = False
        elif r.request.batch:
            parsed = contract.parse_batch(reply.text, r.ids)
            results = {p.key: parsed[rid] for rid, p in zip(r.ids, r.items, strict=True)}
            cacheable = not reply.truncated
        else:
            results = {r.items[0].key: contract.parse_single(reply.text)}
            cacheable = not reply.truncated
        share = len(r.items)
        for p in r.items:
            c = contract.cap_user_content(results[p.key], user_content=p.features.user_content)
            if cacheable and not (c.label is Label.UNKNOWN and not c.reason):
                cache.put(
                    p.key,
                    c,
                    plan.meta,
                    tokens_in=reply.usage.input_tokens // share,
                    tokens_out=reply.usage.output_tokens // share,
                    cost_usd=(
                        reply.usage.cost_usd / share if reply.usage.cost_usd is not None else None
                    ),
                )
            _emit(on_result, _result(p, c, "model", lang))
            counts["classified"] += 1
    return status("done", estimate_usd=estimate, cost_usd=cost())
