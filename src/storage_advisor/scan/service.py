"""Scan orchestration used by ``stadv scan`` (no Typer imports). Owner: scanner agent.

A scan is: preflight -> plan -> walk -> aggregate -> judge (rules, DESIGN §6) -> complete.
Judging runs before the scan is marked completed, so a completed scan always has its
findings (and a judging failure aborts the scan instead of leaving it half done).
"""

from __future__ import annotations

import dataclasses
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from storage_advisor.core import appdirs
from storage_advisor.core.appdirs import AppDirs
from storage_advisor.core.lock import DataDirLock
from storage_advisor.core.models import (
    FindingAction,
    Preflight,
    ProgressCallback,
    ScanPlan,
    ScanRow,
    ScanStats,
)
from storage_advisor.core.paths import StrPath
from storage_advisor.platform import fileid
from storage_advisor.rules.context import JudgeContext, gather_context
from storage_advisor.rules.engine import Judgement, run_judgement
from storage_advisor.rules.loader import RuleSet, load_rules
from storage_advisor.scan import router
from storage_advisor.scan.preflight import run_preflight
from storage_advisor.scan.scanner import ScandirScanner
from storage_advisor.store import queries
from storage_advisor.store.queries import purge_stale
from storage_advisor.store.schema import SCAN_DB_NAME, open_scan_db
from storage_advisor.store.writer import Writer, sqlite_writer_error

__all__ = ["PhaseCallback", "PlanCallback", "ScanOutcome", "run_scan"]

PlanCallback = Callable[[Preflight, ScanPlan], None]
"""Called once after preflight and routing, before any directory is listed."""
PhaseCallback = Callable[[str], None]
"""Called with ``"judging"`` when the walk is done and the rules are applied."""


@dataclass(frozen=True, slots=True)
class ScanOutcome:
    """Everything the CLI needs to print after a completed scan."""

    scan: ScanRow
    stats: ScanStats
    preflight: Preflight
    plan: ScanPlan
    db_path: Path | None = None
    """The scan.db the result was written to."""
    judgement: Judgement | None = None
    """Findings summary and rule notices (None only for outcomes built by tests)."""


def run_scan(
    root: StrPath,
    *,
    dirs: AppDirs | None = None,
    workers: int | None = None,
    progress_cb: ProgressCallback | None = None,
    cancel: threading.Event | None = None,
    on_plan: PlanCallback | None = None,
    include_sync_roots: bool = False,
    rules: RuleSet | None = None,
    judge_context: JudgeContext | None = None,
    on_phase: PhaseCallback | None = None,
) -> ScanOutcome:
    """Run a full scan of ``root``.

    Order: ``dirs = appdirs.ensure_dirs(dirs)`` if given, else ``appdirs.app_dirs()`` (both
    create the owned dirs with their markers) -> ``with DataDirLock(dirs.data)`` ->
    ``purge_stale`` on a short-lived write connection (closed before the Writer starts) ->
    ``run_preflight`` -> ``router.plan`` (with ``dirs``, so exactly the directories written
    here are excluded from the walk) -> ``on_plan(preflight, plan)`` (if given) ->
    ``Writer(dirs.cache / SCAN_DB_NAME)`` -> ``start`` -> ``ScandirScanner.scan`` with
    ``writer.cancel_event`` as the cancel token (``cancel``, if given, is passed instead;
    the scanner checks ``sink.cancel_event`` as well, so both stop it) -> ``finish_scan``
    -> ``close``.
    On any exception or KeyboardInterrupt: ``writer.abort(...)``, ``close()``, re-raise.

    ``include_sync_roots`` opts in to scanning cloud sync folders (ADR-0009).

    After the walk: ``writer.aggregate()`` -> ``on_phase("judging")`` ->
    ``rules.engine.run_judgement`` on a read-only connection (``rules`` default:
    ``load_rules(dirs.data)``; ``judge_context`` default: ``gather_context``) ->
    ``writer.put_findings`` -> ``writer.put_file_ids`` (identity of every selectable
    ``trash`` finding, DESIGN §7.1 step 2) -> ``finish_scan``. A cancelled walk skips
    judging; a cancel during judging skips the remaining stages and aborts the scan.

    Raises:
        PreflightError, ScanRefusedError, LockBusyError, UnsafeLocationError, WriterError
        (``code="cancelled"`` when cancelled; ``"disk_full"`` / ``"writer_failed"`` when
        the database cannot be opened or cleaned up).
    """
    dirs = appdirs.ensure_dirs(dirs) if dirs is not None else appdirs.app_dirs()
    db_path = dirs.cache / SCAN_DB_NAME
    with DataDirLock(dirs.data):
        try:
            conn = open_scan_db(db_path)
            try:
                purge_stale(conn)
            finally:
                conn.close()
        except sqlite3.Error as exc:
            raise sqlite_writer_error(exc, "preparing the scan database failed") from exc

        preflight = run_preflight(root)
        scan_plan = router.plan(
            preflight, workers=workers, include_sync_roots=include_sync_roots, dirs=dirs
        )
        ruleset = rules if rules is not None else load_rules(dirs.data)
        jctx = (
            judge_context
            if judge_context is not None
            else gather_context(dirs=dirs, preflight=preflight)
        )
        if on_plan is not None:
            on_plan(preflight, scan_plan)

        writer = Writer(db_path)
        try:
            ctx = writer.start(preflight, scan_plan)
            scanner = ScandirScanner(cluster_size=preflight.cluster_size, fs_type=preflight.fs_type)
            # The scanner also honours ``sink.cancel_event`` (the writer's), so passing the
            # caller's token covers both without a watcher thread.
            token = writer.cancel_event if cancel is None else cancel
            stats = scanner.scan(ctx, scan_plan, writer, token, progress_cb)
            judgement: Judgement | None = None
            stopped = (cancel is not None and cancel.is_set()) or writer.cancel_event.is_set()
            if not stats.cancelled and not stopped:
                writer.aggregate()
                if on_phase is not None:
                    on_phase("judging")
                judgement = _judge(db_path, ctx.scan_id, ruleset, jctx)
                # Judging and the identity probes can take a while on a large tree: honour
                # a cancel between the stages through the ordinary cancelled path
                # (``finish_scan`` aborts the scan and raises ``code="cancelled"``).
                if not _stopped(cancel):
                    writer.put_findings(judgement.records)
                if not _stopped(cancel):
                    writer.put_file_ids(_candidate_identities(db_path, ctx.scan_id))
                if _stopped(cancel):
                    stats = dataclasses.replace(stats, cancelled=True)
            row = writer.finish_scan(stats)
        except KeyboardInterrupt:
            writer.abort("interrupted")
            raise
        except BaseException as exc:
            writer.abort(f"error: {type(exc).__name__}")
            raise
        finally:
            writer.close()
    return ScanOutcome(
        scan=row,
        stats=stats,
        preflight=preflight,
        plan=scan_plan,
        db_path=db_path,
        judgement=judgement,
    )


def _stopped(cancel: threading.Event | None) -> bool:
    return cancel is not None and cancel.is_set()


def _candidate_identities(db_path: Path, scan_id: int) -> list[tuple[str, int, str]]:
    """``(target_kind, target_id, file_id)`` of every selectable ``trash`` finding.

    DESIGN §7.1 step 2: the clean executor refuses a target whose (volume serial, file
    ID) differs from the scan's. The identity is read right after judging with one
    attribute-only open per candidate (``platform.fileid.file_identity``: never a cloud
    placeholder, never following a reparse point); candidates that cannot be probed keep
    ``file_id = NULL`` and are refused by ``clean``.
    """
    conn = open_scan_db(db_path, readonly=True)
    try:
        rows = [
            f
            for f in queries.findings(conn, scan_id)
            if f.selectable and f.action == FindingAction.TRASH
        ]
    except sqlite3.Error as exc:
        raise sqlite_writer_error(exc, "reading findings failed") from exc
    finally:
        conn.close()
    out: list[tuple[str, int, str]] = []
    for f in rows:
        fid = fileid.file_id(f.path)
        if fid is not None:
            out.append((f.target_kind, f.target_id, fid))
    return out


def _judge(db_path: Path, scan_id: int, ruleset: RuleSet, jctx: JudgeContext) -> Judgement:
    """Judge the aggregated (still running) scan through a read-only connection."""
    conn = open_scan_db(db_path, readonly=True)
    try:
        return run_judgement(conn, scan_id, ruleset.enabled, jctx, extra_notices=ruleset.notices)
    except sqlite3.Error as exc:
        raise sqlite_writer_error(exc, "judging the scan failed") from exc
    finally:
        conn.close()
