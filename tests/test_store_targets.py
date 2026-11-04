"""``Writer.put_file_ids``, ``queries.finding_targets`` and the identity the scan records for
cleanup candidates (DESIGN §5.3 ``file_id``, §7.1 step 2)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from fixtures.scandb import Spec, write_scan
from storage_advisor.core import paths
from storage_advisor.core.appdirs import HOME_ENV, resolve_dirs
from storage_advisor.platform import fileid
from storage_advisor.scan.service import run_scan
from storage_advisor.store import queries
from storage_advisor.store.schema import SCAN_DB_NAME, open_scan_db
from storage_advisor.store.writer import Writer

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows paths")

ROOT = r"C:\Users\alice\proj"


def test_finding_targets(tmp_path: Path) -> None:
    db = tmp_path / "scan.db"
    row = write_scan(
        db,
        ROOT,
        [
            Spec(r"a\__pycache__", reclaim=8192),
            Spec(
                r"logs\x.log",
                rule=None,
                source="unmatched",
                risk="review",
                default_selected=False,
                bulk_ok=False,
                file=True,
                file_id=None,
            ),
        ],
    )
    conn = open_scan_db(db, readonly=True)
    try:
        targets = queries.finding_targets(conn, row.id)
        assert [t.finding.target_kind for t in targets] == ["dir", "file"]
        d, f = targets
        assert d.path_key == paths.key_from_canonical(ROOT + r"\a\__pycache__")
        assert d.file_id == "fid-0" and d.agg_files == 1 and d.agg_logical == 10
        assert d.agg_alloc == 8192 and d.newest_mtime_ns == 1 and d.mtime_ns == 1
        assert f.finding.path == ROOT + r"\logs\x.log" and f.file_id is None
        assert (f.agg_files, f.agg_logical, f.agg_alloc) == (1, 10, 4096)
        only = queries.finding_targets(conn, row.id, [f.finding.id])
        assert [t.finding.id for t in only] == [f.finding.id]
        conn2 = open_scan_db(db)
        try:
            conn2.execute("PRAGMA foreign_keys = OFF")
            conn2.execute("DELETE FROM file WHERE id = ?", (f.finding.target_id,))
            conn2.execute("DELETE FROM file WHERE dir_id = ?", (d.finding.target_id,))
            conn2.execute("DELETE FROM dir WHERE id = ?", (d.finding.target_id,))
        finally:
            conn2.close()
        assert queries.finding_targets(conn, row.id) == []  # dangling targets are skipped
    finally:
        conn.close()


def test_put_file_ids_validation(tmp_path: Path) -> None:
    from fixtures.scandb import _preflight
    from storage_advisor.core.models import ScanPlan, ScanStrategy

    with Writer(tmp_path / "scan.db") as w:
        w.start(_preflight(ROOT), ScanPlan(strategy=ScanStrategy.SCANDIR_SEQUENTIAL, workers=1))
        assert w.put_file_ids([]) == 0
        with pytest.raises(ValueError, match="target_kind"):
            w.put_file_ids([("link", 1, "x")])


def test_scan_records_candidate_identities(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if not str(tmp_path).upper().startswith("C:"):
        pytest.skip("tmp_path is not on the C: volume")
    monkeypatch.setenv(HOME_ENV, str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    root = tmp_path / "proj"
    pyc = root / "pkg" / "__pycache__"
    pyc.mkdir(parents=True)
    (pyc / "m.pyc").write_bytes(b"x")
    outcome = run_scan(root)
    conn = open_scan_db(resolve_dirs().cache / SCAN_DB_NAME, readonly=True)
    try:
        targets = queries.finding_targets(conn, outcome.scan.id)
    finally:
        conn.close()
    (t,) = [t for t in targets if t.finding.selectable]
    assert t.file_id is not None and t.file_id == fileid.file_id(str(pyc))
    others = [t for t in targets if not t.finding.selectable]
    assert all(t.file_id is None for t in others)
