"""Finding helpers shared by the CLI views and the GUI (DESIGN §10.2, §10.3).

Pure functions over ``FindingRow``: the text risk labels (the same in every language),
handles ``<scan_uid[:6]>:<finding id>``, the native-command step of advisory findings
(only ids of the ``NATIVE_COMMANDS`` allowlist; nothing is ever executed) and the
per-risk totals.
"""

from __future__ import annotations

from collections.abc import Iterable

from storage_advisor.core.models import FindingAction, FindingSource, Risk
from storage_advisor.locales import tr
from storage_advisor.rules import protected as protected_list
from storage_advisor.rules.model import Rule
from storage_advisor.rules.native import NATIVE_COMMANDS
from storage_advisor.store.queries import FindingRow

__all__ = [
    "DEFAULT_RISKS",
    "RISK_LABELS",
    "RISK_ORDER",
    "handle",
    "native_step",
    "risk_totals",
]

RISK_ORDER: tuple[str, ...] = tuple(r.value for r in Risk)
RISK_LABELS: dict[str, str] = {
    Risk.SAFE.value: "SAFE",
    Risk.LIKELY_SAFE.value: "LIKELY SAFE",
    Risk.REVIEW.value: "REVIEW",
    Risk.NEVER.value: "PROTECTED",
}
DEFAULT_RISKS: tuple[str, ...] = (Risk.SAFE.value, Risk.LIKELY_SAFE.value, Risk.REVIEW.value)


def handle(scan_uid: str, finding_id: int) -> str:
    """``<scan_uid[:6]>:<finding id>``."""
    return f"{scan_uid[:6]}:{finding_id}"


def risk_totals(rows: Iterable[FindingRow]) -> dict[str, dict[str, int]]:
    """Per risk over rule/unmatched ``trash`` findings: count, reclaim, selectable and
    default-selected bytes (the same figures ``rules.engine`` reports at scan time)."""
    out = {
        r: {"count": 0, "reclaim_bytes": 0, "selectable": 0, "default_selected_bytes": 0}
        for r in RISK_ORDER
    }
    for f in rows:
        if f.source not in (FindingSource.RULE, FindingSource.UNMATCHED):
            continue
        if f.action != FindingAction.TRASH:
            continue
        t = out[f.risk]
        t["count"] += 1
        t["reclaim_bytes"] += f.reclaim_alloc
        t["selectable"] += int(f.selectable)
        if f.default_selected:
            t["default_selected_bytes"] += f.reclaim_alloc
    return out


def native_step(f: FindingRow, rules: dict[str, Rule], lang: str) -> tuple[str, str] | None:
    """``(native command id, title)`` when ``f`` is a native-command / explain-only item
    or a protected item with a command to show; None otherwise (also for an id that is not
    in the ``NATIVE_COMMANDS`` allowlist)."""
    native_id: str | None = None
    title = ""
    rule = rules.get(f.rule_ids[0]) if f.rule_ids else None
    if rule is not None and rule.native_cleanup and f.action != FindingAction.TRASH:
        native_id, title = rule.native_cleanup, rule.name.get(lang)
    elif f.source == FindingSource.PROTECTED and f.block_reason in protected_list.GUIDANCE:
        native_id = protected_list.GUIDANCE[f.block_reason]
        title = tr(lang, "group_protected")
    if native_id is None or native_id not in NATIVE_COMMANDS:
        return None
    return native_id, title
