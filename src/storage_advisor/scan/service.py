"""Scan orchestration used by ``stadv scan`` (no Typer imports). Owner: scanner agent."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from storage_advisor.core import appdirs
from storage_advisor.core.appdirs import AppDirs
from storage_advisor.core.lock import DataDirLock
from storage_advisor.core.models import Preflight, ProgressCallback, ScanPlan, ScanRow, ScanStats
from storage_advisor.core.paths import StrPath
from storage_advisor.scan import router
from storage_advisor.scan.preflight import run_preflight
from storage_advisor.scan.scanner import ScandirScanner
from storage_advisor.store.queries import purge_stale
from storage_advisor.store.schema import SCAN_DB_NAME, open_scan_db
from storage_advisor.store.writer import Writer, sqlite_writer_error

__all__ = ["PlanCallback", "ScanOutcome", "run_scan"]

PlanCallback = Callable[[Preflight, ScanPlan], None]
"""Called once after preflight and routing, before any directory is listed."""


@dataclass(frozen=True, slots=True)
class ScanOutcome:
    """Everything the CLI needs to print after a completed scan."""

    scan: ScanRow
    stats: ScanStats
    preflight: Preflight
    plan: ScanPlan
    db_path: Path | None = None
    """The scan.db the result was written to."""


def run_scan(
    root: StrPath,
    *,
    dirs: AppDirs | None = None,
    workers: int | None = None,
    progress_cb: ProgressCallback | None = None,
    cancel: threading.Event | None = None,
    on_plan: PlanCallback | None = None,
    include_sync_roots: bool = False,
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
            row = writer.finish_scan(stats)
        except KeyboardInterrupt:
            writer.abort("interrupted")
            raise
        except BaseException as exc:
            writer.abort(f"error: {type(exc).__name__}")
            raise
        finally:
            writer.close()
    return ScanOutcome(scan=row, stats=stats, preflight=preflight, plan=scan_plan, db_path=db_path)
