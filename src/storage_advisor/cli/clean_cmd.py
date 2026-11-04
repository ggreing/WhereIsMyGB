"""``stadv clean``: preview (default) and recycle-bin execution (DESIGN §7.3, ADR-0004).

* **Preview** (no ``--execute``): the numbered pool of selectable ``trash`` findings of the
  current scan, grouped by risk and rule (``g1``, ``g2``, ...) with text risk labels,
  exclusive/shared sizes and the top paths of each group, the items that are not
  included and why (application running, sync folder without ``--allow-sync-root``,
  path too long, unusable handles), the Recycle Bin capacity line for the selection and
  the selection itself. Nothing is moved.
* **Interactive** (``--execute`` without ``--yes``): the selection grammar
  (``trash.selection``) is read from stdin with Rich prompts until an empty line, then
  a confirmation lists rule ids and their labels (never free text from a model). Batches
  above 10 GB or 1,000 items need ``yes`` typed out. Changed items are reconfirmed one
  by one.
* **Non-interactive** (``--execute --yes``): only explicit ``--select`` handles are moved;
  changed items are skipped; batches above 10 GB / 1,000 items need ``--max-bytes`` /
  ``--max-items``.

``--max-bytes`` / ``--max-items`` also cap every run. The data-folder lock is held for the
whole command. Exit status (``core.errors.ExitCode``): 0 done (or preview), 2 usage,
3 refused (elevated, non-Windows, scan too old/not current, over the limits), 4 some items
were refused or skipped, 1 error or a permanent-delete alarm.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.prompt import Confirm, Prompt
from rich.table import Table
from rich.text import Text

from storage_advisor.cli import findings_view
from storage_advisor.cli._text import clean as _clean
from storage_advisor.cli.report_cmd import _ensure_utf8_stdout
from storage_advisor.core.appdirs import ensure_dirs, resolve_dirs
from storage_advisor.core.errors import ExitCode, StadvError
from storage_advisor.core.lock import DataDirLock
from storage_advisor.core.sizes import format_size
from storage_advisor.locales import detect_lang, tr
from storage_advisor.platform import recycle
from storage_advisor.platform.recycle import StorageSense
from storage_advisor.rules.context import JudgeContext, gather_context
from storage_advisor.rules.loader import load_rules
from storage_advisor.rules.model import Rule
from storage_advisor.store.schema import SCAN_DB_NAME, open_scan_db
from storage_advisor.trash.audit import AuditLog
from storage_advisor.trash.guard import Verdict
from storage_advisor.trash.model import (
    BIG_BATCH_BYTES,
    BIG_BATCH_ITEMS,
    Item,
    ItemResult,
    Outcome,
    Reason,
)
from storage_advisor.trash.selection import HelpRequested, SelectionError, apply_selection
from storage_advisor.trash.service import (
    CleanRequest,
    CleanRuntime,
    Plan,
    VolumePlan,
    build_plan,
    capacity_plan,
    execute,
    scan_gate_for,
)

__all__ = ["parse_size", "register", "runtime_factory", "storage_sense_provider"]

#: Builds the system access of a run (tests replace it with fakes).
runtime_factory: Callable[[], CleanRuntime] = CleanRuntime
#: Storage Sense probe (registry reads only; tests replace it).
storage_sense_provider: Callable[[], StorageSense] = recycle.storage_sense

_SIZE = re.compile(r"(\d+(?:\.\d+)?)\s*([kmgt]?)i?b?", re.IGNORECASE)
_UNITS = {"": 1, "k": 1024, "m": 1024**2, "g": 1024**3, "t": 1024**4}
_OUTCOME_LABELS = {
    Outcome.RECYCLED: "RECYCLED",
    Outcome.REFUSED: "REFUSED",
    Outcome.SKIPPED: "SKIPPED",
    Outcome.PERMANENT: "PERMANENT",
    Outcome.ERROR: "ERROR",
    Outcome.INTERRUPTED: "INTERRUPTED",
    Outcome.TIMEOUT: "TIMEOUT",
}


def parse_size(text: str) -> int:
    """``"500"`` -> 500 bytes; ``"20G"``, ``"1.5GB"``, ``"300MiB"`` (1024-based).

    Raises:
        ValueError: not a size.
    """
    m = _SIZE.fullmatch(text.strip())
    if m is None:
        raise ValueError(f"not a size: {text!r} (examples: 500M, 20G)")
    return int(float(m[1]) * _UNITS[m[2].casefold()])


def _split(values: Sequence[str] | None) -> tuple[str, ...]:
    out: list[str] = []
    for v in values or ():
        out.extend(p.strip() for p in v.split(",") if p.strip())
    return tuple(out)


def _count(lang: str, n: int) -> str:
    return tr(lang, "item") if n == 1 else tr(lang, "items", n=n)


def _reason(lang: str, reason: Reason | None, detail: str = "") -> str:
    if reason is None:
        return ""
    text = tr(lang, f"reason.{reason.value}")
    return f"{text} ({_clean(detail)})" if detail else text


def _title(key: str, rules: dict[str, Rule], lang: str) -> str:
    rule = rules.get(key)
    if rule is not None:
        return f"{rule.name.get(lang)} [{key}]"
    return tr(lang, "clean_no_rule")


def _print_plan(
    console: Console,
    plan: Plan,
    selected: frozenset[int],
    rules: dict[str, Rule],
    lang: str,
    top: int,
    plain: bool,
) -> None:
    row = plan.scan
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(row.finished_at or row.started_at))
    console.print(
        Text(tr(lang, "clean_scan", uid=row.scan_uid[:6], root=_clean(row.root), when=when))
    )
    if not plan.groups:
        console.print(tr(lang, "clean_nothing"))
    for g in plan.groups:
        console.print()
        header = tr(
            lang,
            "clean_group",
            label=findings_view.RISK_LABELS[g.risk],
            n=g.number,
            title=_title(g.key, rules, lang),
            count=_count(lang, len(g.items)),
            size=format_size(g.reclaim),
            shared=format_size(g.shared),
        )
        console.print(Text(header, style="" if plain else "bold"))
        rule = rules.get(g.key)
        if rule is not None and rule.regeneration_note.en:
            note = rule.regeneration_note.get(lang)
            console.print(Text(f"  {tr(lang, 'regeneration')}: {_clean(note)}"))
        table = Table(box=None, show_edge=False, pad_edge=False)
        table.add_column("#", justify="right", no_wrap=True)
        table.add_column(tr(lang, "handle"), no_wrap=True)
        table.add_column(tr(lang, "reclaim"), justify="right", no_wrap=True)
        table.add_column(tr(lang, "clean_selected_col"), no_wrap=True)
        table.add_column(tr(lang, "path"), overflow="fold")
        table.add_column(tr(lang, "notes"))
        for p in g.items[:top]:
            f = p.item.target.finding
            notes: list[str] = []
            if not p.choice.bulk_ok:
                notes.append(tr(lang, "reason.not_bulk"))
            if f.sync_root:
                notes.append("sync folder")
            table.add_row(
                str(p.choice.number),
                p.item.handle,
                format_size(f.reclaim_alloc),
                Text("[x]" if p.choice.finding_id in selected else "[ ]"),
                Text(_clean(f.path)),
                ", ".join(notes),
            )
        console.print(table)
        more = len(g.items) - top
        if more > 0:
            console.print(tr(lang, "more", n=more))
    if plan.excluded:
        console.print()
        table = Table(title=tr(lang, "clean_excluded"), box=None, title_justify="left")
        table.add_column(tr(lang, "handle"), no_wrap=True)
        table.add_column(tr(lang, "size"), justify="right")
        table.add_column(tr(lang, "path"), overflow="fold")
        table.add_column(tr(lang, "clean_reason"))
        for e in plan.excluded:
            table.add_row(
                Text(_clean(e.handle)),
                format_size(e.size) if e.size else "",
                Text(_clean(e.path or "")),
                Text(_reason(lang, e.reason, e.detail)),
            )
        console.print(table)


def _recoverable_note(lang: str) -> str | None:
    """ "items stay recoverable for about N day(s)" when Storage Sense empties the bin."""
    try:
        days = storage_sense_provider().recoverable_days
    except OSError:
        return None
    return None if days is None else tr(lang, "clean_recoverable", days=days)


def _print_selection(
    console: Console,
    plan: Plan,
    selected: frozenset[int],
    lang: str,
    runtime: CleanRuntime,
    note: str | None = None,
) -> list[Item]:
    items = plan.items_for(selected)
    total = sum(i.size for i in items)
    console.print()
    for vp in capacity_plan(items, runtime.volume):
        line = _capacity_line(vp, lang)
        if note is not None and vp.root is not None:
            line += f"; {note}"
        console.print(Text(line))
    console.print(
        Text(tr(lang, "clean_selected", count=_count(lang, len(items)), size=format_size(total)))
    )
    return items


def _capacity_line(vp: VolumePlan, lang: str) -> str:
    if vp.root is None:
        return tr(
            lang,
            "clean_capacity_refused",
            count=_count(lang, vp.over_items),
            size=format_size(vp.over_bytes),
            reason=_reason(lang, vp.reason, vp.detail),
        )
    text = tr(
        lang,
        "clean_capacity",
        root=vp.root,
        cap=format_size(vp.capacity),
        used=format_size(vp.used),
        fit=_count(lang, vp.fit_items),
        fit_size=format_size(vp.fit_bytes),
    )
    if vp.over_items:
        text += tr(
            lang,
            "clean_capacity_over",
            over=_count(lang, vp.over_items),
            over_size=format_size(vp.over_bytes),
        )
    return text


def _interactive_select(
    console: Console,
    plan: Plan,
    selected: frozenset[int],
    lang: str,
    runtime: CleanRuntime,
    note: str | None,
) -> frozenset[int]:
    while True:
        try:
            text = Prompt.ask(tr(lang, "clean_prompt"), console=console, default="")
        except EOFError:
            return selected
        if not text.strip():
            return selected
        try:
            selected = apply_selection(selected, text, plan.choices)
        except HelpRequested as exc:
            console.print(Text(str(exc)))
            continue
        except SelectionError as exc:
            console.print(Text(f"error: {_clean(str(exc))}"))
            continue
        _print_selection(console, plan, selected, lang, runtime, note)


def _confirm(
    console: Console, items: list[Item], rules: dict[str, Rule], lang: str, note: str | None
) -> bool:
    total = sum(i.size for i in items)
    console.print()
    console.print(Text(tr(lang, "clean_confirm_title"), style="bold"))
    by_rule: dict[str, list[Item]] = {}
    for i in items:
        rid = i.target.finding.rule_ids[0] if i.target.finding.rule_ids else "-"
        by_rule.setdefault(rid, []).append(i)
    for rid, group in by_rule.items():
        rule = rules.get(rid)
        label = rule.name.get(lang) if rule is not None else tr(lang, "clean_no_rule")
        risk = findings_view.RISK_LABELS[group[0].target.finding.risk]
        size = format_size(sum(i.size for i in group))
        console.print(Text(f"  {risk}  {rid}  {_clean(label)}: {_count(lang, len(group))}, {size}"))
    count, size = _count(lang, len(items)), format_size(total)
    if note is not None:
        console.print(Text(f"  {note}"))
    try:
        if total > BIG_BATCH_BYTES or len(items) > BIG_BATCH_ITEMS:
            answer = Prompt.ask(tr(lang, "clean_type_yes", count=count, size=size), console=console)
            return answer.strip().casefold() == "yes"
        return Confirm.ask(
            tr(lang, "clean_confirm", count=count, size=size), console=console, default=False
        )
    except EOFError:
        return False


def _fail(console: Console, exc: StadvError) -> typer.Exit:
    console.print(Text(f"error: {_clean(exc.message)}"))
    return typer.Exit(int(exc.exit_code))


def _print_result(console: Console, r: ItemResult, lang: str) -> None:
    line = f"{_OUTCOME_LABELS[r.outcome]:<9}  {r.item.handle}  {_clean(r.item.path)}"
    if r.reason is not None:
        line += f"  - {_reason(lang, r.reason, r.detail)}"
    if r.recycle_path:
        line += f"  -> {_clean(r.recycle_path)}"
    console.print(Text(line))
    unfinished = r.outcome in (Outcome.INTERRUPTED, Outcome.TIMEOUT)
    if unfinished and r.target_present is not True:
        console.print(Text(tr(lang, "clean_unfinished"), style="bold"))
    elif r.alarm or r.reason is Reason.PERMANENT_DELETE:
        console.print(Text(tr(lang, "clean_alarm"), style="bold"))


def _exit_code(results: Sequence[ItemResult]) -> ExitCode:
    failed = (Outcome.PERMANENT, Outcome.TIMEOUT, Outcome.INTERRUPTED)
    if any(r.outcome in failed for r in results):
        return ExitCode.ERROR
    if all(r.outcome is Outcome.RECYCLED for r in results):
        return ExitCode.OK
    return ExitCode.PARTIAL


def clean(
    risk: Annotated[
        str | None,
        typer.Option(
            "--risk", help="Only these risks: safe, likely_safe, review (comma-separated)."
        ),
    ] = None,
    rule: Annotated[str | None, typer.Option("--rule", help="Only this rule id.")] = None,
    category: Annotated[
        str | None, typer.Option("--category", help="Only this rule category (dev, browser, ...).")
    ] = None,
    select: Annotated[
        list[str] | None,
        typer.Option("--select", help="Handles to select (<scan>:<id>, comma-separated)."),
    ] = None,
    exclude: Annotated[
        list[str] | None, typer.Option("--exclude", help="Handles to leave out.")
    ] = None,
    execute_flag: Annotated[
        bool, typer.Option("--execute", help="Move the selection to the Recycle Bin.")
    ] = False,
    yes: Annotated[
        bool, typer.Option("--yes", help="No prompts (needs --select; changed items are skipped).")
    ] = False,
    max_bytes: Annotated[
        str | None,
        typer.Option("--max-bytes", help="Refuse selections above this size (e.g. 20G)."),
    ] = None,
    max_items: Annotated[
        int | None, typer.Option("--max-items", min=1, help="Refuse selections above this count.")
    ] = None,
    allow_sync_root: Annotated[
        bool,
        typer.Option(
            "--allow-sync-root",
            help="Allow items in cloud sync folders (deletions sync to every device).",
        ),
    ] = False,
    top: Annotated[int, typer.Option("--top", min=1, max=1000, help="Rows per group.")] = 10,
    lang: Annotated[
        str | None, typer.Option("--lang", help="en or ko.", show_default=False)
    ] = None,
    plain: Annotated[bool, typer.Option("--plain", help="No styling.")] = False,
) -> None:
    """Preview, then move selected findings to the Recycle Bin (never deletes).

    Exit status: 0 done, 2 usage, 3 refused, 4 some items not moved, 1 error/alarm.
    """
    _ensure_utf8_stdout()
    try:
        language = detect_lang(lang)
        risks = findings_view.parse_risks(risk) if risk is not None else None
        limit_bytes = parse_size(max_bytes) if max_bytes is not None else None
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from None
    console = Console(no_color=plain, highlight=False)
    runtime = runtime_factory()
    if runtime.platform != "win32":
        console.print(
            "stadv clean is disabled on this platform in this version (Windows only, "
            "ADR-0004). Use your file manager; 'stadv report' still works."
        )
        raise typer.Exit(int(ExitCode.REFUSED))
    handles = _split(select)
    if yes and execute_flag and not handles:
        console.print(tr(language, "clean_need_select"))
        raise typer.Exit(int(ExitCode.USAGE))
    request = CleanRequest(
        risks=risks,
        rule=rule,
        category=category,
        select=handles,
        exclude=_split(exclude),
        allow_sync_root=allow_sync_root,
    )
    try:
        dirs = ensure_dirs(resolve_dirs())
        with DataDirLock(dirs.data):
            code = _run(
                console,
                request,
                dirs.data,
                dirs.cache / SCAN_DB_NAME,
                runtime,
                language=language,
                top=top,
                plain=plain,
                execute_flag=execute_flag,
                yes=yes,
                limit_bytes=limit_bytes,
                limit_items=max_items,
                gather=lambda: gather_context(dirs=dirs),
            )
    except KeyboardInterrupt:
        # The executor has already written the item's "after" record (outcome
        # "interrupted"); the data-folder lock was released by the with block.
        console.print(Text(tr(language, "clean_interrupted")))
        raise typer.Exit(int(ExitCode.ERROR)) from None
    except StadvError as exc:
        raise _fail(console, exc) from None
    except OSError as exc:
        raise _fail(console, StadvError(f"clean failed: {exc}", code="io_error")) from None
    if code is not ExitCode.OK:
        raise typer.Exit(int(code))


def _run(
    console: Console,
    request: CleanRequest,
    data_dir: Path,
    db_path: Path,
    runtime: CleanRuntime,
    *,
    language: str,
    top: int,
    plain: bool,
    execute_flag: bool,
    yes: bool,
    limit_bytes: int | None,
    limit_items: int | None,
    gather: Callable[[], JudgeContext],
) -> ExitCode:
    ruleset = load_rules(data_dir)
    rules = ruleset.by_id
    conn = open_scan_db(db_path, readonly=True)
    try:
        plan = build_plan(conn, request, rules=rules, processes=runtime.processes)
    finally:
        conn.close()
    selected = plan.initial
    note = _recoverable_note(language)
    _print_plan(console, plan, selected, rules, language, top, plain)
    items = _print_selection(console, plan, selected, language, runtime, note)
    if not execute_flag:
        console.print(tr(language, "clean_preview_hint"))
        return ExitCode.OK
    # Explicitly requested handles that cannot be used make the run partial.
    requested = set(request.select)
    floor = ExitCode.PARTIAL if any(e.handle in requested for e in plan.excluded) else ExitCode.OK
    if not yes:
        selected = _interactive_select(console, plan, selected, language, runtime, note)
        items = plan.items_for(selected)
    if not items:
        console.print(tr(language, "clean_cancelled"))
        return floor
    total = sum(i.size for i in items)
    max_items = limit_items if limit_items is not None else (BIG_BATCH_ITEMS if yes else None)
    max_size = limit_bytes if limit_bytes is not None else (BIG_BATCH_BYTES if yes else None)
    if (max_items is not None and len(items) > max_items) or (
        max_size is not None and total > max_size
    ):
        console.print(
            tr(
                language,
                "clean_over_limit",
                count=_count(language, len(items)),
                size=format_size(total),
                max_items=max_items if max_items is not None else "-",
                max_size=format_size(max_size) if max_size is not None else "-",
            )
        )
        return ExitCode.REFUSED
    if not yes and not _confirm(console, items, rules, language, note):
        console.print(tr(language, "clean_cancelled"))
        return ExitCode.OK

    def confirm_changed(item: Item, verdict: Verdict) -> bool:
        if yes:
            return False
        stats = verdict.stats
        detail = "" if stats is None else f"{stats.files} files, {format_size(stats.logical)}"
        try:
            return Confirm.ask(
                tr(language, "clean_changed", path=_clean(item.path), detail=detail),
                console=console,
                default=False,
            )
        except EOFError:
            return False

    if yes and note is not None:
        console.print(Text(note))
    ctx = gather()
    console.print()
    results = execute(
        items,
        ctx=ctx,
        rules=rules,
        audit=AuditLog(data_dir),
        scan_gate=scan_gate_for(db_path, request.max_scan_age_s),
        runtime=runtime,
        confirm_changed=confirm_changed,
        allow_sync_root=request.allow_sync_root,
        on_result=lambda r: _print_result(console, r, language),
    )
    counts = {o: sum(1 for r in results if r.outcome is o) for o in Outcome}
    moved = sum(r.item.size for r in results if r.outcome is Outcome.RECYCLED)
    console.print()
    console.print(
        tr(
            language,
            "clean_summary",
            ok=counts[Outcome.RECYCLED],
            total=len(results),
            size=format_size(moved),
            refused=counts[Outcome.REFUSED],
            skipped=counts[Outcome.SKIPPED],
            errors=counts[Outcome.ERROR] + counts[Outcome.PERMANENT] + counts[Outcome.TIMEOUT],
        )
    )
    if counts[Outcome.RECYCLED]:
        console.print(tr(language, "clean_space_note"))
    code = _exit_code(results)
    return floor if code is ExitCode.OK else code


def register(app: typer.Typer) -> None:
    """Attach the ``clean`` command to ``app``."""
    app.command("clean")(clean)
