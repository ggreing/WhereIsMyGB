"""Tests for the pure attribute / reparse-tag helpers (DESIGN §4.2)."""

from __future__ import annotations

import stat

import pytest
from hypothesis import given
from hypothesis import strategies as st

from storage_advisor.core import attrs as a
from storage_advisor.core.attrs import EntryKind, classify_entry
from storage_advisor.core.models import DirFlags, FileFlags

DIR = a.FILE_ATTRIBUTE_DIRECTORY
RP = a.FILE_ATTRIBUTE_REPARSE_POINT


def test_constant_values() -> None:
    assert a.FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS == 0x400000
    assert a.FILE_ATTRIBUTE_RECALL_ON_OPEN == 0x40000
    assert a.FILE_ATTRIBUTE_OFFLINE == 0x1000
    assert a.FILE_ATTRIBUTE_REPARSE_POINT == 0x400
    assert a.FILE_ATTRIBUTE_COMPRESSED == 0x800
    assert a.FILE_ATTRIBUTE_SPARSE_FILE == 0x200
    assert a.FILE_ATTRIBUTE_PINNED == 0x80000
    assert a.FILE_ATTRIBUTE_UNPINNED == 0x100000
    assert a.IO_REPARSE_TAG_NAME_SURROGATE_BIT == 0x20000000


@pytest.mark.parametrize(
    "bit",
    [
        a.FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS,
        a.FILE_ATTRIBUTE_RECALL_ON_OPEN,
        a.FILE_ATTRIBUTE_OFFLINE,
    ],
)
def test_is_cloud_placeholder_each_bit(bit: int) -> None:
    assert a.is_cloud_placeholder(bit | a.FILE_ATTRIBUTE_ARCHIVE)


def test_is_cloud_placeholder_ignores_pinning() -> None:
    assert not a.is_cloud_placeholder(a.FILE_ATTRIBUTE_PINNED | a.FILE_ATTRIBUTE_UNPINNED)


def test_is_reparse() -> None:
    assert a.is_reparse(RP | DIR)
    assert not a.is_reparse(DIR | a.FILE_ATTRIBUTE_HIDDEN)


@pytest.mark.parametrize(
    ("tag", "expected"),
    [
        (a.IO_REPARSE_TAG_MOUNT_POINT, True),
        (a.IO_REPARSE_TAG_SYMLINK, True),
        (a.IO_REPARSE_TAG_LX_SYMLINK, True),
        (a.IO_REPARSE_TAG_APPEXECLINK, False),  # no surrogate bit, but see is_link_tag
        (a.IO_REPARSE_TAG_WOF, False),
        (a.IO_REPARSE_TAG_DEDUP, False),
        (a.IO_REPARSE_TAG_CLOUD, False),
        (0, False),
    ],
)
def test_is_name_surrogate(tag: int, expected: bool) -> None:
    assert a.is_name_surrogate(tag) is expected


def test_is_link_tag_includes_appexeclink() -> None:
    assert a.is_link_tag(a.IO_REPARSE_TAG_APPEXECLINK)
    assert a.is_link_tag(a.IO_REPARSE_TAG_SYMLINK)
    assert not a.is_link_tag(a.IO_REPARSE_TAG_WOF)


@pytest.mark.parametrize("n", range(16))
def test_is_cloud_tag_family(n: int) -> None:
    assert a.is_cloud_tag(a.IO_REPARSE_TAG_CLOUD | (n << 12))


@pytest.mark.parametrize(
    "tag",
    [a.IO_REPARSE_TAG_PROJFS, a.IO_REPARSE_TAG_WOF, a.IO_REPARSE_TAG_SYMLINK, 0, 0x9000101B],
)
def test_is_cloud_tag_rejects_others(tag: int) -> None:
    assert not a.is_cloud_tag(tag)


@pytest.mark.parametrize(
    ("attrs", "tag", "is_dir", "kind"),
    [
        (DIR, 0, True, EntryKind.NORMAL_DIR),
        (a.FILE_ATTRIBUTE_ARCHIVE, 0, False, EntryKind.NORMAL_FILE),
        # Directory reparse points are never descended, whatever the tag.
        (DIR | RP, a.IO_REPARSE_TAG_MOUNT_POINT, True, EntryKind.LINK_DIR),
        (DIR | RP, a.IO_REPARSE_TAG_SYMLINK, True, EntryKind.LINK_DIR),
        (DIR | RP, a.IO_REPARSE_TAG_WOF, True, EntryKind.LINK_DIR),
        (DIR | RP, a.IO_REPARSE_TAG_PROJFS, True, EntryKind.LINK_DIR),
        # Files: name surrogates and AppExecLink are links; other tags are real data.
        (RP, a.IO_REPARSE_TAG_SYMLINK, False, EntryKind.LINK_FILE),
        (RP, a.IO_REPARSE_TAG_LX_SYMLINK, False, EntryKind.LINK_FILE),
        (RP, a.IO_REPARSE_TAG_APPEXECLINK, False, EntryKind.LINK_FILE),
        (RP, a.IO_REPARSE_TAG_WOF, False, EntryKind.NON_LINK_REPARSE_FILE),
        (RP, a.IO_REPARSE_TAG_DEDUP, False, EntryKind.NON_LINK_REPARSE_FILE),
        # Measured: OneDrive root, attrs 0x431, tag 0x9000701A -> local sync dir.
        (0x431, 0x9000701A, True, EntryKind.SYNC_DIR),
        (RP | a.FILE_ATTRIBUTE_PINNED, 0x9000201A, False, EntryKind.SYNC_FILE),
        # Cloud placeholders win over everything, including the reparse bit.
        (DIR | RP | a.FILE_ATTRIBUTE_RECALL_ON_OPEN, 0x9000701A, True, EntryKind.CLOUD_DIR),
        (RP | a.FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS, 0x9000201A, False, EntryKind.CLOUD_FILE),
        (RP | a.FILE_ATTRIBUTE_OFFLINE, a.IO_REPARSE_TAG_SYMLINK, False, EntryKind.CLOUD_FILE),
        (a.FILE_ATTRIBUTE_OFFLINE, 0, False, EntryKind.CLOUD_FILE),
        # The tag is ignored without the reparse attribute.
        (a.FILE_ATTRIBUTE_ARCHIVE, a.IO_REPARSE_TAG_SYMLINK, False, EntryKind.NORMAL_FILE),
    ],
)
def test_classify_entry(attrs: int, tag: int, is_dir: bool, kind: EntryKind) -> None:
    assert classify_entry(attrs, tag, is_dir) is kind


@given(attrs=st.integers(0, 0xFFFFFFFF), tag=st.integers(0, 0xFFFFFFFF), is_dir=st.booleans())
def test_classify_entry_invariants(attrs: int, tag: int, is_dir: bool) -> None:
    kind = classify_entry(attrs, tag, is_dir)
    if a.is_cloud_placeholder(attrs):
        assert kind in (EntryKind.CLOUD_DIR, EntryKind.CLOUD_FILE)
    descended = kind in (EntryKind.NORMAL_DIR, EntryKind.SYNC_DIR)
    if descended and a.is_reparse(attrs):
        # The only reparse directories ever descended carry a Cloud Files tag.
        assert a.is_cloud_tag(tag)
    assert kind.value.endswith("_dir") is is_dir


def test_dir_flags_for() -> None:
    hidden_sys = a.FILE_ATTRIBUTE_HIDDEN | a.FILE_ATTRIBUTE_SYSTEM
    assert a.dir_flags_for(EntryKind.NORMAL_DIR, DIR) == DirFlags.NONE
    assert a.dir_flags_for(EntryKind.LINK_DIR, DIR | RP) == DirFlags.REPARSE
    assert a.dir_flags_for(EntryKind.CLOUD_DIR, DIR) == DirFlags.CLOUD
    assert a.dir_flags_for(EntryKind.SYNC_DIR, DIR) == DirFlags.CLOUD_TAGGED
    assert a.dir_flags_for(EntryKind.NORMAL_DIR, DIR | hidden_sys) == (
        DirFlags.HIDDEN | DirFlags.SYSTEM
    )
    with pytest.raises(ValueError, match="not a directory kind"):
        a.dir_flags_for(EntryKind.NORMAL_FILE, 0)


def test_file_flags_for() -> None:
    assert a.file_flags_for(EntryKind.NORMAL_FILE, 0) == FileFlags.NONE
    assert a.file_flags_for(EntryKind.LINK_FILE, RP) == FileFlags.REPARSE
    assert a.file_flags_for(EntryKind.NON_LINK_REPARSE_FILE, RP) == FileFlags.REPARSE_NONLINK
    assert a.file_flags_for(EntryKind.CLOUD_FILE, 0) == FileFlags.CLOUD
    assert a.file_flags_for(EntryKind.SYNC_FILE, RP) == FileFlags.CLOUD_TAGGED
    compressed_sparse = a.FILE_ATTRIBUTE_COMPRESSED | a.FILE_ATTRIBUTE_SPARSE_FILE
    assert a.file_flags_for(EntryKind.NORMAL_FILE, compressed_sparse) == (
        FileFlags.COMPRESSED | FileFlags.SPARSE
    )
    assert a.file_flags_for(EntryKind.NORMAL_FILE, a.FILE_ATTRIBUTE_HIDDEN) == FileFlags.HIDDEN
    with pytest.raises(ValueError, match="not a file kind"):
        a.file_flags_for(EntryKind.NORMAL_DIR, DIR)


@pytest.mark.parametrize(
    ("mode", "name", "expected_kind", "hidden"),
    [
        (stat.S_IFDIR | 0o755, "src", EntryKind.NORMAL_DIR, False),
        (stat.S_IFREG | 0o644, ".env", EntryKind.NORMAL_FILE, True),
        (stat.S_IFLNK | 0o777, "link", EntryKind.LINK_FILE, False),
        (stat.S_IFIFO | 0o644, "fifo", EntryKind.NORMAL_FILE, False),
    ],
)
def test_posix_attrs(mode: int, name: str, expected_kind: EntryKind, hidden: bool) -> None:
    attrs, tag = a.posix_attrs(mode, name)
    assert classify_entry(attrs, tag, a.is_directory(attrs)) is expected_kind
    assert bool(attrs & a.FILE_ATTRIBUTE_HIDDEN) is hidden
