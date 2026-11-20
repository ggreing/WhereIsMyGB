"""Pure parts of the report view: ``largest_dirs``, ``tool_footprint``, scan exit codes."""

from __future__ import annotations

import dataclasses
import sys
from pathlib import Path

import pytest

from whereismygb.cli import report_cmd, scan_cmd
from whereismygb.core.appdirs import HOME_ENV, ensure_dirs, resolve_dirs
from whereismygb.core.errors import ExitCode
from whereismygb.scan.service import run_scan
from whereismygb.store.queries import DirSummary
from whereismygb.store.schema import SCAN_DB_NAME


def _d(did: int, parent: int | None, path: str, alloc: int) -> DirSummary:
    return DirSummary(did, parent, path, 0, 1, alloc, alloc, 0, None)


def _ordered(ds: list[DirSummary]) -> list[DirSummary]:
    return sorted(ds, key=lambda d: (-d.alloc, d.path))


def test_largest_dirs_drills_into_dominant_child() -> None:
    # appdata (100) -> local (90) -> cache (85); docs (40) -> a (10)
    cands = _ordered(
        [
            _d(2, 1, "r/appdata", 100),
            _d(3, 2, "r/appdata/local", 90),
            _d(4, 3, "r/appdata/local/cache", 85),
            _d(5, 2, "r/appdata/roaming", 10),
            _d(6, 1, "r/docs", 40),
            _d(7, 6, "r/docs/a", 10),
        ]
    )
    got = [d.path for d in report_cmd.largest_dirs(cands, limit=10)]
    # cache replaces local which replaced appdata; roaming is then a separate entry;
    # docs/a is below docs (25%) and is skipped.
    assert got == ["r/appdata/local/cache", "r/docs", "r/appdata/roaming"]


def test_largest_dirs_limit_and_no_overlap() -> None:
    cands = _ordered([_d(10 + i, 1, f"r/d{i}", 100 - i) for i in range(30)])
    got = report_cmd.largest_dirs(cands, limit=5)
    assert [d.path for d in got] == [f"r/d{i}" for i in range(5)]


def test_largest_dirs_zero_sizes_do_not_drill() -> None:
    cands = [_d(2, 1, "r/a", 0), _d(3, 2, "r/a/b", 0)]
    assert [d.path for d in report_cmd.largest_dirs(cands, limit=5)] == ["r/a"]


def test_tool_footprint_counts_own_folders(tmp_path: Path) -> None:
    dirs = ensure_dirs(resolve_dirs({HOME_ENV: str(tmp_path)}))
    (dirs.cache / SCAN_DB_NAME).write_bytes(b"d" * 5000)
    (dirs.cache / "scan.db-wal").write_bytes(b"w" * 100)
    (dirs.log / "whereismygb.log").write_bytes(b"l" * 300)
    fp = report_cmd.tool_footprint(dirs)
    assert fp.db_bytes == 5100
    assert fp.total_bytes >= 5400  # markers add a few bytes
    assert len(fp.roots) == 1  # cache and logs live inside the data root here


def test_tool_footprint_missing_dirs(tmp_path: Path) -> None:
    dirs = resolve_dirs({HOME_ENV: str(tmp_path / "nothing")})
    fp = report_cmd.tool_footprint(dirs)
    assert fp == report_cmd.Footprint(total_bytes=0, db_bytes=0, roots=())


def test_scan_exit_code_partial(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "f.txt").write_bytes(b"x" * 10)
    dirs = ensure_dirs(resolve_dirs({HOME_ENV: str(home)}))
    outcome = run_scan(tree, dirs=dirs, workers=1)
    assert scan_cmd.exit_code_for(outcome) is ExitCode.OK
    assert scan_cmd.db_size(outcome) is not None
    denied = dataclasses.replace(outcome.stats, denied_dirs=1)
    assert scan_cmd.exit_code_for(dataclasses.replace(outcome, stats=denied)) is ExitCode.PARTIAL
    partial = dataclasses.replace(outcome.stats, partial_dirs=1)
    assert scan_cmd.exit_code_for(dataclasses.replace(outcome, stats=partial)) is ExitCode.PARTIAL
    # Errors on single entries (e.g. a file deleted mid-scan) do not make the scan partial.
    errors = dataclasses.replace(outcome.stats, errors=2)
    assert scan_cmd.exit_code_for(dataclasses.replace(outcome, stats=errors)) is ExitCode.OK
    assert scan_cmd.db_size(dataclasses.replace(outcome, db_path=None)) is None


def test_tool_footprint_skips_unmarked_roots(tmp_path: Path) -> None:
    dirs = resolve_dirs({HOME_ENV: str(tmp_path)})
    dirs.data.mkdir(parents=True)
    (dirs.data / "foreign.bin").write_bytes(b"f" * 1000)  # exists, but no .whereismygb-owned
    fp = report_cmd.tool_footprint(dirs)
    assert fp.roots == ()
    assert fp.total_bytes == 0


@pytest.mark.skipif(sys.platform != "win32", reason="junctions are a Windows feature")
def test_tool_footprint_never_follows_a_junction_root(tmp_path: Path) -> None:
    import _winapi

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "big.bin").write_bytes(b"e" * 50_000)
    owned = ensure_dirs(resolve_dirs({HOME_ENV: str(tmp_path / "real")}))
    # Copy the marker so the target would look owned through the junction.
    (elsewhere / ".whereismygb-owned").write_bytes((owned.data / ".whereismygb-owned").read_bytes())
    home = tmp_path / "home"
    home.mkdir()
    data = home / "whereismygb-data"
    _winapi.CreateJunction(str(elsewhere), str(data))
    try:
        dirs = resolve_dirs({HOME_ENV: str(home)})
        assert report_cmd.tool_footprint(dirs).roots == ()
    finally:
        data.rmdir()  # removes the junction itself, never the target
