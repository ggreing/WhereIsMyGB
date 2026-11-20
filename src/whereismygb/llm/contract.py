"""The advisory labeller's output contract (DESIGN §8.3, ADR-0001, ADR-0014).

Rules decide, the AI only explains: a classification is a *display* label for an item the
rules do not explain, a confidence and an optional short reason. Nothing here can change a
grade, ``movable``, ``preselected``, ``bulk_ok``, the plan or a ``finding`` row.

* :class:`Label` and :class:`Confidence` are the only values a model may produce. Anything
  else (an unknown string, malformed JSON, a missing field) becomes ``unknown`` / ``low``.
* :func:`output_schema` is the JSON schema sent to the backend: one object for the local
  engine (one item per request), ``{"items": [...]}`` with request-local ids for cloud
  batches. ``strict=True`` gives the subset every structured-output provider accepts (no
  string length keywords: the 80-character reason limit is then enforced here).
* :func:`parse_single` / :func:`parse_batch` validate a reply strictly, without pydantic.
* :func:`cap_user_content` applies the DESIGN §8.3 cap: an item with strong user-content
  signals (documents, photos or media make up most of it and no project / tool marker is
  present) never gets a "can go" style label and always has confidence ``low``.
"""

from __future__ import annotations

import enum
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from whereismygb.core.text import clean

__all__ = [
    "BATCH_MAX",
    "BATCH_MIN",
    "PROMPT_VERSION",
    "REASON_MAX",
    "SCHEMA_VERSION",
    "Classification",
    "Confidence",
    "Label",
    "cap_user_content",
    "label_values",
    "output_schema",
    "parse_batch",
    "parse_single",
    "sanitize_reason",
    "unknown",
]

#: Bumped whenever the prompt text changes (part of the cache key, DESIGN §8.7).
PROMPT_VERSION = 2
#: Bumped whenever the output schema or its validation changes (part of the cache key).
SCHEMA_VERSION = 1
#: Longest reason kept (characters, after sanitizing).
REASON_MAX = 80
#: Cloud batch size bounds (DESIGN §8.3 profile: 10-25 folders per request).
BATCH_MIN = 10
BATCH_MAX = 25


class Label(enum.StrEnum):
    """What the model thinks an unexplained item is (DESIGN §8.3)."""

    REGENERABLE_CACHE = "regenerable_cache"
    BUILD_OR_DEPENDENCY_ARTIFACT = "build_or_dependency_artifact"
    INSTALLER_OR_DOWNLOAD_LEFTOVER = "installer_or_download_leftover"
    OLD_BACKUP_OR_ARCHIVE = "old_backup_or_archive"
    ML_MODEL_OR_DATASET = "ml_model_or_dataset"
    INSTALLED_SOFTWARE_OR_SDK = "installed_software_or_sdk"
    MEDIA_OR_GAME_LIBRARY = "media_or_game_library"
    APP_DATA_KEEP = "app_data_keep"
    USER_CONTENT_KEEP = "user_content_keep"
    UNKNOWN = "unknown"


class Confidence(enum.StrEnum):
    LOW = "low"
    MED = "med"
    HIGH = "high"


#: Labels allowed when the user-content cap applies.
_CAPPED_LABELS = frozenset({Label.USER_CONTENT_KEEP, Label.UNKNOWN})


@dataclass(frozen=True, slots=True)
class Classification:
    """One validated result. ``reason`` is sanitized and at most :data:`REASON_MAX` chars
    (possibly holding masking tokens such as ``<D:1a2b3c4d>`` for a masked request)."""

    label: Label
    confidence: Confidence
    reason: str = ""


def unknown() -> Classification:
    """The result used for anything that cannot be trusted or parsed."""
    return Classification(Label.UNKNOWN, Confidence.LOW, "")


_SPACES = re.compile(r"\s+")


def sanitize_reason(text: object) -> str:
    """Free model text made display-safe: control / bidi characters replaced
    (``core.text.clean``), whitespace collapsed, at most :data:`REASON_MAX` characters."""
    if not isinstance(text, str):
        return ""
    out = _SPACES.sub(" ", clean(text)).strip()
    if len(out) > REASON_MAX:
        out = out[: REASON_MAX - 1].rstrip() + "…"
    return out


def _item_schema(*, strict: bool, with_id: bool) -> dict[str, Any]:
    reason: dict[str, Any] = {
        "type": "string",
        "description": f"Why, in at most {REASON_MAX} characters. Optional; may be empty.",
    }
    if not strict:
        reason["maxLength"] = REASON_MAX
    props: dict[str, Any] = {}
    if with_id:
        props["id"] = {"type": "string", "description": "The id of the item, as given."}
    # Order matters: the model writes the label before the reason (DESIGN §8.3).
    props["label"] = {"type": "string", "enum": [lb.value for lb in Label]}
    props["confidence"] = {"type": "string", "enum": [c.value for c in Confidence]}
    props["reason"] = reason
    return {
        "type": "object",
        "properties": props,
        "required": list(props),
        "additionalProperties": False,
    }


def output_schema(*, batch: bool, strict: bool) -> dict[str, Any]:
    """The JSON schema of a reply: one object (``batch=False``, local engine) or
    ``{"items": [...]}`` (cloud batches). ``strict`` drops keywords outside the common
    structured-output subset (``maxLength``)."""
    if not batch:
        return _item_schema(strict=strict, with_id=False)
    return {
        "type": "object",
        "properties": {
            "items": {"type": "array", "items": _item_schema(strict=strict, with_id=True)}
        },
        "required": ["items"],
        "additionalProperties": False,
    }


_FENCE = re.compile(r"^```[a-zA-Z]*\s*|\s*```$")


def _load_object(text: str) -> Mapping[str, Any] | None:
    """The JSON object in ``text``: plain JSON, fenced JSON or (prompt-only replies) the
    outermost ``{...}``. None when there is none."""
    body = _FENCE.sub("", text.strip())
    candidates = [body]
    start, end = body.find("{"), body.rfind("}")
    if 0 <= start < end:
        candidates.append(body[start : end + 1])
    for c in candidates:
        try:
            value = json.loads(c)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    return None


def _classification(obj: Mapping[str, Any]) -> Classification:
    raw_label = obj.get("label")
    try:
        label = Label(raw_label) if isinstance(raw_label, str) else Label.UNKNOWN
    except ValueError:
        return unknown()
    raw_conf = obj.get("confidence")
    try:
        conf = Confidence(raw_conf) if isinstance(raw_conf, str) else Confidence.LOW
    except ValueError:
        conf = Confidence.LOW
    if label is Label.UNKNOWN:
        conf = Confidence.LOW
    return Classification(label, conf, sanitize_reason(obj.get("reason", "")))


def parse_single(text: str | None) -> Classification:
    """Validate a single-object reply; anything invalid is :func:`unknown`."""
    if not text:
        return unknown()
    obj = _load_object(text)
    return unknown() if obj is None else _classification(obj)


def parse_batch(text: str | None, ids: Sequence[str]) -> dict[str, Classification]:
    """Validate a batch reply against the request ids it was sent with. Every id gets a
    result: missing, duplicate-later, malformed entries are :func:`unknown`; ids that were
    not sent are ignored."""
    out = {i: unknown() for i in ids}
    if not text:
        return out
    obj = _load_object(text)
    items = obj.get("items") if obj is not None else None
    if not isinstance(items, list):
        return out
    seen: set[str] = set()
    for entry in items:
        if not isinstance(entry, dict):
            continue
        item_id = entry.get("id")
        if not isinstance(item_id, str) or item_id not in out or item_id in seen:
            continue
        seen.add(item_id)
        out[item_id] = _classification(entry)
    return out


def cap_user_content(c: Classification, *, user_content: bool) -> Classification:
    """Apply the DESIGN §8.3 user-content cap (see module docstring): the label becomes
    ``user_content_keep`` unless it already is that or ``unknown``, and confidence is
    ``low``."""
    if not user_content:
        return c
    label = c.label if c.label in _CAPPED_LABELS else Label.USER_CONTENT_KEEP
    return replace(c, label=label, confidence=Confidence.LOW)


def label_values() -> Iterable[str]:
    """Every label string (used to spot names that try to smuggle a label in)."""
    return (lb.value for lb in Label)
