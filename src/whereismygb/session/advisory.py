"""Merge advisory AI labels into the space view, for display only (ADR-0001, ADR-0014).

:func:`apply_advisory` returns a new :class:`~whereismygb.session.space.SpaceView` whose
items carry ``advisory_label`` (``AI 추정 · <label>`` / ``AI guess · <label>``, template
text only), ``advisory_description`` (the label's ko/en template, the confidence and,
when the model gave one, its short sanitized reason) and ``advisory_code``. Every other
field, above all ``grade``, ``movable``, ``preselected``, ``bulk_ok``, ``pool_item`` and
``block_code``, is copied unchanged: the rules decide, the AI only explains. A result is
applied only to an item the labeller may describe (``llm.features.is_candidate``: rules do
not explain it, at least 100 MiB, never protected / structural / DANGER); anything else is
ignored. The model's free text never goes into ``advisory_label``, which the results list
shows, and the confirm / move dialog shows neither field.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterable

from whereismygb.llm.contract import Confidence, Label
from whereismygb.llm.features import is_candidate
from whereismygb.llm.runner import AIResult
from whereismygb.locales import tr
from whereismygb.session.space import SpaceView

__all__ = ["apply_advisory", "description_text", "label_text"]


def label_text(label: Label, lang: str) -> str:
    """``AI 추정 · 재생성 가능 캐시`` / ``AI guess · Regenerable cache``."""
    return tr(lang, "ai.badge", label=tr(lang, f"ai.label.{label.value}"))


def description_text(label: Label, confidence: Confidence, reason: str, lang: str) -> str:
    """The template text of ``label``, the confidence and the optional model reason."""
    parts = [
        tr(lang, f"ai.desc.{label.value}"),
        tr(lang, "ai.confidence", level=tr(lang, f"ai.confidence.{confidence.value}")),
    ]
    if reason:
        parts.append(tr(lang, "ai.reason", reason=reason))
    return " ".join(parts)


def apply_advisory(view: SpaceView, results: Iterable[AIResult], lang: str) -> SpaceView:
    """See module docstring."""
    by_id = {r.item_id: r for r in results}
    if not by_id:
        return view
    items = []
    for item in view.items:
        r = by_id.get(item.id)
        if r is None or not is_candidate(item):
            items.append(item)
            continue
        c = r.classification
        items.append(
            dataclasses.replace(
                item,
                advisory_label=label_text(c.label, lang),
                advisory_description=description_text(c.label, c.confidence, r.reason, lang),
                advisory_code=c.label.value,
            )
        )
    return SpaceView(tuple(items), view.drives, view.notices)
