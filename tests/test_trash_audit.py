"""``trash.audit`` (append-only ``audit.jsonl``) and ``trash.history``."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from fixtures.trash import item
from storage_advisor.trash import audit as audit_mod
from storage_advisor.trash.audit import AUDIT_FILE_NAME, AuditLog, read_records
from storage_advisor.trash.history import load_history
from storage_advisor.trash.model import ItemResult, Outcome, Reason

R = r"C:\$Recycle.Bin\S-1-5-21-1\$RABC123"


def test_before_and_after_records(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    synced: list[int] = []
    real_fsync = os.fsync
    monkeypatch.setattr(audit_mod.os, "fsync", lambda fd: (synced.append(fd), real_fsync(fd)))
    it = item(r"C:\p\__pycache__", fid=7, rule_ids=("dev.pycache",))
    log = AuditLog(tmp_path, clock=lambda: 1000.0, batch="b1")
    log.before(it, 1)
    log.after(ItemResult(it, Outcome.RECYCLED, recycle_path=R), 1)
    log.after(ItemResult(it, Outcome.REFUSED, Reason.SHELL_REFUSED, "perform", hresult=-1), 2)
    lines = (tmp_path / AUDIT_FILE_NAME).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3 and len(synced) == 3
    before, after, refused = (json.loads(x) for x in lines)
    assert before["event"] == "before" and before["handle"] == "abcdef:7"
    assert before["path"] == r"C:\p\__pycache__" and before["rule_ids"] == ["dev.pycache"]
    assert before["file_id"] == "id-1" and before["size"] == 4096 and before["time"] == 1000.0
    assert after["outcome"] == "recycled" and after["recycle_name"] == "$RABC123"
    assert after["recycle_path"] == R and after["reason"] is None and after["batch"] == "b1"
    assert refused["reason"] == "shell_refused" and refused["recycle_name"] is None
    assert refused["hresult"] == -1


def test_audit_is_append_only(tmp_path: Path) -> None:
    (tmp_path / AUDIT_FILE_NAME).write_text('{"old": 1}\n', encoding="utf-8")
    AuditLog(tmp_path).before(item(r"C:\p\x"), 1)
    recs = list(read_records(tmp_path))
    assert recs[0] == {"old": 1} and recs[1]["event"] == "before"
    assert len(AuditLog(tmp_path).batch) == 32


def test_audit_write_failure_raises(tmp_path: Path) -> None:
    log = AuditLog(tmp_path / "missing-dir")
    with pytest.raises(OSError):
        log.before(item(r"C:\p\x"), 1)


def test_read_records_skips_garbage(tmp_path: Path) -> None:
    assert list(read_records(tmp_path)) == []
    (tmp_path / AUDIT_FILE_NAME).write_text('not json\n[1, 2]\n{"a": 1}\n', encoding="utf-8")
    assert list(read_records(tmp_path)) == [{"a": 1}]


def test_history(tmp_path: Path) -> None:
    it = item(r"C:\p\__pycache__", fid=7)
    log = AuditLog(tmp_path, clock=lambda: 50.0, batch="b")
    log.before(it, 1)
    log.after(ItemResult(it, Outcome.RECYCLED, recycle_path=R), 1)
    log.before(it, 2)
    log.after(ItemResult(it, Outcome.REFUSED, Reason.LOCKED), 2)
    log.before(it, 3)
    log.after(ItemResult(it, Outcome.RECYCLED, recycle_path=R + "2"), 3)
    with (tmp_path / AUDIT_FILE_NAME).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"event": "after", "time": True, "size": "x", "rule_ids": "no"}) + "\n")
    present = {R}
    hist = load_history(tmp_path, lexists=lambda p: p in present, drive_fixed=lambda r: True)
    assert hist.skipped == 1
    assert [e.outcome for e in hist.entries] == ["recycled", "refused", "recycled"]
    newest, refused, oldest = hist.entries
    assert newest.in_bin is False and oldest.in_bin is True and oldest.recycle_path == R
    assert refused.reason == "locked" and refused.in_bin is None and refused.recycle_path is None
    assert oldest.handle == "abcdef:7" and oldest.rule_ids == ("dev.pycache",)
    limited = load_history(tmp_path, lexists=lambda p: True, drive_fixed=lambda r: True, limit=2)
    assert len(limited.entries) == 2
