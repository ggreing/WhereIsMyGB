"""``stadv scan [PATH] [--workers N] [--gentle] [--plain] [--json]``.

Adds a ``scan`` command to ``app`` that calls ``scan.service.run_scan`` (default PATH:
``%USERPROFILE%`` / ``Path.home()``, DESIGN §4.1). ``run_scan`` takes the data-dir lock and
writes scan.db in the cache dir; ``Writer.finish_scan`` aggregates and applies retention.

Output: a preflight block (volume, media, strategy, warnings) before the walk, Rich progress
(disabled by ``--plain``, ``--json`` or a non-TTY stdout), then a summary (entries, dirs,
files, logical vs. allocated size via ``core.sizes.format_size``, cloud-only bytes,
errors/denied dirs, elapsed, entries/s, scan.db size, scan uid prefix) and a "Findings"
block from the rule judge (count and reclaimable size per risk, default-selected size,
protected/structural counts, rule notices such as a TEMP template that was refused).
``--gentle`` is accepted as a placeholder and does not change the scan yet.

Exit status (DESIGN §3.3): 0 completed (also when only single entries could not be read);
4 completed but some folders could not be listed (denied or partial folders); otherwise
``StadvError.exit_code`` (1 error, 3 refused, e.g. a remote root or a sync folder without
``--include-sync-roots``). Unexpected ``OSError`` / ``sqlite3.Error`` exit 1 with an error
message (or JSON error object), never a traceback. Ctrl+C aborts the scan, keeps nothing
and exits 1.
"""

from __future__ import annotations

import io
import json
import os
import sqlite3
import sys
import threading
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.console import Console
from rich.status import Status
from rich.table import Table
from rich.text import Text

from storage_advisor.cli._text import clean as _clean
from storage_advisor.cli.findings_view import RISK_LABELS
from storage_advisor.core import appdirs
from storage_advisor.core.errors import ExitCode, StadvError
from storage_advisor.core.models import Preflight, ProgressCallback, ScanPlan, ScanProgress
from storage_advisor.core.sizes import format_size
from storage_advisor.locales import detect_lang, tr
from storage_advisor.rules.engine import Judgement
from storage_advisor.scan.router import MAX_WORKERS
from storage_advisor.scan.service import ScanOutcome, run_scan
from storage_advisor.store.schema import SCAN_DB_FILES

__all__ = ["db_size", "default_scan_root", "exit_code_for", "register"]


def default_scan_root() -> Path:
    """``%USERPROFILE%`` on Windows, ``Path.home()`` elsewhere (DESIGN §4.1)."""
    profile = os.environ.get("USERPROFILE", "").strip() if sys.platform == "win32" else ""
    return Path(profile) if profile else Path.home()


def _ensure_utf8_stdout() -> None:
    """Reconfigure a piped stdout to UTF-8 (§10.2); terminals keep their encoding."""
    out = sys.stdout
    if not isinstance(out, io.TextIOWrapper) or out.isatty():
        return
    if (out.encoding or "").replace("-", "").lower() == "utf8":
        return
    try:
        out.reconfigure(encoding="utf-8")
    except (OSError, ValueError):
        return


def db_size(outcome: ScanOutcome) -> int | None:
    """Bytes used by scan.db and its ``-wal``/``-shm`` files, or None if unknown."""
    if outcome.db_path is None:
        return None
    total = 0
    for name in SCAN_DB_FILES:
        try:
            total += (outcome.db_path.parent / name).lstat().st_size
        except OSError:
            continue
    return total


def exit_code_for(outcome: ScanOutcome) -> ExitCode:
    """``PARTIAL`` when some folders could not be listed (denied or partial), else ``OK``
    (DESIGN §3.3). Errors on single entries (e.g. a file deleted mid-scan) do not count."""
    stats = outcome.stats
    return ExitCode.PARTIAL if stats.denied_dirs or stats.partial_dirs else ExitCode.OK


def _rate(entries: int, elapsed_s: float) -> float:
    return entries / elapsed_s if elapsed_s > 0 else 0.0


def findings_summary_json(j: Judgement | None) -> dict[str, Any] | None:
    """The ``findings`` object of ``scan --json`` (None when nothing was judged)."""
    if j is None:
        return None
    return {
        "total": len(j.records),
        "by_risk": {
            risk: {
                "count": t.count,
                "reclaim_bytes": t.reclaim,
                "selectable": t.selectable,
                "default_selected_bytes": t.default_selected_reclaim,
            }
            for risk, t in j.totals.items()
        },
        "structural": j.structural,
        "protected": j.protected,
        "commands": j.advisory,
        "notices": [{"code": n.code, "message": n.message} for n in j.notices],
    }


def _outcome_json(outcome: ScanOutcome, *, gentle: bool = False) -> dict[str, Any]:
    row, stats, pre, plan = outcome.scan, outcome.stats, outcome.preflight, outcome.plan
    return {
        "exit_code": int(exit_code_for(outcome)),
        "scan": {
            "uid": row.scan_uid,
            "root": row.root,
            "status": row.status.value,
            "started_at": row.started_at,
            "finished_at": row.finished_at,
            "entries": row.entries,
            "errors": row.errors,
        },
        "plan": {
            "strategy": plan.strategy.value,
            "workers": plan.workers,
            "reason": plan.reason,
            "excluded_keys": list(plan.exclude_keys),
            "gentle": gentle,
        },
        "volume": {
            "media": pre.media.value,
            "fs_type": pre.fs_type.value,
            "cluster_size": pre.cluster_size,
            "free_bytes": pre.free_bytes,
            "total_bytes": pre.total_bytes,
        },
        "stats": {
            "entries": stats.entries,
            "dirs": stats.dirs,
            "files": stats.files,
            "logical_bytes": stats.logical_bytes,
            "alloc_bytes": stats.alloc_bytes,
            "cloud_bytes": stats.cloud_bytes,
            "errors": stats.errors,
            "denied_dirs": stats.denied_dirs,
            "partial_dirs": stats.partial_dirs,
            "reparse_skipped": stats.reparse_skipped,
            "excluded_dirs": stats.excluded_dirs,
            "elapsed_s": round(stats.elapsed_s, 3),
            "entries_per_s": round(_rate(stats.entries, stats.elapsed_s), 1),
            "db_bytes": db_size(outcome),
        },
        "warnings": [{"code": n.code, "message": n.message} for n in pre.warnings],
        "findings": findings_summary_json(outcome.judgement),
    }


def _print_preflight(console: Console, pre: Preflight, plan: ScanPlan) -> None:
    """One block before the walk starts: what is scanned, on what, and how."""
    console.print(Text(f"Scanning {_clean(pre.root)}"))
    volume = f"{pre.media.value} / {_clean(pre.fs_name)}, cluster {format_size(pre.cluster_size)}"
    if pre.total_bytes:
        volume += f", {format_size(pre.free_bytes)} free of {format_size(pre.total_bytes)}"
    console.print(Text(f"  Volume: {volume}"))
    console.print(Text(f"  Plan:   {plan.strategy.value}, {plan.workers} workers"))
    for notice in pre.warnings:
        console.print(Text(f"warning: {_clean(notice.message)}"))


def _print_summary(console: Console, outcome: ScanOutcome) -> None:
    row, stats, pre, plan = outcome.scan, outcome.stats, outcome.preflight, outcome.plan
    table = Table(show_header=False, box=None, pad_edge=False)
    table.add_column("item", style="bold")
    table.add_column("value")
    table.add_row("Root", Text(_clean(row.root)))
    table.add_row("Strategy", f"{plan.strategy.value} ({plan.workers} workers)")
    table.add_row("Media / FS", Text(f"{pre.media.value} / {_clean(pre.fs_name)}"))
    table.add_row("Entries", f"{stats.entries:,}")
    table.add_row("Folders", f"{stats.dirs:,}")
    table.add_row("Files", f"{stats.files:,}")
    table.add_row("Allocated", format_size(stats.alloc_bytes))
    table.add_row("Logical size", format_size(stats.logical_bytes))
    table.add_row("Cloud-only", f"{format_size(stats.cloud_bytes)} (local 0)")
    not_scanned = (
        f"{stats.denied_dirs:,} folders denied, {stats.partial_dirs:,} partly listed; "
        f"{stats.errors:,} errors"
    )
    table.add_row("Not scanned", not_scanned)
    table.add_row(
        "Skipped",
        f"{stats.reparse_skipped:,} links, {stats.excluded_dirs:,} excluded folders",
    )
    table.add_row("Elapsed", f"{stats.elapsed_s:.1f} s")
    table.add_row("Speed", f"{_rate(stats.entries, stats.elapsed_s):,.0f} entries/s")
    size = db_size(outcome)
    if size is not None:
        table.add_row("scan.db", format_size(size))
    table.add_row("Scan", row.scan_uid[:6])
    console.print(table)
    if outcome.judgement is not None:
        _print_findings_summary(console, outcome.judgement)
    if exit_code_for(outcome) is ExitCode.PARTIAL:
        console.print("Some folders could not be listed; their size is not counted.")
    elif stats.errors:
        console.print(f"{stats.errors:,} entries could not be read; they are not counted.")
    console.print("Next: stadv report")


def _print_findings_summary(console: Console, j: Judgement) -> None:
    """The "Findings" block: count and reclaimable size per risk (text labels)."""
    try:
        lang = detect_lang()
    except ValueError:
        lang = "en"
    table = Table(
        title=tr(lang, "findings"),
        show_header=False,
        box=None,
        pad_edge=False,
        title_justify="left",
    )
    table.add_column("risk", style="bold")
    table.add_column("value")
    for risk in ("safe", "likely_safe", "review"):
        t = j.totals.get(risk)
        if t is None:
            continue
        text = f"{tr(lang, 'items', n=t.count)}, {format_size(t.reclaim)}"
        if t.default_selected_reclaim:
            size = format_size(t.default_selected_reclaim)
            text += f" ({tr(lang, 'selected_by_default', size=size)})"
        table.add_row(RISK_LABELS[risk], text)
    table.add_row(
        RISK_LABELS["never"],
        f"{tr(lang, 'protected_count', n=j.protected)}, "
        f"{tr(lang, 'structural_count', n=j.structural)}",
    )
    if j.advisory:
        table.add_row("COMMANDS", tr(lang, "advisory_count", n=j.advisory))
    console.print()
    console.print(table)
    for notice in j.notices:
        console.print(Text(f"note: {_clean(notice.message)}"))


def _progress_text(p: ScanProgress) -> Text:
    rate = (p.dirs + p.files) / p.elapsed_s if p.elapsed_s > 0 else 0.0
    text = Text(
        f"Scanning: {p.dirs:,} folders, {p.files:,} files, "
        f"{format_size(p.alloc_bytes)} allocated, {rate:,.0f} entries/s"
    )
    if p.current:
        current = _clean(p.current)
        if len(current) > 70:
            current = "..." + current[-67:]
        text.append(f"\n{current}", style="dim")
    return text


def _fail(console: Console, exc: StadvError, as_json: bool) -> typer.Exit:
    if as_json:
        typer.echo(
            json.dumps({"error": {"code": exc.code, "message": exc.message}}, ensure_ascii=False)
        )
    else:
        console.print(Text(f"error: {_clean(exc.message)}"))
    return typer.Exit(int(exc.exit_code))


def scan(
    path: Annotated[
        # A plain string on purpose: click.Path would os.stat() the value before the
        # preflight refuses network and device paths, contacting a share.
        str | None,
        typer.Argument(
            help="Folder to scan (default: your user profile).",
            show_default=False,
            metavar="PATH",
        ),
    ] = None,
    workers: Annotated[
        int | None,
        typer.Option(
            "--workers",
            min=1,
            max=MAX_WORKERS,
            help="Worker threads (1 = sequential; at most 2 on HDD or unknown media).",
        ),
    ] = None,
    include_sync_roots: Annotated[
        bool,
        typer.Option(
            "--include-sync-roots",
            help="Also list the local contents of cloud sync folders such as OneDrive "
            "(placeholders are never opened).",
        ),
    ] = False,
    gentle: Annotated[
        bool,
        typer.Option("--gentle", help="Reserved for a lower-impact scan (no effect yet)."),
    ] = False,
    plain: Annotated[bool, typer.Option("--plain", help="No live progress or spinner.")] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Print the result as JSON.")] = False,
) -> None:
    """Scan a folder (metadata only) and store the result for `stadv report`.

    Exit status: 0 done, 4 done but some folders could not be listed, 1 error, 3 refused.
    """
    _ensure_utf8_stdout()
    err_console = Console(stderr=True)
    console = Console()
    root: str | Path = path if path is not None else default_scan_root()
    live = not plain and not as_json and console.is_terminal

    status: Status | None = None
    callback: ProgressCallback | None = None
    if live:
        spinner = console.status(Text("Scanning..."))

        def _update(p: ScanProgress) -> None:
            spinner.update(_progress_text(p))

        status, callback = spinner, _update

    extra_warnings: list[str] = []

    def _on_plan(pre: Preflight, plan: ScanPlan) -> None:
        try:
            warning = appdirs.sync_root_warning(appdirs.resolve_dirs())
        except StadvError:
            warning = None
        if warning:
            extra_warnings.append(warning)
        if not as_json:
            _print_preflight(console, pre, plan)
            for text in extra_warnings:
                console.print(Text(f"warning: {_clean(text)}"))
            if gentle:
                console.print("note: --gentle has no effect yet; scanning normally.")

    cancel = threading.Event()

    def _on_phase(phase: str) -> None:
        if phase != "judging" or as_json:
            return
        if status is not None:
            status.update(Text("Applying rules..."))
        else:
            console.print("Applying rules...")

    def _run() -> ScanOutcome:
        return run_scan(
            root,
            workers=workers,
            progress_cb=callback,
            cancel=cancel,
            on_plan=_on_plan,
            include_sync_roots=include_sync_roots,
            on_phase=_on_phase,
        )

    out_err = console if as_json else err_console
    try:
        if status is not None:
            with status:
                outcome = _run()
        else:
            outcome = _run()
    except KeyboardInterrupt:
        cancel.set()
        err_console.print("Scan interrupted; nothing was saved.")
        raise typer.Exit(int(ExitCode.ERROR)) from None
    except StadvError as exc:
        raise _fail(out_err, exc, as_json) from None
    except (OSError, sqlite3.Error) as exc:
        detail = getattr(exc, "strerror", None) or str(exc)
        err = StadvError(f"the scan failed: {detail}", code="io_error")
        raise _fail(out_err, err, as_json) from None

    if as_json:
        doc = _outcome_json(outcome, gentle=gentle)
        doc["warnings"].extend({"code": "data_in_sync_root", "message": w} for w in extra_warnings)
        typer.echo(json.dumps(doc, ensure_ascii=False, indent=2))
    else:
        _print_summary(console, outcome)
    code = exit_code_for(outcome)
    if code is not ExitCode.OK:
        raise typer.Exit(int(code))


def register(app: typer.Typer) -> None:
    """Attach the ``scan`` command to ``app``."""
    app.command("scan")(scan)
