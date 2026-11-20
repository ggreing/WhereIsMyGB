"""``whereismygb report [PATH] [--top N] [--risk R,...] [--lang L] [--scan UID] [--plan]
[--plain] [--json]``.

Size view (M1) plus the findings of the rule judge (M2, DESIGN §6, §10). Opens scan.db
read-only from ``core.appdirs.resolve_dirs().cache``
(nothing is created) and selects the scan:

1. ``--scan`` uid prefix (>= 6 hex chars; must be a completed scan); with PATH as well,
   the report starts at PATH inside that scan;
2. else, with PATH: the current scan of PATH (``current_scan(path_key(PATH))``), or the
   newest completed scan whose root contains PATH (the report then starts at
   ``find_dir(path_key(PATH))``);
3. else ``latest_scan``.

A PATH that cannot be resolved (no prefix of it can be opened) is a clean error (exit 1).

Prints a header (``scan_totals``: root, finished time, entries, errors, allocated vs.
logical size, cloud-only size "local 0", areas not scanned, whereismygb's own disk use), the
largest folders up to ``MAX_DEPTH`` levels below the base as a non-overlapping list
(``largest_dirs``), the top N files by allocated size and the folders that were not
scanned (denied, partial, excluded), in 1024-based units (``core.sizes.format_size``),
then the findings (``cli.findings_view``): a per-risk summary, groups by rule with handles
``<scan_uid[:6]>:<finding id>``, text labels SAFE / LIKELY SAFE / REVIEW / PROTECTED,
localized rule names and regeneration notes (``--lang`` / ``WHEREISMYGB_LANG`` / OS language),
native cleanup commands as text, and the rule notices for this system (templates that
cannot be used, refused user rules). ``--risk`` filters the listed findings (default
``safe,likely_safe,review``; ``never`` or ``all`` adds protected and structural items).
With PATH only findings inside PATH are listed.
Flags are shown as text labels (no colour-only meaning); paths are rendered with
``rich.text.Text`` after control characters are replaced. ``--json`` emits the same data.
No usable scan -> exit 1 with a hint to run ``whereismygb scan``.

``--plan`` shows the execution plan of the selected scan instead (``cli.plan_view``,
DESIGN §10.3): Recycle Bin groups and text-only commands in one table ranked by the space
they free, then the Recycle Bin usage and capacity budget, the Storage Sense warning and
the items left out with their reason. A scan that is not the current one of its root is
refused (exit 3), as in ``whereismygb clean``.
"""

from __future__ import annotations

import dataclasses
import io
import json
import os
import sqlite3
import stat
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any

import typer
from rich import box
from rich.console import Console
from rich.table import Table
from rich.text import Text

from whereismygb.cli import findings_view, plan_view
from whereismygb.cli._text import clean as _clean
from whereismygb.core import paths
from whereismygb.core.appdirs import AppDirs, is_owned, resolve_dirs
from whereismygb.core.errors import WhereIsMyGBError
from whereismygb.core.models import DirFlags, FileFlags, ScanRow, ScanStatus
from whereismygb.core.sizes import format_size
from whereismygb.locales import detect_lang
from whereismygb.rules.context import gather_context
from whereismygb.rules.loader import RuleSet, load_rules
from whereismygb.rules.matchers import compile_rules, failure_notices
from whereismygb.rules.model import Rule
from whereismygb.store import queries
from whereismygb.store.queries import DirSummary, FileSummary, FindingRow, ScanTotals
from whereismygb.store.schema import SCAN_DB_FILES, SCAN_DB_NAME, open_scan_db

__all__ = [
    "DRILL_RATIO",
    "MAX_DEPTH",
    "Footprint",
    "ReportData",
    "build_report",
    "dir_flag_labels",
    "file_flag_labels",
    "largest_dirs",
    "register",
    "report_json",
    "tool_footprint",
]

#: Folders are listed down to this many levels below the folder the report is about.
MAX_DEPTH = 3
#: A listed folder is replaced by its child when that child holds at least this share of it.
DRILL_RATIO = 0.8
_NOT_SCANNED_MASK = int(
    DirFlags.DENIED | DirFlags.PARTIAL | DirFlags.EXCLUDED | DirFlags.NAME_LOSSY
)
_FOOTPRINT_MAX_ENTRIES = 100_000

_HINT = "run 'whereismygb scan' first"

_DIR_LABELS: tuple[tuple[DirFlags, str], ...] = (
    (DirFlags.SCAN_ROOT, "root"),
    (DirFlags.CLOUD, "cloud"),
    (DirFlags.CLOUD_DESCENDANT, "has-cloud"),
    (DirFlags.CLOUD_TAGGED, "sync"),
    (DirFlags.REPARSE, "link"),
    (DirFlags.DENIED, "denied"),
    (DirFlags.PARTIAL, "partial"),
    (DirFlags.EXCLUDED, "excluded"),
    (DirFlags.NAME_LOSSY, "bad-name"),
    (DirFlags.COLLAPSED, "collapsed"),
    (DirFlags.LOCKED, "locked"),
    (DirFlags.SYSTEM, "system"),
    (DirFlags.HIDDEN, "hidden"),
)
_FILE_LABELS: tuple[tuple[FileFlags, str], ...] = (
    (FileFlags.CLOUD, "cloud"),
    (FileFlags.CLOUD_TAGGED, "sync"),
    (FileFlags.REPARSE, "link"),
    (FileFlags.REPARSE_NONLINK, "reparse"),
    (FileFlags.COMPRESSED, "compressed"),
    (FileFlags.SPARSE, "sparse"),
    (FileFlags.HARDLINKED, "hardlinked"),
    (FileFlags.NAME_LOSSY, "bad-name"),
    (FileFlags.LOCKED, "locked"),
    (FileFlags.SYSTEM, "system"),
    (FileFlags.HIDDEN, "hidden"),
)


def dir_flag_labels(flags: int) -> list[str]:
    """Text labels for the set ``DirFlags`` bits (stable order)."""
    return [label for bit, label in _DIR_LABELS if flags & bit]


def file_flag_labels(flags: int) -> list[str]:
    """Text labels for the set ``FileFlags`` bits (stable order)."""
    return [label for bit, label in _FILE_LABELS if flags & bit]


class _ReportError(WhereIsMyGBError):
    """Report-specific failure (exit 1)."""


@dataclass(frozen=True, slots=True)
class Footprint:
    """Disk use of whereismygb's own folders (DESIGN §10.1 "the tool's own footprint")."""

    total_bytes: int
    db_bytes: int
    """scan.db plus its ``-wal``/``-shm`` files."""
    roots: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ReportData:
    """Everything one report shows."""

    scan: ScanRow
    totals: ScanTotals
    base: DirSummary
    """The folder the report is about (the scan root, or PATH inside it)."""
    children: list[DirSummary]
    """Direct child folders of ``base`` (largest first)."""
    files: list[FileSummary]
    largest: list[DirSummary] = field(default_factory=list)
    """Non-overlapping largest folders up to ``MAX_DEPTH`` below ``base`` (``largest_dirs``)."""
    not_scanned: list[DirSummary] = field(default_factory=list)
    """Denied, partial and excluded folders of the scan (first N by path)."""
    not_scanned_total: int = 0
    footprint: Footprint | None = None
    findings: list[FindingRow] = field(default_factory=list)
    """Findings inside ``base`` with the selected risks (largest reclaim first)."""
    all_findings: list[FindingRow] = field(default_factory=list)
    """Every finding inside ``base`` (for the summary)."""
    risks: tuple[str, ...] = findings_view.DEFAULT_RISKS


def largest_dirs(
    candidates: Sequence[DirSummary], *, limit: int, drill_ratio: float = DRILL_RATIO
) -> list[DirSummary]:
    """Pick up to ``limit`` folders that do not overlap, largest first.

    ``candidates`` must be ordered by ``alloc`` DESC with ancestors before descendants of
    equal size (as ``queries.subtree_dirs`` returns them). A folder below an already listed
    folder replaces it when it holds at least ``drill_ratio`` of its allocation (the list
    "drills down" into the folder that really holds the space); otherwise it is skipped,
    so no byte is listed twice.
    """
    by_id = {d.id: d for d in candidates}
    selected: dict[int, DirSummary] = {}
    for d in candidates:
        hit: int | None = None
        anc = d.parent_id
        while anc is not None and anc in by_id:
            if anc in selected:
                hit = anc
                break
            anc = by_id[anc].parent_id
        if hit is not None:
            outer = selected[hit]
            if outer.alloc > 0 and d.alloc >= drill_ratio * outer.alloc:
                del selected[hit]
                selected[d.id] = d
        elif len(selected) < limit:
            selected[d.id] = d
    return sorted(selected.values(), key=lambda x: (-x.alloc, x.path))


def _footprint_roots(dirs: AppDirs) -> list[Path]:
    """The distinct existing roots among data, cache and log (nested ones dropped).

    A root is kept only when ``lstat`` shows a real directory (no symlink, junction or other
    reparse point, which would lead outside whereismygb's folders) that carries the
    ``.whereismygb-owned`` marker.
    """
    cands = [Path(os.path.abspath(p)) for p in (dirs.data, dirs.cache, dirs.log)]  # noqa: PTH100
    keys = [paths.key_from_canonical(str(p)) for p in cands]
    roots: list[Path] = []
    for i, p in enumerate(cands):
        nested = any(
            keys[j] != keys[i] and paths.is_same_or_ancestor(keys[j], keys[i])
            for j in range(len(cands))
        )
        duplicate = keys[i] in keys[:i]
        if nested or duplicate:
            continue
        try:
            st = os.lstat(p)
        except OSError:
            continue
        if _is_link_or_reparse(st) or not stat.S_ISDIR(st.st_mode) or not is_owned(p):
            continue
        roots.append(p)
    return roots


def _is_link_or_reparse(st: os.stat_result) -> bool:
    if stat.S_ISLNK(st.st_mode):
        return True
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def tool_footprint(dirs: AppDirs) -> Footprint:
    """Sum the file sizes in whereismygb's own folders without following links or reparse points.

    Only folders whereismygb owns (real directories with the ``.whereismygb-owned`` marker)
    are walked; at most ``_FOOTPRINT_MAX_ENTRIES`` entries are visited. Unreadable entries are
    skipped. Never raises ``OSError``.
    """
    roots = _footprint_roots(dirs)
    total = 0
    seen = 0
    stack = [str(r) for r in roots]
    while stack and seen < _FOOTPRINT_MAX_ENTRIES:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    seen += 1
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if _is_link_or_reparse(st):
                        continue
                    if stat.S_ISDIR(st.st_mode):
                        stack.append(entry.path)
                    else:
                        total += st.st_size
        except OSError:
            continue
    db_bytes = 0
    for name in SCAN_DB_FILES:
        try:
            st = (dirs.cache / name).lstat()
        except OSError:
            continue
        if not _is_link_or_reparse(st):
            db_bytes += st.st_size
    return Footprint(total_bytes=total, db_bytes=db_bytes, roots=tuple(str(r) for r in roots))


def _path_key(path: Path) -> str:
    """``paths.path_key(path)`` as a report error instead of an ``OSError`` traceback.

    Network and device paths are refused without touching them: no scan can cover them.
    """
    text = os.fspath(path)
    device = sys.platform == "win32" and text.replace("/", "\\").startswith("\\\\.\\")
    if paths.is_unc(text) or device:
        raise _ReportError(
            f"{_clean(text)} is a network or device path; whereismygb never scans those",
            code="remote",
        )
    try:
        return paths.path_key(path)
    except OSError as exc:
        raise _ReportError(
            f"cannot resolve {_clean(str(path))}: {exc.strerror or exc}", code="bad_path"
        ) from exc


def _select_scan(
    conn: sqlite3.Connection, key: str | None, path: Path | None, scan_uid: str | None
) -> ScanRow:
    if scan_uid is not None:
        try:
            row = queries.scan_by_uid_prefix(conn, scan_uid)
        except ValueError as exc:
            raise _ReportError(str(exc), code="bad_scan_id") from exc
        if row is None:
            raise _ReportError(
                f"no unique scan matches '{_clean(scan_uid)}'", code="scan_not_found"
            )
        if row.status is not ScanStatus.COMPLETED:
            raise _ReportError(
                f"scan {row.scan_uid[:6]} is {row.status.value}, not completed",
                code="scan_not_completed",
            )
        return row
    if key is None:
        row = queries.latest_scan(conn)
        if row is None:
            raise _ReportError(f"no completed scan found; {_HINT}", code="no_scan")
        return row
    row = queries.current_scan(conn, key)
    if row is not None:
        return row
    for cand in queries.completed_scans(conn):
        if paths.is_same_or_ancestor(cand.root_key, key):
            return cand
    raise _ReportError(f"no completed scan covers {_clean(str(path))}; {_HINT}", code="no_scan")


def build_report(
    conn: sqlite3.Connection,
    *,
    path: Path | None = None,
    scan_uid: str | None = None,
    top: int = 20,
    risks: tuple[str, ...] = findings_view.DEFAULT_RISKS,
) -> ReportData:
    """Select the scan (see module docstring) and load the size view.

    Raises:
        WhereIsMyGBError: no usable scan, PATH cannot be resolved, or PATH is not a scanned
            folder (exit 1).
    """
    key = _path_key(path) if path is not None else None
    row = _select_scan(conn, key, path, scan_uid)
    try:
        totals = queries.scan_totals(conn, row.id)
        base = queries.root_dir(conn, row.id)
    except LookupError as exc:
        raise _ReportError(f"scan {row.scan_uid[:6]} has no folders", code="empty_scan") from exc
    if key is not None and key != row.root_key:
        found = queries.find_dir(conn, row.id, key)
        if found is None:
            raise _ReportError(
                f"{_clean(str(path))} is not a scanned folder in scan {row.scan_uid[:6]}",
                code="dir_not_found",
            )
        base = found
    candidates = [d for _, d in queries.subtree_dirs(conn, base.id, max_depth=MAX_DEPTH)]
    not_scanned = queries.flagged_dirs(conn, row.id, _NOT_SCANNED_MASK, limit=top)
    all_findings = queries.findings(conn, row.id)
    if base.path != row.root:
        base_key = paths.key_from_canonical(base.path)
        all_findings = [
            f
            for f in all_findings
            if paths.is_same_or_ancestor(base_key, paths.key_from_canonical(f.path))
        ]
    return ReportData(
        scan=row,
        totals=totals,
        base=base,
        children=queries.child_dirs(conn, base.id, limit=top),
        files=queries.top_files(conn, base.id, limit=top),
        largest=largest_dirs(candidates, limit=top),
        not_scanned=not_scanned,
        not_scanned_total=queries.count_flagged_dirs(conn, row.id, _NOT_SCANNED_MASK),
        findings=[f for f in all_findings if f.risk in risks],
        all_findings=all_findings,
        risks=risks,
    )


# --- rendering ----------------------------------------------------------------------------------


def _fmt_time(epoch: int | None) -> str:
    if epoch is None:
        return "-"
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(epoch))


def _dir_json(d: DirSummary) -> dict[str, Any]:
    return {
        "path": d.path,
        "files": d.files,
        "logical_bytes": d.logical,
        "alloc_bytes": d.alloc,
        "shared_alloc_bytes": d.shared_alloc,
        "newest_mtime_ns": d.newest_mtime_ns,
        "flags": dir_flag_labels(d.flags),
    }


def report_json(
    data: ReportData,
    *,
    rules: dict[str, Rule] | None = None,
    lang: str = "en",
    notices: Sequence[str] = (),
) -> dict[str, Any]:
    """The ``--json`` document."""
    row, t = data.scan, data.totals
    return {
        "scan": {
            "uid": row.scan_uid,
            "root": row.root,
            "status": row.status.value,
            "started_at": row.started_at,
            "finished_at": row.finished_at,
            "strategy": row.strategy,
            "media": row.media.value,
            "fs_type": row.fs_type,
            "entries": row.entries,
            "errors": row.errors,
        },
        "totals": {
            "dirs": t.dirs,
            "files": t.files,
            "logical_bytes": t.logical,
            "alloc_bytes": t.alloc,
            "cloud_only_bytes": t.cloud_logical,
            "denied_or_partial_dirs": t.denied_dirs,
            "links_skipped": t.reparse_skipped,
            "excluded_dirs": t.excluded_dirs,
        },
        "base": _dir_json(data.base),
        "children": [_dir_json(d) for d in data.children],
        "largest_dirs": [_dir_json(d) for d in data.largest],
        "not_scanned": {
            "total": data.not_scanned_total,
            "dirs": [{"path": d.path, "flags": dir_flag_labels(d.flags)} for d in data.not_scanned],
        },
        "footprint": None
        if data.footprint is None
        else {
            "total_bytes": data.footprint.total_bytes,
            "scan_db_bytes": data.footprint.db_bytes,
            "roots": list(data.footprint.roots),
        },
        "files": [
            {
                "path": f.path,
                "size_bytes": f.size,
                "alloc_bytes": f.alloc_est,
                "mtime_ns": f.mtime_ns,
                "flags": file_flag_labels(f.flags),
            }
            for f in data.files
        ],
        "findings": findings_view.findings_json(
            data.findings,
            all_rows=data.all_findings,
            rules=rules or {},
            scan_uid=row.scan_uid,
            lang=lang,
            risks=data.risks,
            notices=notices,
        ),
    }


def _relative(path: str, base: str) -> str:
    """``path`` relative to ``base`` for table rows (full path if it is not below ``base``)."""
    if len(path) > len(base) and paths.is_same_or_ancestor(
        paths.key_from_canonical(base), paths.key_from_canonical(path)
    ):
        return path[len(base) :].lstrip("\\/")
    return path


_GAP_LABELS = frozenset({"denied", "partial", "excluded", "bad-name"})


def _labels_text(labels: list[str]) -> str:
    return ", ".join(labels)


def _print_report(
    console: Console,
    data: ReportData,
    *,
    plain: bool,
    rules: dict[str, Rule] | None = None,
    lang: str = "en",
    notices: Sequence[str] = (),
    top: int = 20,
) -> None:
    row, t, base = data.scan, data.totals, data.base
    head = Table(show_header=False, box=None, pad_edge=False)
    head.add_column("item", style="" if plain else "bold")
    head.add_column("value")
    head.add_row("Scan root", Text(_clean(row.root)))
    if base.path != row.root:
        head.add_row("Showing", Text(_clean(base.path)))
    head.add_row("Finished", f"{_fmt_time(row.finished_at)} (scan {row.scan_uid[:6]})")
    head.add_row("Entries", f"{row.entries:,} ({t.dirs:,} folders, {t.files:,} files)")
    head.add_row("Allocated", format_size(base.alloc if base.path != row.root else t.alloc))
    head.add_row("Logical size", format_size(base.logical if base.path != row.root else t.logical))
    head.add_row("Cloud-only", f"{format_size(t.cloud_logical)} (local 0)")
    head.add_row(
        "Not scanned",
        f"{row.errors:,} errors, {t.denied_dirs:,} folders denied or partial",
    )
    head.add_row("Skipped", f"{t.reparse_skipped:,} links, {t.excluded_dirs:,} excluded folders")
    if data.footprint is not None:
        head.add_row(
            "whereismygb data",
            f"{format_size(data.footprint.total_bytes)} "
            f"(scan.db {format_size(data.footprint.db_bytes)})",
        )
    console.print(head)

    box_style = None if plain else box.SIMPLE_HEAD
    dirs = Table(
        title=f"Largest folders (up to {MAX_DEPTH} levels down, not overlapping)",
        box=box_style,
        title_justify="left",
    )
    dirs.add_column("Allocated", justify="right")
    dirs.add_column("Logical", justify="right")
    dirs.add_column("Files", justify="right")
    dirs.add_column("Folder", overflow="fold")
    dirs.add_column("Notes")
    for d in data.largest:
        dirs.add_row(
            format_size(d.alloc),
            format_size(d.logical),
            f"{d.files:,}",
            Text(_clean(_relative(d.path, base.path))),
            _labels_text(dir_flag_labels(d.flags)),
        )
    console.print()
    if data.largest:
        console.print(dirs)
    else:
        console.print("Largest folders: (no subfolders)")

    files = Table(title="Largest files", box=box_style, title_justify="left")
    files.add_column("Allocated", justify="right")
    files.add_column("Logical", justify="right")
    files.add_column("File", overflow="fold")
    files.add_column("Notes")
    for f in data.files:
        files.add_row(
            format_size(f.alloc_est),
            format_size(f.size),
            Text(_clean(_relative(f.path, base.path))),
            _labels_text(file_flag_labels(f.flags)),
        )
    console.print()
    if data.files:
        console.print(files)
    else:
        console.print("Largest files: (no files)")

    if data.not_scanned:
        gaps = Table(title="Not scanned", box=box_style, title_justify="left")
        gaps.add_column("Folder", overflow="fold")
        gaps.add_column("Reason")
        for d in data.not_scanned:
            gaps.add_row(
                Text(_clean(d.path)),
                _labels_text([x for x in dir_flag_labels(d.flags) if x in _GAP_LABELS]),
            )
        console.print()
        console.print(gaps)
        more = data.not_scanned_total - len(data.not_scanned)
        if more > 0:
            console.print(f"... and {more:,} more (raise --top to list them)")

    findings_view.print_findings(
        console,
        data.findings,
        all_rows=data.all_findings,
        rules=rules or {},
        scan_uid=row.scan_uid,
        root=base.path,
        lang=lang,
        top=top,
        plain=plain,
        notices=notices,
        risks=data.risks,
    )


def rule_notices(ruleset: RuleSet, dirs: AppDirs) -> list[str]:
    """Why rules cannot be used on this system now (templates, refused user rules)."""
    _compiled, failures = compile_rules(ruleset.enabled, gather_context(dirs=dirs))
    return [n.message for n in ruleset.notices] + [n.message for n in failure_notices(failures)]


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


def _fail(console: Console, exc: WhereIsMyGBError, as_json: bool) -> typer.Exit:
    if as_json:
        typer.echo(
            json.dumps({"error": {"code": exc.code, "message": exc.message}}, ensure_ascii=False)
        )
    else:
        console.print(Text(f"error: {_clean(exc.message)}"))
    return typer.Exit(int(exc.exit_code))


def report(
    path: Annotated[
        # A plain string on purpose: click.Path would os.stat() the value (a UNC path
        # would contact the share).
        str | None,
        typer.Argument(
            help="Folder to report on (default: the most recent scan).",
            show_default=False,
            metavar="PATH",
        ),
    ] = None,
    top: Annotated[int, typer.Option("--top", min=1, max=1000, help="Rows per table.")] = 20,
    risk: Annotated[
        str | None,
        typer.Option(
            "--risk",
            help="Findings to list: comma-separated safe, likely_safe, review, never "
            "(or all). Default: safe,likely_safe,review.",
            show_default=False,
        ),
    ] = None,
    lang: Annotated[
        str | None,
        typer.Option(
            "--lang", help="Language of rule names and notes: en or ko.", show_default=False
        ),
    ] = None,
    scan_uid: Annotated[
        str | None,
        typer.Option("--scan", help="Scan id prefix (at least 6 characters).", show_default=False),
    ] = None,
    plain: Annotated[bool, typer.Option("--plain", help="No table borders or styling.")] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Print the report as JSON.")] = False,
    plan: Annotated[
        bool,
        typer.Option(
            "--plan",
            help="Show the execution plan: Recycle Bin groups and commands to run yourself, "
            "ranked by the space they free.",
        ),
    ] = False,
) -> None:
    """Show what takes space in the last scan and what can be cleaned."""
    _ensure_utf8_stdout()
    try:
        risks = findings_view.parse_risks(risk)
        language = detect_lang(lang)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from None
    # highlight=False: Rich's repr highlighter would colour parts of untrusted names.
    console = Console(no_color=plain, highlight=False)
    err_console = Console(stderr=True, no_color=plain, highlight=False)
    out_err = console if as_json else err_console
    try:
        db_path = resolve_dirs().cache / SCAN_DB_NAME
        conn = open_scan_db(db_path, readonly=True)
    except WhereIsMyGBError as exc:
        raise _fail(out_err, exc, as_json) from None
    xplan: plan_view.ExecutionPlan | None = None
    try:
        dirs = resolve_dirs()
        ruleset = load_rules(dirs.data)
        if plan:
            target = Path(path) if path is not None else None
            key = _path_key(target) if target is not None else None
            row = _select_scan(conn, key, target, scan_uid)
            xplan = plan_view.build_execution_plan(
                conn, scan=row, rules=ruleset.by_id, lang=language
            )
        else:
            data = build_report(
                conn,
                path=Path(path) if path is not None else None,
                scan_uid=scan_uid,
                top=top,
                risks=risks,
            )
            data = dataclasses.replace(data, footprint=tool_footprint(dirs))
            notices = rule_notices(ruleset, dirs)
    except WhereIsMyGBError as exc:
        raise _fail(out_err, exc, as_json) from None
    except sqlite3.Error as exc:
        err = _ReportError(f"cannot read the scan database: {exc}; {_HINT}", code="db_error")
        raise _fail(out_err, err, as_json) from None
    except OSError as exc:
        err = _ReportError(f"the report failed: {exc.strerror or exc}", code="io_error")
        raise _fail(out_err, err, as_json) from None
    finally:
        conn.close()
    if xplan is not None:
        if as_json:
            typer.echo(
                json.dumps(plan_view.plan_json(xplan, lang=language), ensure_ascii=False, indent=2)
            )
        else:
            plan_view.print_plan(console, xplan, lang=language, top=top, plain=plain)
        return
    rules = ruleset.by_id
    if as_json:
        doc = report_json(data, rules=rules, lang=language, notices=notices)
        typer.echo(json.dumps(doc, ensure_ascii=False, indent=2))
    else:
        _print_report(
            console, data, plain=plain, rules=rules, lang=language, notices=notices, top=top
        )


def register(app: typer.Typer) -> None:
    """Attach the ``report`` command to ``app``."""
    app.command("report")(report)
