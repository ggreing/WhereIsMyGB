r"""Whole-drive scans written to a real scan.db without touching any drive (ADR-0011).

:func:`write_tree` stores a :class:`~fixtures.trees.TreeBuilder` tree (for example one
rooted at ``C:\``) through the real ``store.writer.Writer``, judges it with the real
engine (``rules.engine.run_judgement`` over the stored rows, ``CACHEDIR.TAG`` never read)
and completes the scan. Only paths are strings here: nothing is listed, opened or
stat'ed, so a "C:" or "D:" scan is safe to fabricate in a test.

Sizes must come from files (``b.f(..., alloc=...)``): ``TreeBuilder.d(alloc=...)`` extras
are not rows, so ``Writer.aggregate`` would not see them.
"""

from __future__ import annotations

from pathlib import Path

from storage_advisor.core import paths
from storage_advisor.core.models import (
    DirRecord,
    DriveType,
    FileRecord,
    FsType,
    Media,
    Preflight,
    ScanPlan,
    ScanRow,
    ScanStats,
    ScanStrategy,
)
from storage_advisor.rules.context import JudgeContext
from storage_advisor.rules.engine import run_judgement
from storage_advisor.rules.model import Rule
from storage_advisor.rules.tree import TreeView
from storage_advisor.store.schema import open_scan_db
from storage_advisor.store.writer import Writer

__all__ = ["preflight_for", "write_tree"]


def preflight_for(root: str) -> Preflight:
    return Preflight(
        root_input=root,
        root=root,
        root_key=paths.key_from_canonical(root),
        volume_root=root[:3],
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


def write_tree(db_path: Path, tree: TreeView, ctx: JudgeContext, rules: list[Rule]) -> ScanRow:
    """Store ``tree``, judge it and return the completed scan row."""
    assert tree.root_id is not None
    root = tree.dirs[tree.root_id]
    with Writer(db_path) as w:
        sctx = w.start(
            preflight_for(root.path),
            ScanPlan(strategy=ScanStrategy.SCANDIR_SEQUENTIAL, workers=1),
        )
        remap = {old: sctx.dir_id_base + i for i, old in enumerate(sorted(tree.dirs))}
        dirs = [
            DirRecord(
                remap[d.id],
                sctx.scan_id,
                None if d.parent_id is None else remap[d.parent_id],
                d.path,
                d.key,
                16,
                d.mtime_ns,
                d.flags,
            )
            for d in tree.ordered()
        ]
        w.put_dirs(dirs)
        files = [
            FileRecord(
                remap[f.dir_id], f.name, f.ext, f.size, f.alloc, f.mtime_ns, f.mtime_ns, 32, f.flags
            )
            for f in tree.files.values()
        ]
        w.put_files(files)
        w.aggregate()
        conn = open_scan_db(db_path, readonly=True)
        try:
            judgement = run_judgement(
                conn, sctx.scan_id, rules, ctx, tag_reader=lambda _p, _n: None
            )
        finally:
            conn.close()
        w.put_findings(judgement.records)
        return w.finish_scan(ScanStats(len(dirs), len(files), 0, 0, 0, 0, 0, 0, 0, 0.1))
