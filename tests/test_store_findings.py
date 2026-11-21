"""Writer.aggregate / Writer.put_findings and the findings query (single-writer path)."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import pytest

from test_store_writer import PLAN, ROOT, dir_rec, file_rec, preflight, read, scan_status, stats
from whereismygb.core.errors import WriterError
from whereismygb.core.models import FindingRecord, ScanStatus
from whereismygb.store import queries
from whereismygb.store.schema import SCAN_DB_NAME, open_scan_db
from whereismygb.store.writer import Writer


def _finding(scan_id: int, target_id: int, **kw: object) -> FindingRecord:
    base = FindingRecord(
        scan_id, "dir", target_id, "rule", '["dev.pycache"]', "safe", "trash", 1, 1, 0, 1, 4096, 0
    )
    return base._replace(**kw)  # type: ignore[arg-type]


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "cache" / SCAN_DB_NAME


def _start(db_path: Path) -> tuple[Writer, int, int]:
    w = Writer(db_path, flush_interval_s=0.01)
    ctx = w.start(preflight(), PLAN)
    base = ctx.dir_id_base
    w.put_dirs([dir_rec(ctx, base, None, ROOT), dir_rec(ctx, base + 1, base, ROOT + os.sep + "a")])
    w.put_files([file_rec(base + 1, "x.pyc"), file_rec(base, "readme.txt", alloc=8192)])
    return w, ctx.scan_id, base


def test_aggregate_then_findings_then_finish(db_path: Path) -> None:
    w, scan_id, base = _start(db_path)
    try:
        w.aggregate()
        assert scan_status(db_path, scan_id) == ScanStatus.RUNNING
        # the aggregates are committed: a read-only connection sees them while running
        ro = open_scan_db(db_path, readonly=True)
        try:
            assert (
                ro.execute("SELECT agg_alloc FROM dir WHERE id = ?", (base,)).fetchone()[0] == 12288
            )
        finally:
            ro.close()
        assert w.put_findings([_finding(scan_id, base + 1)]) == 1
        row = w.finish_scan(stats(2, 2))
    finally:
        w.close()
    assert row.status is ScanStatus.COMPLETED
    conn = open_scan_db(db_path, readonly=True)
    try:
        found = queries.findings(conn, scan_id)
        assert [(f.path, f.rule_ids, f.default_selected) for f in found] == [
            (ROOT + os.sep + "a", ("dev.pycache",), True)
        ]
        assert queries.findings(conn, scan_id, risks=["review"]) == []
        assert queries.finding_count(conn, scan_id) == 1
    finally:
        conn.close()
    # aggregate() ran once; finish_scan did not double the sums
    assert read(db_path, "SELECT agg_alloc FROM dir WHERE id = ?", base) == [(12288,)]


def test_file_findings_carry_the_file_path(db_path: Path) -> None:
    w, scan_id, base = _start(db_path)
    try:
        w.aggregate()
        fid = int(read(db_path, "SELECT id FROM file WHERE name = 'readme.txt'")[0][0])  # type: ignore[call-overload]
        w.put_findings([_finding(scan_id, fid, target_kind="file", default_selected=0)])
        w.finish_scan(stats(2, 2))
    finally:
        w.close()
    conn = open_scan_db(db_path, readonly=True)
    try:
        (f,) = queries.findings(conn, scan_id)
        assert f.path == ROOT + os.sep + "readme.txt" and f.target_kind == "file"
    finally:
        conn.close()


def test_rejected_finding_fails_and_aborts_the_scan(db_path: Path) -> None:
    w, scan_id, base = _start(db_path)
    try:
        w.aggregate()
        bad = _finding(scan_id, base, risk="likely_safe")  # default-selected but not safe
        with pytest.raises(WriterError, match="CHECK"):
            w.put_findings([bad])
        with pytest.raises(WriterError):
            w.finish_scan(stats(2, 2))
    finally:
        w.close()
    assert scan_status(db_path, scan_id) == ScanStatus.ABORTED
    assert read(db_path, "SELECT COUNT(*) FROM finding") == [(0,)]


def test_findings_must_belong_to_the_running_scan(db_path: Path) -> None:
    w, scan_id, base = _start(db_path)
    try:
        with pytest.raises(ValueError, match="running scan"):
            w.put_findings([_finding(scan_id + 1, base)])
        assert w.put_findings([]) == 0
    finally:
        w.close()


def test_put_findings_after_cancel_is_refused(db_path: Path) -> None:
    w, scan_id, base = _start(db_path)
    try:
        w.cancel_event.set()
        with pytest.raises(WriterError, match="cancelled"):
            w.put_findings([_finding(scan_id, base)])
        with pytest.raises(WriterError, match="cancelled"):
            w.aggregate()
    finally:
        w.close()


def test_put_findings_before_start_is_a_bug(db_path: Path) -> None:
    w = Writer(db_path)
    with pytest.raises(RuntimeError):
        w.put_findings([])
    w.close()


def test_retention_removes_findings_of_replaced_scans(db_path: Path) -> None:
    for _ in range(2):
        w, scan_id, base = _start(db_path)
        try:
            w.aggregate()
            w.put_findings([_finding(scan_id, base + 1)])
            w.finish_scan(stats(2, 2))
        finally:
            w.close()
    assert read(db_path, "SELECT COUNT(DISTINCT scan_id) FROM finding") == [(1,)]
    with pytest.raises(sqlite3.IntegrityError):
        conn = sqlite3.connect(db_path)
        try:
            conn.execute("UPDATE finding SET selectable = 0")
        finally:
            conn.close()
