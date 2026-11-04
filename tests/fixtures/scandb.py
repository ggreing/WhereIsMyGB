"""Synthetic scan.db contents for ``clean`` tests: a completed scan with chosen findings.

Every target is a folder or file record under ``root`` (nothing is created on disk unless
the caller does it). Rows go through the real ``store.writer.Writer``, so the finding CHECK
constraints and the immutability trigger apply.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from storage_advisor.core import paths
from storage_advisor.core.models import (
    DirFlags,
    DirRecord,
    DriveType,
    FileRecord,
    FindingRecord,
    FsType,
    Media,
    Preflight,
    ScanPlan,
    ScanRow,
    ScanStats,
    ScanStrategy,
)
from storage_advisor.store.writer import Writer

__all__ = ["Spec", "write_scan"]


@dataclass(frozen=True)
class Spec:
    """One finding: ``rel`` below the root (``\\``-separated), folder unless ``file``."""

    rel: str
    rule: str | None = "dev.pycache"
    risk: str = "safe"
    source: str = "rule"
    action: str = "trash"
    selectable: bool = True
    default_selected: bool = True
    sync_root: bool = False
    bulk_ok: bool = True
    reclaim: int = 4096
    file: bool = False
    file_id: str | None = "fid"
    block_reason: str | None = None


def _preflight(root: str) -> Preflight:
    return Preflight(
        root_input=root,
        root=root,
        root_key=paths.key_from_canonical(root),
        volume_root="C:\\",
        volume_guid=None,
        fs_type=FsType.NTFS,
        fs_name="NTFS",
        drive_type=DriveType.FIXED,
        media=Media.SSD,
        cluster_size=4096,
        volume_serial=1,
        free_bytes=0,
        total_bytes=0,
        is_remote=False,
        is_subst=False,
        elevated=False,
    )


def write_scan(db_path: Path, root: str, specs: list[Spec]) -> ScanRow:
    """Write a completed scan of ``root`` with one finding per spec.

    Finding ids follow the spec order (1-based within this database when it is fresh);
    use the returned scan's id with ``queries.finding_targets`` to map them.
    """
    with Writer(db_path) as w:
        ctx = w.start(
            _preflight(root), ScanPlan(strategy=ScanStrategy.SCANDIR_SEQUENTIAL, workers=1)
        )
        next_id = ctx.dir_id_base
        dirs: dict[str, int] = {}
        records: list[DirRecord] = []

        def ensure(path: str, parent: int | None, flags: int = 0) -> int:
            nonlocal next_id
            key = paths.key_from_canonical(path)
            if key in dirs:
                return dirs[key]
            did = next_id
            next_id += 1
            dirs[key] = did
            records.append(DirRecord(did, ctx.scan_id, parent, path, key, 16, 1, flags))
            return did

        root_id = ensure(root, None, int(DirFlags.SCAN_ROOT))
        targets: list[tuple[Spec, str, int]] = []
        files: list[FileRecord] = []
        for spec in specs:
            parts = spec.rel.split("\\")
            parent_id, cur = root_id, root
            folders = parts[:-1] if spec.file else parts
            for part in folders:
                cur = paths.join(cur, part)
                parent_id = ensure(cur, parent_id)
            targets.append((spec, cur, parent_id))
        w.put_dirs(records)
        file_ids: list[tuple[str, int, str]] = []
        for spec, _cur, did in targets:
            if spec.file:
                name = spec.rel.split("\\")[-1]
                files.append(FileRecord(did, name, None, 10, spec.reclaim, 1, 1, 32, 0))
            else:
                files.append(FileRecord(did, "x.bin", "bin", 10, spec.reclaim, 1, 1, 32, 0))
        w.put_files(files)
        w.aggregate()
        findings: list[FindingRecord] = []
        for i, (spec, _cur, did) in enumerate(targets):
            kind = "file" if spec.file else "dir"
            target_id = did
            if spec.file:
                target_id = _file_row_id(w, did, spec.rel.split("\\")[-1])
            findings.append(
                FindingRecord(
                    scan_id=ctx.scan_id,
                    target_kind=kind,
                    target_id=target_id,
                    source=spec.source,
                    rule_ids=None if spec.rule is None else f'["{spec.rule}"]',
                    risk=spec.risk,
                    action=spec.action,
                    selectable=int(spec.selectable),
                    default_selected=int(spec.default_selected),
                    sync_root=int(spec.sync_root),
                    bulk_ok=int(spec.bulk_ok),
                    reclaim_alloc=spec.reclaim,
                    shared_alloc=0,
                    block_reason=spec.block_reason,
                )
            )
            if spec.file_id is not None:
                file_ids.append((kind, target_id, f"{spec.file_id}-{i}"))
        w.put_findings(findings)
        w.put_file_ids(file_ids)
        return w.finish_scan(ScanStats(len(records), len(files), 0, 0, 0, 0, 0, 0, 0, 0.1))


def _file_row_id(w: Writer, dir_id: int, name: str) -> int:
    import sqlite3

    conn = sqlite3.connect(w.db_path)
    try:
        row = conn.execute(
            "SELECT id FROM file WHERE dir_id = ? AND name = ?", (dir_id, name)
        ).fetchone()
    finally:
        conn.close()
    assert row is not None
    return int(row[0])
