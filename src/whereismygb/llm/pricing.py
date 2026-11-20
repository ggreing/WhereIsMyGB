"""Cloud model prices and the cost guard for remote backends (DESIGN §8.4, ADR-0006).

The price table is data: ``llm/data/cloud_models.json`` (USD per million tokens, with a
``last_verified`` date), optionally overridden entry by entry by a file of the same shape
the user puts at ``<data dir>\\cloud_models.json``. A broken override is ignored (the
reason is returned so the GUI can show it).

:class:`CostGuard` (remote backends only):

* before a run, :meth:`CostGuard.estimate` gives the worst case of the planned requests
  (input estimate plus the full output limit of each request, times a retry factor);
* before each request, :meth:`CostGuard.check` refuses it when the money already spent
  plus that request's worst case would exceed the cap (default $1.00), so the cap is
  never crossed;
* after each request, :meth:`CostGuard.add` records the actual cost from the reply's
  ``usage`` (the worst case when the reply carries none).

A model that is not in the table is refused unless the user set an explicit cap; then
the most expensive price in the table is assumed (:func:`resolve_price`).
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any

__all__ = [
    "DEFAULT_COST_CAP_USD",
    "OVERRIDE_FILE",
    "RETRY_FACTOR",
    "CostCapError",
    "CostGuard",
    "ModelPrice",
    "PriceTable",
    "UnknownPriceError",
    "estimate_tokens",
    "load_price_table",
    "resolve_price",
]

DEFAULT_COST_CAP_USD = 1.0
OVERRIDE_FILE = "cloud_models.json"
#: Retries can repeat a request: the pre-run estimate is multiplied by this.
RETRY_FACTOR = 1.25


class CostCapError(Exception):
    """The next request could cross the cost cap."""


class UnknownPriceError(Exception):
    """The model has no price and no explicit cap was set."""


@dataclass(frozen=True, slots=True)
class ModelPrice:
    model: str
    provider: str
    input_per_mtok: float
    output_per_mtok: float
    server_fallback: bool = False
    """Anthropic server-side refusal fallback (``fallbacks: "default"``) is offered."""
    selectable: bool = True

    def cost(self, input_tokens: int, output_tokens: int) -> float:
        return (
            input_tokens * self.input_per_mtok + output_tokens * self.output_per_mtok
        ) / 1_000_000


@dataclass(frozen=True, slots=True)
class PriceTable:
    models: dict[str, ModelPrice]
    last_verified: str
    default_model: str
    override_error: str | None = None

    def get(self, model: str) -> ModelPrice | None:
        return self.models.get(model)

    def most_expensive(self) -> ModelPrice:
        return max(
            self.models.values(), key=lambda p: (p.output_per_mtok, p.input_per_mtok, p.model)
        )

    def selectable(self, provider: str) -> list[str]:
        return sorted(m for m, p in self.models.items() if p.provider == provider and p.selectable)


def _num(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
        raise ValueError(f"not a price: {value!r}")
    return float(value)


def _parse_models(doc: Any) -> dict[str, ModelPrice]:
    if not isinstance(doc, dict) or not isinstance(doc.get("models"), dict):
        raise ValueError("no 'models' object")
    out: dict[str, ModelPrice] = {}
    for name, entry in doc["models"].items():
        if not isinstance(name, str) or not name or not isinstance(entry, dict):
            raise ValueError(f"bad entry {name!r}")
        out[name] = ModelPrice(
            model=name,
            provider=str(entry.get("provider", "anthropic")),
            input_per_mtok=_num(entry.get("input_per_mtok")),
            output_per_mtok=_num(entry.get("output_per_mtok")),
            server_fallback=bool(entry.get("server_fallback", False)),
            selectable=bool(entry.get("selectable", True)),
        )
    return out


def load_price_table(data_dir: Path | None = None) -> PriceTable:
    """The built-in table merged with ``<data_dir>/cloud_models.json`` when present."""
    text = (
        resources.files("whereismygb.llm")
        .joinpath("data/cloud_models.json")
        .read_text(encoding="utf-8")
    )
    doc = json.loads(text)
    models = _parse_models(doc)
    last_verified = str(doc.get("last_verified", ""))
    error: str | None = None
    if data_dir is not None:
        path = data_dir / OVERRIDE_FILE
        if path.is_file() and not path.is_symlink():
            try:
                over = json.loads(path.read_text(encoding="utf-8"))
                models = {**models, **_parse_models(over)}
                last_verified = str(over.get("last_verified", last_verified))
            except (OSError, ValueError) as exc:
                error = f"{path}: {exc}"
    return PriceTable(models, last_verified, str(doc.get("default_model", "")), error)


def resolve_price(table: PriceTable, model: str, *, explicit_cap: bool) -> tuple[ModelPrice, bool]:
    """``(price, assumed)``: the model's price, or with an explicit cap the most expensive
    one in the table (``assumed=True``).

    Raises:
        UnknownPriceError: the model has no price and there is no explicit cap.
    """
    price = table.get(model)
    if price is not None:
        return price, False
    if not explicit_cap:
        raise UnknownPriceError(model)
    worst = table.most_expensive()
    return ModelPrice(model, worst.provider, worst.input_per_mtok, worst.output_per_mtok), True


def estimate_tokens(text: str) -> int:
    """A deliberately high input token estimate (about 3 characters per token, plus the
    message framing)."""
    return len(text) // 3 + 64


class CostGuard:
    """See module docstring. Thread-safe: one guard may be shared by every run of an app
    session (the GUI keeps one per endpoint, so a run abandoned while its request is still
    in flight and the run that replaces it count against the same cap).

    :meth:`reserve` / :meth:`settle` are the atomic form the runner uses: a reservation of
    the worst case is held while the request is in flight (so two runs cannot both pass
    the check), and settling replaces it with the actual cost (or the worst case when the
    reply carries none, e.g. a failed attempt that may have been billed)."""

    def __init__(self, cap_usd: float) -> None:
        if cap_usd <= 0:
            raise ValueError("the cost cap must be positive")
        self.cap_usd = cap_usd
        self.spent_usd = 0.0
        self.reserved_usd = 0.0
        self._lock = threading.Lock()

    @staticmethod
    def estimate(worst_cases: list[float]) -> float:
        return sum(worst_cases) * RETRY_FACTOR

    def set_cap(self, cap_usd: float) -> None:
        """A new cap (the user changed it); what was spent stays counted."""
        if cap_usd <= 0:
            raise ValueError("the cost cap must be positive")
        with self._lock:
            self.cap_usd = cap_usd

    def _refuse(self, worst_case: float) -> CostCapError:
        return CostCapError(
            f"the next request could cost up to ${worst_case:.4f}; "
            f"${self.spent_usd + self.reserved_usd:.4f} of the ${self.cap_usd:.2f} cap is "
            "spent or reserved"
        )

    def check(self, worst_case: float) -> None:
        with self._lock:
            if self.spent_usd + self.reserved_usd + worst_case > self.cap_usd:
                raise self._refuse(worst_case)

    def add(self, actual: float | None, worst_case: float) -> None:
        with self._lock:
            self.spent_usd += worst_case if actual is None else actual

    def reserve(self, worst_case: float) -> None:
        """Hold ``worst_case`` for a request about to be sent.

        Raises:
            CostCapError: the cap could be crossed (nothing is reserved).
        """
        with self._lock:
            if self.spent_usd + self.reserved_usd + worst_case > self.cap_usd:
                raise self._refuse(worst_case)
            self.reserved_usd += worst_case

    def settle(self, actual: float | None, worst_case: float) -> None:
        """Release the reservation of :meth:`reserve` and book the actual cost (the worst
        case when unknown). An actual cost above the worst case is booked as it is."""
        with self._lock:
            self.reserved_usd = max(0.0, self.reserved_usd - worst_case)
            self.spent_usd += worst_case if actual is None else actual
