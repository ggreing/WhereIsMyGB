"""``scan.service.run_scan`` and ``whereismygb scan`` end to end. Roots, data and DB live in
tmp_path."""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest
from typer.testing import CliRunner

from whereismygb.cli import scan_cmd
from whereismygb.cli.app import app
from whereismygb.core import paths
from whereismygb.core.appdirs import HOME_ENV, AppDirs, ensure_dirs, resolve_dirs
from whereismygb.core.errors import LockBusyError, PreflightError, WriterError
from whereismygb.core.lock import DataDirLock
from whereismygb.core.models import DirFlags, Media, ScanProgress, ScanStatus
from whereismygb.scan import router
from whereismygb.scan.service import run_scan
from whereismygb.store import queries
from whereismygb.store.schema import SCAN_DB_NAME, open_scan_db

runner = CliRunner()


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "home"
    root.mkdir()
    monkeypatch.setenv(HOME_ENV, str(root))
    return root


@pytest.fixture
def dirs(home: Path) -> AppDirs:
    return ensure_dirs(resolve_dirs({HOME_ENV: str(home)}))


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    root = tmp_path / "data"
    (root / "a" / "b").mkdir(parents=True)
    (root / "a" / "b" / "big.bin").write_bytes(b"x" * 20_000)
    (root / "a" / "small.txt").write_bytes(b"x" * 10)
    (root / "c.dat").write_bytes(b"x" * 5000)
    return root


@pytest.mark.parametrize("workers", [1, 4])
def test_run_scan_stores_aggregates(tree: Path, dirs: AppDirs, workers: int) -> None:
    progress: list[ScanProgress] = []
    outcome = run_scan(tree, dirs=dirs, workers=workers, progress_cb=progress.append)
    assert outcome.scan.status is ScanStatus.COMPLETED
    assert outcome.stats.dirs == 3 and outcome.stats.files == 3
    assert outcome.scan.entries == outcome.stats.entries
    # The temp dir's medium decides the cap: CI VM disks report UNKNOWN media (max 2).
    ceiling = (
        router.MAX_WORKERS
        if outcome.preflight.media is Media.SSD
        else router.SEQUENTIAL_MEDIA_MAX_WORKERS
    )
    assert outcome.plan.workers == min(workers, ceiling)
    assert progress

    conn = open_scan_db(dirs.cache / SCAN_DB_NAME, readonly=True)
    try:
        current = queries.current_scan(conn, outcome.preflight.root_key)
        assert current is not None and current.scan_uid == outcome.scan.scan_uid
        root = queries.root_dir(conn, current.id)
        assert root.path == paths.canonical(tree)
        assert root.files == 3
        assert root.logical == 25_010
        assert root.alloc == outcome.stats.alloc_bytes
        a = queries.find_dir(conn, current.id, paths.path_key(tree / "a"))
        assert a is not None and a.files == 2 and a.logical == 20_010
    finally:
        conn.close()


def test_rescan_replaces_previous_scan(tree: Path, dirs: AppDirs) -> None:
    first = run_scan(tree, dirs=dirs, workers=1)
    (tree / "new.bin").write_bytes(b"y" * 100)
    second = run_scan(tree, dirs=dirs, workers=1)
    assert second.scan.scan_uid != first.scan.scan_uid
    assert second.stats.files == 4
    conn = open_scan_db(dirs.cache / SCAN_DB_NAME, readonly=True)
    try:
        assert queries.scan_by_uid_prefix(conn, first.scan.scan_uid) is None
        assert queries.latest_scan(conn) == second.scan
    finally:
        conn.close()


def test_cancelled_scan_raises_and_keeps_nothing(tree: Path, dirs: AppDirs) -> None:
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(WriterError) as ei:
        run_scan(tree, dirs=dirs, cancel=cancel)
    assert ei.value.code == "cancelled"
    conn = open_scan_db(dirs.cache / SCAN_DB_NAME, readonly=True)
    try:
        latest = queries.latest_scan(conn)
        assert latest is None or latest.status is not ScanStatus.COMPLETED
    finally:
        conn.close()


def test_lock_busy(tree: Path, dirs: AppDirs) -> None:
    with DataDirLock(dirs.data), pytest.raises(LockBusyError):
        run_scan(tree, dirs=dirs)


def test_preflight_error_releases_lock(tmp_path: Path, dirs: AppDirs) -> None:
    with pytest.raises(PreflightError):
        run_scan(tmp_path / "missing", dirs=dirs)
    with DataDirLock(dirs.data):
        pass


# --- CLI ------------------------------------------------------------------------------------------


def test_cli_scan_json_then_report(tree: Path, home: Path) -> None:
    result = runner.invoke(app, ["scan", str(tree), "--json", "--workers", "2"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["scan"]["status"] == "completed"
    assert data["stats"]["files"] == 3
    assert data["plan"]["workers"] == 2

    report = runner.invoke(app, ["report", str(tree), "--json"])
    assert report.exit_code == 0, report.output


def test_cli_scan_plain_summary(tree: Path, home: Path) -> None:
    result = runner.invoke(app, ["scan", str(tree), "--plain", "--workers", "1"])
    assert result.exit_code == 0, result.output
    assert "Files" in result.output
    assert "whereismygb report" in result.output


def test_cli_scan_missing_path(tmp_path: Path, home: Path) -> None:
    result = runner.invoke(app, ["scan", str(tmp_path / "missing"), "--json"])
    assert result.exit_code == 1
    assert json.loads(result.output)["error"]["code"] == "not_found"


def test_default_scan_root_uses_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    assert scan_cmd.default_scan_root() == tmp_path


def test_supplied_dirs_are_created_and_excluded(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    (tree / "docs").mkdir(parents=True)
    (tree / "docs" / "a.txt").write_bytes(b"x" * 10)
    # Not created yet, and not the WHEREISMYGB_HOME of the environment: run_scan must claim them
    # (markers) and exclude exactly these folders from the walk.
    dirs = resolve_dirs({HOME_ENV: str(tree / "home")})
    outcome = run_scan(tree, dirs=dirs, workers=1)
    assert (dirs.data / ".whereismygb-owned").is_file()
    assert (dirs.cache / ".whereismygb-owned").is_file()
    own_key = paths.path_key(dirs.data)
    assert own_key in outcome.plan.exclude_keys
    conn = open_scan_db(dirs.cache / SCAN_DB_NAME, readonly=True)
    try:
        row = conn.execute(
            "SELECT flags FROM dir WHERE scan_id = ? AND path_key = ?",
            (outcome.scan.id, own_key),
        ).fetchone()
    finally:
        conn.close()
    assert row is not None and row[0] & DirFlags.EXCLUDED
