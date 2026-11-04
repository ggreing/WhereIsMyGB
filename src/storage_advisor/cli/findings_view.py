"""Findings presentation for ``stadv report`` and ``stadv scan`` (DESIGN §10.2, §10.3).

* Risks are shown as text labels (SAFE / LIKELY SAFE / REVIEW / PROTECTED), never by
  colour alone.
* Findings are grouped by (risk, primary rule); structural, protected and unmatched
  findings form their own groups. Every item has a handle ``<scan_uid[:6]>:<finding id>``.
* Native cleanup commands are only ever shown as text.
* Paths are untrusted text: callers render them through ``cli._text.clean`` and
  ``rich.text.Text``.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from rich import box
from rich.console import Console
from rich.table import Table
from rich.text import Text

from storage_advisor.cli._text import clean as _clean
from storage_advisor.core import paths
from storage_advisor.core.models import FindingAction, FindingSource, Risk
from storage_advisor.core.sizes import format_size
from storage_advisor.locales import tr
from storage_advisor.rules import protected as protected_list
from storage_advisor.rules.model import HardlinkRole, Rule
from storage_advisor.rules.native import NATIVE_COMMANDS
from storage_advisor.store.queries import FindingRow

__all__ = [
    "RISK_LABELS",
    "RISK_ORDER",
    "FindingGroup",
    "Guidance",
    "group_findings",
    "guidance",
    "handle",
    "native_step",
    "parse_risks",
    "print_findings",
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

_BLOCK_TEXT = {
    "reparse_point": "link",
    "name_not_unicode": "bad name",
    "cloud_placeholder": "cloud-only",
    "incomplete_listing": "not fully listed",
    "contains_protected": "contains protected items",
    "requires_admin": "needs admin",
    "structural": "structural",
}


def handle(scan_uid: str, finding_id: int) -> str:
    """``<scan_uid[:6]>:<finding id>``."""
    return f"{scan_uid[:6]}:{finding_id}"


def parse_risks(text: str | None) -> tuple[str, ...]:
    """``"safe,review"`` -> ``("safe", "review")``; None -> the default (all but never).
    ``"all"`` selects every risk.

    Raises:
        ValueError: an unknown risk name.
    """
    if text is None:
        return DEFAULT_RISKS
    wanted: list[str] = []
    for part in text.split(","):
        name = part.strip().casefold().replace("-", "_").replace(" ", "_")
        if not name:
            continue
        if name == "all":
            return RISK_ORDER
        if name == "protected":
            name = Risk.NEVER.value
        if name not in RISK_ORDER:
            raise ValueError(f"unknown risk {part.strip()!r} (use {', '.join(RISK_ORDER)})")
        wanted.append(name)
    if not wanted:
        raise ValueError("--risk needs at least one value")
    return tuple(r for r in RISK_ORDER if r in wanted)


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


@dataclass(slots=True)
class FindingGroup:
    key: str
    """Primary rule id, or ``unmatched`` / ``structural`` / ``protected``."""
    risk: str
    title: str
    note: str
    rule: Rule | None = None
    items: list[FindingRow] = field(default_factory=list)

    @property
    def reclaim(self) -> int:
        return sum(f.reclaim_alloc for f in self.items)


def _group_key(f: FindingRow, rules: dict[str, Rule]) -> str:
    if f.source == FindingSource.STRUCTURAL:
        return "structural"
    if f.source == FindingSource.UNMATCHED:
        return "unmatched"
    if f.source == FindingSource.PROTECTED:
        # A protected item is shown under its rule only when that rule is guidance
        # (e.g. Disk Cleanup for %WINDIR%\Temp); a removable-cache rule's restore note
        # would be misleading next to PROTECTED.
        rule = rules.get(f.rule_ids[0]) if f.rule_ids else None
        if rule is None or (rule.action == FindingAction.TRASH and not rule.requires_admin):
            return "protected"
    return f.rule_ids[0] if f.rule_ids else f.source


def group_findings(
    rows: Sequence[FindingRow], rules: dict[str, Rule], lang: str
) -> list[FindingGroup]:
    """Group findings by (risk, primary rule); groups sorted by risk, then reclaim."""
    groups: dict[tuple[str, str], FindingGroup] = {}
    for f in rows:
        key = _group_key(f, rules)
        g = groups.get((f.risk, key))
        if g is None:
            rule = rules.get(key)
            if key == "structural":
                title, note = tr(lang, "group_structural"), tr(lang, "structural_note")
            elif key == "unmatched":
                title, note = tr(lang, "group_unmatched"), tr(lang, "unmatched_note")
            elif key == "protected":
                title, note = tr(lang, "group_protected"), tr(lang, "protected_note")
            elif rule is not None:
                title, note = rule.name.get(lang), rule.regeneration_note.get(lang)
            else:
                title, note = key, ""
            g = groups[(f.risk, key)] = FindingGroup(key, f.risk, title, note, rule)
        g.items.append(f)
    return sorted(groups.values(), key=lambda g: (RISK_ORDER.index(g.risk), -g.reclaim, g.title))


@dataclass(frozen=True, slots=True)
class Guidance:
    command: str
    title: str
    path: str
    size: int
    note: str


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


def guidance(rows: Sequence[FindingRow], rules: dict[str, Rule], lang: str) -> list[Guidance]:
    """Native-command and explain-only items that carry a command to show (largest first)."""
    out: list[Guidance] = []
    for f in rows:
        step = native_step(f, rules, lang)
        if step is None:
            continue
        native_id, title = step
        cmd = NATIVE_COMMANDS[native_id]
        out.append(Guidance(cmd.command, title, f.path, f.reclaim_alloc, cmd.note.get(lang)))
    return sorted(out, key=lambda g: (-g.size, g.command))


def _notes(f: FindingRow, rule: Rule | None, lang: str) -> str:
    notes: list[str] = []
    if f.default_selected:
        notes.append("default")
    if f.sync_root:
        notes.append("sync folder")
    if f.action == FindingAction.NATIVE_COMMAND:
        notes.append("command")
    elif f.action == FindingAction.EXPLAIN_ONLY and f.source == FindingSource.RULE:
        notes.append("explain only")
    if f.block_reason:
        text = _BLOCK_TEXT.get(f.block_reason)
        if text is None and f.block_reason.startswith("protected:"):
            text = f.block_reason.split(":", 1)[1].replace("_", " ")
        notes.append(text or f.block_reason)
    blocked = not f.selectable and f.source in (FindingSource.RULE, FindingSource.UNMATCHED)
    if blocked and f.action == FindingAction.TRASH:
        notes.append("not selectable")
    if rule is not None and rule.requires_closed:
        notes.append(f"{tr(lang, 'close_first')}: {', '.join(rule.requires_closed)}")
    return ", ".join(notes)


def _relative(path: str, base: str | None) -> str:
    if (
        base
        and len(path) > len(base)
        and paths.is_same_or_ancestor(
            paths.key_from_canonical(base), paths.key_from_canonical(path)
        )
    ):
        return path[len(base) :].lstrip("\\/")
    return path


def _count(lang: str, n: int) -> str:
    return tr(lang, "item") if n == 1 else tr(lang, "items", n=n)


def summary_line(totals: dict[str, dict[str, int]], lang: str, risk: str) -> str:
    t = totals[risk]
    text = f"{_count(lang, t['count'])}, {format_size(t['reclaim_bytes'])}"
    if t["default_selected_bytes"]:
        size = format_size(t["default_selected_bytes"])
        text += f" ({tr(lang, 'selected_by_default', size=size)})"
    return text


def print_findings(
    console: Console,
    rows: Sequence[FindingRow],
    *,
    all_rows: Sequence[FindingRow],
    rules: dict[str, Rule],
    scan_uid: str,
    root: str | None,
    lang: str,
    top: int,
    plain: bool,
    notices: Sequence[str] = (),
    risks: Sequence[str] = DEFAULT_RISKS,
) -> None:
    """Render the findings section (summary, groups, commands, notices)."""
    totals = risk_totals(all_rows)
    head = Table(
        title=tr(lang, "findings_title"),
        show_header=False,
        box=None,
        pad_edge=False,
        title_justify="left",
    )
    head.add_column("risk", style="" if plain else "bold")
    head.add_column("value")
    for risk in (Risk.SAFE.value, Risk.LIKELY_SAFE.value, Risk.REVIEW.value):
        head.add_row(RISK_LABELS[risk], summary_line(totals, lang, risk))
    n_struct = sum(1 for f in all_rows if f.source == FindingSource.STRUCTURAL)
    n_prot = sum(1 for f in all_rows if f.source == FindingSource.PROTECTED)
    head.add_row(
        RISK_LABELS[Risk.NEVER.value],
        f"{tr(lang, 'protected_count', n=n_prot)}, {tr(lang, 'structural_count', n=n_struct)}",
    )
    console.print()
    console.print(head)
    if not all_rows:
        console.print(tr(lang, "no_findings"))
    elif not rows:
        console.print(tr(lang, "no_findings_filter"))

    box_style = None if plain else box.SIMPLE_HEAD
    for g in group_findings(rows, rules, lang):
        console.print()
        label = RISK_LABELS[g.risk]
        header = Text(f"{label}  {g.title}")
        if g.rule is not None or g.key not in ("structural", "unmatched", "protected"):
            header.append(f"  [{g.key}]")
        header.append(f"  {_count(lang, len(g.items))}, {format_size(g.reclaim)}")
        console.print(header if plain else Text(header.plain, style="bold"))
        if g.note:
            console.print(
                Text(
                    f"  {tr(lang, 'regeneration')}: {_clean(g.note)}"
                    if g.rule
                    else f"  {_clean(g.note)}"
                )
            )
        if g.rule is not None and g.rule.native_cleanup and g.rule.action == FindingAction.TRASH:
            cmd = NATIVE_COMMANDS[g.rule.native_cleanup].command
            console.print(Text(f"  {tr(lang, 'alternative')}: {cmd}"))
        if g.rule is not None and g.rule.hardlink_role is not HardlinkRole.NONE:
            console.print(Text(f"  {tr(lang, 'hardlink_note')}"))
        table = Table(box=box_style, show_edge=False, pad_edge=False)
        table.add_column(tr(lang, "handle"), no_wrap=True)
        table.add_column(tr(lang, "reclaim"), justify="right", no_wrap=True)
        table.add_column(tr(lang, "path"), overflow="fold")
        table.add_column(tr(lang, "notes"))
        for f in g.items[:top]:
            table.add_row(
                handle(scan_uid, f.id),
                format_size(f.reclaim_alloc),
                Text(_clean(_relative(f.path, root))),
                _notes(f, g.rule, lang),
            )
        console.print(table)
        more = len(g.items) - top
        if more > 0:
            console.print(tr(lang, "more", n=more))

    hidden = (
        sum(1 for f in all_rows if f.risk == Risk.NEVER.value)
        if Risk.NEVER.value not in risks
        else 0
    )
    if hidden:
        console.print()
        console.print(tr(lang, "hidden_never", n=hidden))

    cmds = guidance(rows, rules, lang)
    if cmds:
        console.print()
        table = Table(title=tr(lang, "run_yourself"), box=box_style, title_justify="left")
        table.add_column(tr(lang, "command"), overflow="fold")
        table.add_column(tr(lang, "target"), overflow="fold")
        table.add_column(tr(lang, "size"), justify="right")
        for c in cmds[:top]:
            table.add_row(
                Text(c.command),
                Text(f"{_clean(c.title)}: {_clean(_relative(c.path, root))}"),
                format_size(c.size),
            )
        console.print(table)

    if notices:
        console.print()
        console.print(Text(f"{tr(lang, 'notices')}:"))
        for n in notices:
            console.print(Text(f"  - {_clean(n)}"))


def findings_json(
    rows: Sequence[FindingRow],
    *,
    all_rows: Sequence[FindingRow],
    rules: dict[str, Rule],
    scan_uid: str,
    lang: str,
    risks: Sequence[str],
    notices: Sequence[str] = (),
) -> dict[str, Any]:
    """The ``findings`` object of ``report --json``."""
    items: list[dict[str, Any]] = []
    for f in rows:
        rule = rules.get(f.rule_ids[0]) if f.rule_ids else None
        native = None
        if rule is not None and rule.native_cleanup:
            native = NATIVE_COMMANDS[rule.native_cleanup].command
        elif f.block_reason in protected_list.GUIDANCE:
            native = NATIVE_COMMANDS[protected_list.GUIDANCE[f.block_reason]].command
        items.append(
            {
                "handle": handle(scan_uid, f.id),
                "id": f.id,
                "target_kind": f.target_kind,
                "path": f.path,
                "source": f.source,
                "rule_ids": list(f.rule_ids),
                "rule_name": None if rule is None else rule.name.get(lang),
                "risk": f.risk,
                "label": RISK_LABELS[f.risk],
                "action": f.action,
                "selectable": f.selectable,
                "default_selected": f.default_selected,
                "sync_root": f.sync_root,
                "bulk_ok": f.bulk_ok,
                "reclaim_bytes": f.reclaim_alloc,
                "shared_bytes": f.shared_alloc,
                "block_reason": f.block_reason,
                "regeneration_note": None if rule is None else rule.regeneration_note.get(lang),
                "requires_closed": [] if rule is None else list(rule.requires_closed),
                "native_command": native,
            }
        )
    return {
        "lang": lang,
        "risks": list(risks),
        "total": len(all_rows),
        "summary": risk_totals(all_rows),
        "structural": sum(1 for f in all_rows if f.source == FindingSource.STRUCTURAL),
        "protected": sum(1 for f in all_rows if f.source == FindingSource.PROTECTED),
        "notices": list(notices),
        "items": items,
    }
