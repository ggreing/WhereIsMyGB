"""Loading the judged tree from scan.db and reading CACHEDIR.TAG (DESIGN §6.3 rule 6)."""

from __future__ import annotations

from pathlib import Path

import pytest

from fixtures.trees import TreeBuilder
from storage_advisor.core import paths
from storage_advisor.core.models import DirFlags, FileFlags, FileRecord, ext_of
from storage_advisor.rules.tree import (
    CACHEDIR_TAG_SIGNATURE,
    FileInterest,
    load_dirs,
    load_files,
    read_cachedir_tags,
    read_head,
)
from storage_advisor.store.schema import SCAN_DB_NAME, open_scan_db
from storage_advisor.store.writer import Writer
from test_store_writer import PLAN, ROOT, dir_rec, preflight, stats


def file_rec(dir_id: int, name: str) -> FileRecord:
    return FileRecord(dir_id, name, ext_of(name), 10, 4096, 5, 5, 0x20, 0)


def test_load_only_interesting_files(tmp_path: Path) -> None:
    db = tmp_path / SCAN_DB_NAME
    w = Writer(db, flush_interval_s=0.01)
    ctx = w.start(preflight(), PLAN)
    b = ctx.dir_id_base
    w.put_dirs([dir_rec(ctx, b, None, ROOT), dir_rec(ctx, b + 1, b, ROOT + "\\proj")])
    w.put_files(
        [
            file_rec(b + 1, "Package.JSON"),
            file_rec(b + 1, "main.c"),
            file_rec(b + 1, "disk.VHDX"),
            file_rec(b, ".sync_abc.db"),
            file_rec(b, "notes.txt"),
            file_rec(b, "other.txt"),
        ]
    )
    w.aggregate()
    w.finish_scan(stats(2, 6))
    w.close()
    conn = open_scan_db(db, readonly=True)
    try:
        tree = load_dirs(conn, ctx.scan_id)
        assert tree.root_id == b and tree.dirs[b + 1].name == "proj"
        load_files(
            conn,
            tree,
            FileInterest(
                names=frozenset({"package.json"}),
                exts=frozenset({"vhdx"}),
                name_globs=frozenset({".sync_*.db"}),
                newest_dir_ids=frozenset({b + 1}),
            ),
        )
        names = sorted(f.name for f in tree.files.values())
        assert names == [".sync_abc.db", "Package.JSON", "disk.VHDX"]
        assert tree.dirs[b + 1].own_files_newest_ns == 5
        load_files(conn, tree, FileInterest(dir_ids=frozenset({b})))
        assert {f.name for f in tree.dir_files(b)} == {".sync_abc.db", "notes.txt", "other.txt"}
        assert tree.dirs[b].files_complete
    finally:
        conn.close()


def _tagged(tmp_path: Path, content: bytes) -> tuple[TreeBuilder, int]:
    folder = tmp_path / "cache"
    folder.mkdir()
    (folder / "CACHEDIR.TAG").write_bytes(content)
    b = TreeBuilder(paths.canonical(tmp_path))
    node = b.d("cache")
    b.f("cache/CACHEDIR.TAG", size=len(content))
    return b, node.id


def test_exact_signature_is_recognized(tmp_path: Path) -> None:
    b, did = _tagged(tmp_path, CACHEDIR_TAG_SIGNATURE + b"\n# This file is a cache tag.\n")
    read_cachedir_tags(b.tree)
    assert did in b.tree.cachedir_tags


@pytest.mark.parametrize(
    "content",
    [
        b"Signature: 8a477f597d28d172789f06886806bc5",  # 42 bytes
        b"signature: 8a477f597d28d172789f06886806bc55",  # wrong case
        b"Signature: 8a477f597d28d172789f06886806bc56",
        b" Signature: 8a477f597d28d172789f06886806bc55",
    ],
)
def test_wrong_signatures_are_ignored(tmp_path: Path, content: bytes) -> None:
    b, did = _tagged(tmp_path, content)
    read_cachedir_tags(b.tree)
    assert did not in b.tree.cachedir_tags


@pytest.mark.parametrize(
    ("file_flags", "dir_flags"),
    [
        (int(FileFlags.CLOUD), 0),
        (int(FileFlags.CLOUD_TAGGED), 0),
        (int(FileFlags.REPARSE), 0),
        (int(FileFlags.REPARSE_NONLINK), 0),
        (int(FileFlags.NAME_LOSSY), 0),
        (0, int(DirFlags.CLOUD_TAGGED)),
        (0, int(DirFlags.CLOUD)),
    ],
)
def test_placeholders_and_links_are_never_opened(file_flags: int, dir_flags: int) -> None:
    b = TreeBuilder(r"C:\never\opened")
    b.d("c", flags=dir_flags)
    b.f("c/CACHEDIR.TAG", size=43, flags=file_flags)
    calls: list[str] = []

    def reader(path: str, n: int) -> bytes | None:
        calls.append(path)
        return CACHEDIR_TAG_SIGNATURE

    read_cachedir_tags(b.tree, reader=reader)
    assert calls == []
    assert not b.tree.cachedir_tags


def test_skip_dir_callback_and_small_files() -> None:
    b = TreeBuilder(r"C:\never\opened")
    b.f("sync/CACHEDIR.TAG", size=43)
    b.f("small/CACHEDIR.TAG", size=10)
    calls: list[str] = []

    def reader(path: str, n: int) -> bytes | None:
        calls.append(path)
        return None

    read_cachedir_tags(b.tree, reader=reader, skip_dir=lambda d: d.name == "sync")
    assert calls == []


def test_read_head_missing_file(tmp_path: Path) -> None:
    assert read_head(str(tmp_path / "nope"), 43) is None
