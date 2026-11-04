"""Append-only ``audit.jsonl`` in the data folder (DESIGN §5.1, §7.1 step 8).

Every executed item gets two JSON lines: ``event="before"`` right before the shell is
called and ``event="after"`` with the outcome. Each line is flushed and ``fsync``-ed
before the executor continues; if the ``before`` line cannot be written the item is not
executed. The file is only ever opened in append mode and never rewritten.

Record fields: ``v`` (format version 1), ``event``, ``batch`` (one id per ``clean`` run),
``seq`` (item number in the batch), ``time`` (epoch s), ``handle``, ``scan_uid``,
``finding_id``, ``path`` (original path), ``kind``, ``file_id``, ``size``, ``rule_ids``,
``risk``; ``after`` adds ``outcome``, ``reason``, ``detail``, ``recycle_path`` (full
``$R`` path), ``recycle_name`` (``$R`` name), ``hresult`` and ``target_present`` (for
``interrupted`` / ``timeout``: the state observed afterwards).
"""

from __future__ import annotations

import json
import ntpath
import os
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from storage_advisor.trash.model import Item, ItemResult

__all__ = ["AUDIT_FILE_NAME", "AuditLog", "read_audit", "read_records"]

AUDIT_FILE_NAME = "audit.jsonl"
_VERSION = 1


def _base(item: Item, batch: str, seq: int, now: float) -> dict[str, Any]:
    f = item.target.finding
    return {
        "v": _VERSION,
        "batch": batch,
        "seq": seq,
        "time": round(now, 3),
        "handle": item.handle,
        "scan_uid": item.scan_uid,
        "finding_id": f.id,
        "path": f.path,
        "kind": f.target_kind,
        "file_id": item.target.file_id,
        "size": item.size,
        "rule_ids": list(f.rule_ids),
        "risk": f.risk,
    }


@dataclass(slots=True)
class AuditLog:
    """Writer of one batch's records (``data_dir / audit.jsonl``)."""

    data_dir: Path
    clock: Callable[[], float] = time.time
    batch: str = field(default_factory=lambda: uuid.uuid4().hex)

    @property
    def path(self) -> Path:
        return self.data_dir / AUDIT_FILE_NAME

    def _append(self, record: dict[str, Any]) -> None:
        line = json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n"
        with self.path.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())

    def before(self, item: Item, seq: int) -> None:
        """Record the intent to move ``item``.

        Raises:
            OSError: the record could not be written (the item must not be executed).
        """
        rec = _base(item, self.batch, seq, self.clock())
        rec["event"] = "before"
        self._append(rec)

    def after(self, result: ItemResult, seq: int) -> None:
        """Record the outcome of an executed item.

        Raises:
            OSError: the record could not be written.
        """
        rec = _base(result.item, self.batch, seq, self.clock())
        rp = result.recycle_path
        rec.update(
            event="after",
            outcome=result.outcome.value,
            reason=None if result.reason is None else result.reason.value,
            detail=result.detail,
            recycle_path=rp,
            recycle_name=None if rp is None else ntpath.basename(rp),
            hresult=result.hresult,
            target_present=result.target_present,
        )
        self._append(rec)


def read_audit(data_dir: Path) -> tuple[list[dict[str, Any]], int]:
    """Every JSON-object line of ``data_dir / audit.jsonl`` in file order, and the number
    of lines that were not (a missing file gives ``([], 0)``)."""
    path = data_dir / AUDIT_FILE_NAME
    try:
        fh = path.open(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return [], 0
    records: list[dict[str, Any]] = []
    bad = 0
    with fh:
        for line in fh:
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                bad += 1
                continue
            if isinstance(rec, dict):
                records.append(rec)
            else:
                bad += 1
    return records, bad


def read_records(data_dir: Path) -> Iterator[dict[str, Any]]:
    """The well-formed records of :func:`read_audit` (malformed lines are skipped)."""
    yield from read_audit(data_dir)[0]
