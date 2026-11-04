"""``stadv history [--limit N] [--lang L] [--plain]`` (DESIGN §7.3).

Lists the items ``stadv clean`` executed (from ``audit.jsonl``, newest first): time,
outcome, original path, the Recycle Bin item (``$R`` path) and whether that item still
exists in the bin, followed by the Storage Sense Recycle Bin auto-clean setting when HKCU
tells it. Read-only; no ``restore`` command yet.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table
from rich.text import Text

from storage_advisor.cli._text import clean as _clean
from storage_advisor.cli.report_cmd import _ensure_utf8_stdout
from storage_advisor.core.appdirs import resolve_dirs
from storage_advisor.core.errors import StadvError
from storage_advisor.core.sizes import format_size
from storage_advisor.locales import detect_lang, tr
from storage_advisor.platform import recycle
from storage_advisor.platform.recycle import StorageSense
from storage_advisor.trash.history import load_history

__all__ = ["register", "storage_sense_provider", "storage_sense_state", "storage_sense_text"]

#: Storage Sense probe (tests replace it; it reads HKCU only).
storage_sense_provider: Callable[[], StorageSense] = recycle.storage_sense


def storage_sense_state(ss: StorageSense, lang: str) -> str:
    """Human text for the Storage Sense state ("on, empties the Recycle Bin after N days")."""
    if ss.enabled is None:
        state = tr(lang, "history_ss_unknown")
    elif not ss.enabled:
        state = tr(lang, "history_ss_off")
    elif ss.recycle_bin_days is None:
        state = tr(lang, "history_ss_on")
    elif ss.recycle_bin_days == 0:
        state = tr(lang, "history_ss_never")
    else:
        state = tr(lang, "history_ss_days", days=ss.recycle_bin_days)
    return state


def storage_sense_text(ss: StorageSense, lang: str) -> str:
    """``Storage Sense: <state>``."""
    return tr(lang, "history_storage_sense", state=storage_sense_state(ss, lang))


def history(
    limit: Annotated[int, typer.Option("--limit", min=1, max=10_000, help="Rows to show.")] = 50,
    lang: Annotated[
        str | None, typer.Option("--lang", help="en or ko.", show_default=False)
    ] = None,
    plain: Annotated[bool, typer.Option("--plain", help="No styling.")] = False,
) -> None:
    """Show what stadv clean moved to the Recycle Bin and whether it is still there."""
    _ensure_utf8_stdout()
    try:
        language = detect_lang(lang)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from None
    console = Console(no_color=plain, highlight=False)
    try:
        hist = load_history(resolve_dirs().data, limit=limit)
    except StadvError as exc:
        console.print(Text(f"error: {_clean(exc.message)}"))
        raise typer.Exit(int(exc.exit_code)) from None
    except OSError as exc:
        console.print(Text(f"error: cannot read audit.jsonl: {exc}"))
        raise typer.Exit(1) from None
    entries = hist.entries
    if not entries:
        console.print(tr(language, "history_empty"))
    else:
        table = Table(title=tr(language, "history_title"), box=None, title_justify="left")
        table.add_column(tr(language, "history_time"), no_wrap=True)
        table.add_column(tr(language, "history_outcome"), overflow="fold")
        table.add_column(tr(language, "size"), justify="right", no_wrap=True)
        table.add_column(tr(language, "history_original"), overflow="fold")
        table.add_column(tr(language, "history_bin"), overflow="fold")
        table.add_column(tr(language, "history_in_bin"), no_wrap=True)
        for e in entries:
            when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(e.time))
            outcome = e.outcome.upper()
            if e.reason:
                outcome += (
                    f" ({tr(language, f'reason.{e.reason}') if _known(e.reason) else e.reason})"
                )
            in_bin = "-" if e.in_bin is None else tr(language, "yes" if e.in_bin else "no")
            table.add_row(
                when,
                Text(_clean(outcome)),
                format_size(e.size),
                Text(_clean(e.path)),
                Text(_clean(e.recycle_path or "-")),
                in_bin,
            )
        console.print(table)
    if hist.skipped:
        console.print(tr(language, "history_skipped", n=hist.skipped))
    console.print()
    console.print(Text(storage_sense_text(storage_sense_provider(), language)))


def _known(reason: str) -> bool:
    from storage_advisor.locales import MESSAGES

    return f"reason.{reason}" in MESSAGES["en"]


def register(app: typer.Typer) -> None:
    """Attach the ``history`` command to ``app``."""
    app.command("history")(history)
