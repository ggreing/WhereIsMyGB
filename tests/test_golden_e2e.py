"""End to end on the golden tree: ``stadv scan`` -> ``stadv report --json`` via CliRunner.

``STADV_HOME`` points at ``tmp_path``; the scanned tree is built under ``tmp_path`` by
``fixtures.golden``. Windows only, and only when ``tmp_path`` is on the C: volume.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from fixtures.golden import (
    BIG_SIZE,
    HARDLINK_SIZE,
    KOREAN_DIR,
    KOREAN_FILE,
    KOREAN_PHOTO,
    KOREAN_SUBDIR,
    GoldenTree,
    build_golden,
    remove_golden,
)
from storage_advisor.cli.app import app
from storage_advisor.core import paths
from storage_advisor.core.appdirs import HOME_ENV, resolve_dirs
from storage_advisor.core.models import DirFlags
from storage_advisor.store import queries
from storage_advisor.store.schema import SCAN_DB_NAME, open_scan_db

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows golden tree")

runner = CliRunner()


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    if not str(tmp_path).upper().startswith("C:"):
        pytest.skip("tmp_path is not on the C: volume")
    root = tmp_path / "home"
    root.mkdir()
    monkeypatch.setenv(HOME_ENV, str(root))
    return root


@pytest.fixture
def golden(tmp_path: Path, home: Path) -> Iterator[GoldenTree]:
    g = build_golden(tmp_path)
    try:
        yield g
    finally:
        remove_golden(g)


def _scan(g: GoldenTree, *extra: str) -> dict[str, Any]:
    result = runner.invoke(app, ["scan", str(g.root), "--json", *extra])
    assert result.exit_code == 0, result.output
    data: dict[str, Any] = json.loads(result.output)
    return data


def _report(*extra: str) -> dict[str, Any]:
    result = runner.invoke(app, ["report", "--json", "--top", "1000", *extra])
    assert result.exit_code == 0, result.output
    data: dict[str, Any] = json.loads(result.output)
    return data


@pytest.mark.parametrize("workers", ["1", "4"])
def test_golden_scan_then_report(golden: GoldenTree, workers: str) -> None:
    g = golden
    scan = _scan(g, "--workers", workers)
    assert scan["scan"]["status"] == "completed"
    assert scan["exit_code"] == 0
    assert scan["stats"]["files"] == g.files
    assert scan["stats"]["dirs"] == g.dirs
    assert scan["stats"]["entries"] == g.files + g.dirs
    assert scan["stats"]["logical_bytes"] == g.logical
    assert scan["stats"]["errors"] == 0
    assert scan["stats"]["db_bytes"] > 0

    report = _report()
    totals = report["totals"]
    assert totals["files"] == g.files
    assert totals["dirs"] == g.dirs
    assert totals["logical_bytes"] == g.logical
    assert totals["alloc_bytes"] >= BIG_SIZE
    assert totals["denied_or_partial_dirs"] == 0
    assert report["scan"]["uid"] == scan["scan"]["uid"]
    assert report["footprint"]["scan_db_bytes"] > 0
    assert report["footprint"]["total_bytes"] >= report["footprint"]["scan_db_bytes"]

    root = paths.canonical(g.root)
    files = {f["path"]: f for f in report["files"]}
    assert len(files) == g.files  # --top 1000 lists every file of the golden tree

    # The largest file comes first.
    assert report["files"][0]["path"] == paths.join(paths.join(root, "media"), "big.bin")

    # Korean names survive scandir -> SQLite -> JSON unchanged.
    docs = paths.join(root, KOREAN_DIR)
    assert paths.join(docs, KOREAN_FILE) in files
    assert paths.join(paths.join(docs, KOREAN_SUBDIR), KOREAN_PHOTO) in files

    # Both names of the hard-link pair are recorded with their full size.
    assert g.hardlinks is not None
    hard = paths.join(root, "hard")
    for name in ("original.bin", "twin.bin"):
        assert files[paths.join(hard, name)]["size_bytes"] == HARDLINK_SIZE

    # The long path (> MAX_PATH) is scanned.
    assert g.long_file is not None
    long_paths = [p for p in files if p.endswith("deep.txt")]
    assert len(long_paths) == 1 and len(long_paths[0]) > 260

    # Hidden and system files carry text labels.
    assert g.hidden_file is not None and g.system_file is not None
    attrs = paths.join(root, "attrs")
    assert "hidden" in files[paths.join(attrs, "hidden.txt")]["flags"]
    assert "system" in files[paths.join(attrs, "system.dat")]["flags"]

    # The largest-folders view never lists a folder inside another listed folder.
    largest = [d["path"] for d in report["largest_dirs"]]
    keys = [paths.key_from_canonical(p) for p in largest]
    for i, a in enumerate(keys):
        assert not any(i != j and paths.is_same_or_ancestor(a, b) for j, b in enumerate(keys))
    # node_modules holds almost all of proj, so the view drills down to it.
    assert paths.join(paths.join(root, "proj"), "node_modules") in largest


def test_golden_junction_is_a_leaf(golden: GoldenTree) -> None:
    g = golden
    assert g.junction is not None
    _scan(g)
    conn = open_scan_db(resolve_dirs().cache / SCAN_DB_NAME, readonly=True)
    try:
        row = queries.latest_scan(conn)
        assert row is not None
        loop = queries.find_dir(conn, row.id, paths.path_key(g.junction))
        assert loop is not None
        assert loop.flags & DirFlags.REPARSE
        assert loop.files == 0 and loop.alloc == 0
        assert queries.child_dirs(conn, loop.id) == []
        assert queries.top_files(conn, loop.id) == []
        prefix = paths.key_from_canonical(loop.path) + "\\"
        n_below = conn.execute(
            "SELECT COUNT(*) FROM dir WHERE scan_id = ? AND substr(path_key, 1, ?) = ?",
            (row.id, len(prefix), prefix),
        ).fetchone()[0]
        assert n_below == 0
    finally:
        conn.close()
    report = _report()
    assert report["totals"]["links_skipped"] >= 1


def test_golden_rescan_replaces_previous(golden: GoldenTree) -> None:
    first = _scan(golden)
    second = _scan(golden)
    assert first["scan"]["uid"] != second["scan"]["uid"]

    conn = open_scan_db(resolve_dirs().cache / SCAN_DB_NAME, readonly=True)
    try:
        scans = conn.execute("SELECT scan_uid, status FROM scan").fetchall()
        assert [tuple(s) for s in scans] == [(second["scan"]["uid"], "completed")]
        (orphans,) = conn.execute(
            "SELECT COUNT(*) FROM dir WHERE scan_id NOT IN (SELECT id FROM scan)"
        ).fetchone()
        assert orphans == 0
    finally:
        conn.close()

    report = _report()
    assert report["scan"]["uid"] == second["scan"]["uid"]
    assert report["totals"]["files"] == golden.files


def test_golden_report_on_subfolder(golden: GoldenTree) -> None:
    _scan(golden)
    docs = golden.root / KOREAN_DIR
    report = _report(str(docs))
    assert report["base"]["path"] == paths.canonical(docs)
    assert report["base"]["files"] == 2
    assert {Path(f["path"]).name for f in report["files"]} == {KOREAN_FILE, KOREAN_PHOTO}


def test_golden_plain_output(golden: GoldenTree) -> None:
    scan = runner.invoke(app, ["scan", str(golden.root), "--plain", "--gentle"])
    assert scan.exit_code == 0, scan.output
    out = scan.output
    assert "Scanning" in out and "Plan:" in out
    assert "--gentle has no effect yet" in out
    assert "Entries" in out and "entries/s" in out and "scan.db" in out

    report = runner.invoke(app, ["report", "--plain", "--top", "15"])
    assert report.exit_code == 0, report.output
    assert "Largest folders" in report.output
    assert "stadv data" in report.output
    assert KOREAN_PHOTO in report.output
