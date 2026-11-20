r"""AI labelling settings (no GUI in this slice), persisted as JSON in the data folder.

``<data dir>\ai_settings.json``::

    {"schema_version": 1, "enabled": false, "provider": "bundled", "model": null,
     "base_url": null, "cost_cap_usd": 1.0, "cost_cap_explicit": false,
     "privacy": "balanced", "model_dir": null}

* ``enabled``: AI labelling is **off by default** (ADR-0014). Nothing is downloaded,
  started or sent while it is off.
* ``provider``: ``bundled`` (the local engine), ``anthropic`` or ``openai_compat``.
* ``model``: the cloud model id (default ``claude-opus-5-5`` for Anthropic; required for
  ``openai_compat``); ignored for ``bundled``, whose model comes from the model manager.
* ``base_url``: the ``openai_compat`` endpoint.
* ``cost_cap_usd`` / ``cost_cap_explicit``: the remote cost cap (DESIGN §8.4, default
  $1.00); ``cost_cap_explicit`` records that the user set it, which is what lets a model
  without a known price run.
* ``privacy``: ``balanced`` (masking, the default) or ``off`` for a non-bundled endpoint.
* ``model_dir``: a parent folder for the local model instead of ``<data dir>\models``.

A missing, unreadable or invalid file gives the defaults (a bad field falls back to its
default alone). Saving writes a temporary file and replaces the old one, inside the
owned data folder only. The file never holds an API key (those are in the Credential
Manager, ``llm.keystore``).
"""

from __future__ import annotations

import contextlib
import json
import math
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from whereismygb.core.appdirs import is_owned
from whereismygb.core.errors import UnsafeLocationError
from whereismygb.llm.pricing import DEFAULT_COST_CAP_USD
from whereismygb.llm.privacy import PrivacyLevel

__all__ = ["PROVIDERS", "SETTINGS_FILE", "AISettings", "load_settings", "save_settings"]

SETTINGS_FILE = "ai_settings.json"
PROVIDERS = ("bundled", "anthropic", "openai_compat")
_SCHEMA_VERSION = 1
_MAX_CAP_USD = 1000.0


@dataclass(frozen=True, slots=True)
class AISettings:
    enabled: bool = False
    provider: str = "bundled"
    model: str | None = None
    base_url: str | None = None
    cost_cap_usd: float = DEFAULT_COST_CAP_USD
    cost_cap_explicit: bool = False
    privacy: PrivacyLevel = PrivacyLevel.BALANCED
    model_dir: str | None = None

    def to_json(self) -> dict[str, Any]:
        doc = asdict(self)
        doc["privacy"] = self.privacy.value
        return {"schema_version": _SCHEMA_VERSION, **doc}


def _opt_str(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _from_json(doc: Any) -> AISettings:
    s = AISettings()
    if not isinstance(doc, dict):
        return s
    if isinstance(doc.get("enabled"), bool):
        s = replace(s, enabled=doc["enabled"])
    if doc.get("provider") in PROVIDERS:
        s = replace(s, provider=doc["provider"])
    s = replace(s, model=_opt_str(doc.get("model")), base_url=_opt_str(doc.get("base_url")))
    cap = doc.get("cost_cap_usd")
    if (
        isinstance(cap, int | float)
        and not isinstance(cap, bool)
        and math.isfinite(cap)
        and 0 < cap <= _MAX_CAP_USD
    ):
        s = replace(s, cost_cap_usd=float(cap))
    if isinstance(doc.get("cost_cap_explicit"), bool):
        s = replace(s, cost_cap_explicit=doc["cost_cap_explicit"])
    with contextlib.suppress(ValueError):
        s = replace(s, privacy=PrivacyLevel(doc.get("privacy", "balanced")))
    return replace(s, model_dir=_opt_str(doc.get("model_dir")))


def load_settings(data_dir: Path) -> AISettings:
    """The settings in ``data_dir`` (defaults when absent or unreadable)."""
    path = data_dir / SETTINGS_FILE
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 64 * 1024:
            return AISettings()
        return _from_json(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return AISettings()


def save_settings(data_dir: Path, settings: AISettings) -> None:
    """Write the settings (see module docstring).

    Raises:
        UnsafeLocationError: ``data_dir`` is not an owned folder.
        OSError: the file cannot be written.
    """
    if not is_owned(data_dir):
        raise UnsafeLocationError(f"not an owned WhereIsMyGB folder: {data_dir}", code="not_owned")
    path = data_dir / SETTINGS_FILE
    tmp = data_dir / (SETTINGS_FILE + ".tmp")
    tmp.write_text(json.dumps(settings.to_json(), indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
