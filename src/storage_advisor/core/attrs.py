"""Windows file attribute / reparse tag constants and pure classification helpers (DESIGN §4.2).

Everything here is pure (no I/O) and platform independent, so it can be unit tested on any
OS. The scanner feeds it ``st_file_attributes`` / ``st_reparse_tag`` from
``DirEntry.stat(follow_symlinks=False)`` on Windows, or values synthesized by
:func:`posix_attrs` elsewhere.
"""

from __future__ import annotations

import enum
import stat as _stat

from storage_advisor.core.models import DirFlags, FileFlags

__all__ = [
    "CLOUD_PLACEHOLDER_MASK",
    "FILE_ATTRIBUTE_ARCHIVE",
    "FILE_ATTRIBUTE_COMPRESSED",
    "FILE_ATTRIBUTE_DEVICE",
    "FILE_ATTRIBUTE_DIRECTORY",
    "FILE_ATTRIBUTE_ENCRYPTED",
    "FILE_ATTRIBUTE_HIDDEN",
    "FILE_ATTRIBUTE_INTEGRITY_STREAM",
    "FILE_ATTRIBUTE_NORMAL",
    "FILE_ATTRIBUTE_NOT_CONTENT_INDEXED",
    "FILE_ATTRIBUTE_NO_SCRUB_DATA",
    "FILE_ATTRIBUTE_OFFLINE",
    "FILE_ATTRIBUTE_PINNED",
    "FILE_ATTRIBUTE_READONLY",
    "FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS",
    "FILE_ATTRIBUTE_RECALL_ON_OPEN",
    "FILE_ATTRIBUTE_REPARSE_POINT",
    "FILE_ATTRIBUTE_SPARSE_FILE",
    "FILE_ATTRIBUTE_SYSTEM",
    "FILE_ATTRIBUTE_TEMPORARY",
    "FILE_ATTRIBUTE_UNPINNED",
    "FILE_ATTRIBUTE_VIRTUAL",
    "IO_REPARSE_TAG_AF_UNIX",
    "IO_REPARSE_TAG_APPEXECLINK",
    "IO_REPARSE_TAG_CLOUD",
    "IO_REPARSE_TAG_CLOUD_MASK",
    "IO_REPARSE_TAG_DEDUP",
    "IO_REPARSE_TAG_DIRECTORY_BIT",
    "IO_REPARSE_TAG_LX_SYMLINK",
    "IO_REPARSE_TAG_MICROSOFT_BIT",
    "IO_REPARSE_TAG_MOUNT_POINT",
    "IO_REPARSE_TAG_NAME_SURROGATE_BIT",
    "IO_REPARSE_TAG_PROJFS",
    "IO_REPARSE_TAG_SYMLINK",
    "IO_REPARSE_TAG_WCI",
    "IO_REPARSE_TAG_WOF",
    "EXACT_ALLOC_REPARSE_TAGS",
    "EntryKind",
    "classify_entry",
    "dir_flags_for",
    "file_flags_for",
    "is_cloud_placeholder",
    "is_cloud_tag",
    "is_directory",
    "is_link_tag",
    "is_name_surrogate",
    "is_reparse",
    "may_measure_alloc",
    "merge_probe_attrs",
    "posix_attrs",
]

# --- FILE_ATTRIBUTE_* (winnt.h) ---------------------------------------------------------------

FILE_ATTRIBUTE_READONLY = 0x00000001
FILE_ATTRIBUTE_HIDDEN = 0x00000002
FILE_ATTRIBUTE_SYSTEM = 0x00000004
FILE_ATTRIBUTE_DIRECTORY = 0x00000010
FILE_ATTRIBUTE_ARCHIVE = 0x00000020
FILE_ATTRIBUTE_DEVICE = 0x00000040
FILE_ATTRIBUTE_NORMAL = 0x00000080
FILE_ATTRIBUTE_TEMPORARY = 0x00000100
FILE_ATTRIBUTE_SPARSE_FILE = 0x00000200
FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400
FILE_ATTRIBUTE_COMPRESSED = 0x00000800
FILE_ATTRIBUTE_OFFLINE = 0x00001000
FILE_ATTRIBUTE_NOT_CONTENT_INDEXED = 0x00002000
FILE_ATTRIBUTE_ENCRYPTED = 0x00004000
FILE_ATTRIBUTE_INTEGRITY_STREAM = 0x00008000
FILE_ATTRIBUTE_VIRTUAL = 0x00010000
FILE_ATTRIBUTE_NO_SCRUB_DATA = 0x00020000
# Same value as FILE_ATTRIBUTE_EA; in directory enumeration results it means RECALL_ON_OPEN.
FILE_ATTRIBUTE_RECALL_ON_OPEN = 0x00040000
FILE_ATTRIBUTE_PINNED = 0x00080000
FILE_ATTRIBUTE_UNPINNED = 0x00100000
FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x00400000

#: Any of these bits marks a cloud placeholder whose data is not (fully) local (DESIGN §4.2).
CLOUD_PLACEHOLDER_MASK = (
    FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS | FILE_ATTRIBUTE_RECALL_ON_OPEN | FILE_ATTRIBUTE_OFFLINE
)

# --- IO_REPARSE_TAG_* (winnt.h) ---------------------------------------------------------------

IO_REPARSE_TAG_MICROSOFT_BIT = 0x80000000
IO_REPARSE_TAG_NAME_SURROGATE_BIT = 0x20000000
IO_REPARSE_TAG_DIRECTORY_BIT = 0x10000000

IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003  # junctions and volume mount points
IO_REPARSE_TAG_SYMLINK = 0xA000000C
IO_REPARSE_TAG_LX_SYMLINK = 0xA000001D
# AppExecLink has NO name-surrogate bit, but it is a link (WindowsApps aliases).
IO_REPARSE_TAG_APPEXECLINK = 0x8000001B
IO_REPARSE_TAG_DEDUP = 0x80000013
IO_REPARSE_TAG_WOF = 0x80000017
IO_REPARSE_TAG_WCI = 0x80000018
IO_REPARSE_TAG_AF_UNIX = 0x80000023
IO_REPARSE_TAG_PROJFS = 0x9000001C
# Cloud Files API family: IO_REPARSE_TAG_CLOUD and CLOUD_1..CLOUD_F differ only in 0xF000.
IO_REPARSE_TAG_CLOUD = 0x9000001A
IO_REPARSE_TAG_CLOUD_MASK = 0x0000F000


class EntryKind(enum.Enum):
    """How the scanner must treat one directory entry (DESIGN §4.2)."""

    NORMAL_DIR = "normal_dir"
    """Plain directory: descend."""
    NORMAL_FILE = "normal_file"
    """Plain file: alloc = cluster rounding (or GetCompressedFileSizeW if compressed/sparse)."""
    LINK_DIR = "link_dir"
    """Directory with the reparse bit and any non-cloud tag (junction, symlink, mount point,
    ProjFS, ...): never descend; record as a zero-size leaf with ``DirFlags.REPARSE``."""
    LINK_FILE = "link_file"
    """Name-surrogate file (symlink, LX symlink) or AppExecLink: size 0, alloc 0."""
    NON_LINK_REPARSE_FILE = "non_link_reparse_file"
    """Real file behind a non-link reparse tag. Only WOF/CompactOS and Data Dedup files are
    measured with ``GetCompressedFileSizeW`` (:func:`may_measure_alloc`); any other tag
    (ProjFS, HSM, vendor filters) is sized by cluster rounding without opening it."""
    CLOUD_DIR = "cloud_dir"
    """Cloud placeholder directory (recall/offline attributes): never descend, never open."""
    CLOUD_FILE = "cloud_file"
    """Cloud placeholder file: local alloc 0, never open or hash."""
    SYNC_DIR = "sync_dir"
    """Directory carrying a Cloud Files reparse tag but no recall/offline attribute (for
    example the OneDrive sync root itself, attrs 0x431 / tag 0x9000701A). DESIGN §4.2 never
    descends a reparse directory: by default it is recorded as a leaf with
    ``DirFlags.CLOUD_TAGGED | DirFlags.EXCLUDED`` (ADR-0009); it is descended only when the
    scan plan opts in (``ScanPlan.descend_sync_dirs``)."""
    SYNC_FILE = "sync_file"
    """File carrying a Cloud Files reparse tag but no recall/offline attribute (a hydrated
    cloud file): fully local; alloc = cluster rounding, never call any API that opens it."""


def is_directory(attrs: int) -> bool:
    """Return True if ``FILE_ATTRIBUTE_DIRECTORY`` is set."""
    return bool(attrs & FILE_ATTRIBUTE_DIRECTORY)


def is_cloud_placeholder(attrs: int) -> bool:
    """Return True if any of RECALL_ON_DATA_ACCESS, RECALL_ON_OPEN or OFFLINE is set."""
    return bool(attrs & CLOUD_PLACEHOLDER_MASK)


def is_reparse(attrs: int) -> bool:
    """Return True if ``FILE_ATTRIBUTE_REPARSE_POINT`` is set."""
    return bool(attrs & FILE_ATTRIBUTE_REPARSE_POINT)


def is_name_surrogate(tag: int) -> bool:
    """Return True if the reparse tag has the name-surrogate bit (0x20000000)."""
    return bool(tag & IO_REPARSE_TAG_NAME_SURROGATE_BIT)


def is_link_tag(tag: int) -> bool:
    """Return True for tags that point elsewhere: name surrogates plus AppExecLink."""
    return is_name_surrogate(tag) or tag == IO_REPARSE_TAG_APPEXECLINK


def is_cloud_tag(tag: int) -> bool:
    """Return True for the Cloud Files API tag family (IO_REPARSE_TAG_CLOUD[_1.._F])."""
    return (tag & ~IO_REPARSE_TAG_CLOUD_MASK) & 0xFFFFFFFF == IO_REPARSE_TAG_CLOUD


#: The only reparse tags whose files may be measured with ``GetCompressedFileSizeW`` (DESIGN
#: §4.2): WOF/CompactOS and Data Dedup files are real local data owned by in-box filters.
EXACT_ALLOC_REPARSE_TAGS: frozenset[int] = frozenset({IO_REPARSE_TAG_WOF, IO_REPARSE_TAG_DEDUP})


def may_measure_alloc(attrs: int, tag: int) -> bool:
    """Return True if an API that opens the file by name may be used to measure it.

    False for cloud placeholders; for a reparse point only the WOF and Data Dedup tags
    are allowed (any other tag belongs to a filter that may recall or virtualize data on
    open: Cloud Files, ProjFS, HSM, vendor backup filters, links).
    """
    if is_cloud_placeholder(attrs):
        return False
    if is_reparse(attrs):
        return tag in EXACT_ALLOC_REPARSE_TAGS
    return True


def merge_probe_attrs(listing: int | None, direct: int | None) -> int | None:
    """Combine the attributes of one entry from its parent listing and ``GetFileAttributesW``.

    The listing is authoritative (it is the only source of the reparse bit on the OneDrive
    root, 0x431 vs 0x31). ``0x00040000`` means RECALL_ON_OPEN only in enumeration results;
    in a direct query it is ``FILE_ATTRIBUTE_EA``, so it is masked out of ``direct``.
    Returns None when both are None.
    """
    if listing is None and direct is None:
        return None
    direct_bits = (direct or 0) & ~FILE_ATTRIBUTE_RECALL_ON_OPEN
    return (listing or 0) | direct_bits


def classify_entry(attrs: int, reparse_tag: int, is_dir: bool) -> EntryKind:
    """Classify one entry. The cloud placeholder check runs BEFORE the reparse check.

    Args:
        attrs: ``st_file_attributes`` (Windows) or :func:`posix_attrs` output.
        reparse_tag: ``st_reparse_tag``; ignored unless the reparse bit is set in ``attrs``.
        is_dir: whether the entry is a directory. Callers normally pass
            ``is_directory(attrs)``; never call ``DirEntry.is_dir()`` (it may follow links).

    Order:
        1. recall/offline attributes -> CLOUD_DIR / CLOUD_FILE.
        2. reparse bit with a Cloud Files tag -> SYNC_DIR / SYNC_FILE (local content).
        3. reparse bit on a directory (any other tag) -> LINK_DIR.
        4. reparse bit on a file: link tag -> LINK_FILE, else NON_LINK_REPARSE_FILE.
        5. otherwise NORMAL_DIR / NORMAL_FILE.
    """
    if is_cloud_placeholder(attrs):
        return EntryKind.CLOUD_DIR if is_dir else EntryKind.CLOUD_FILE
    if is_reparse(attrs):
        if is_cloud_tag(reparse_tag):
            return EntryKind.SYNC_DIR if is_dir else EntryKind.SYNC_FILE
        if is_dir:
            return EntryKind.LINK_DIR
        if is_link_tag(reparse_tag):
            return EntryKind.LINK_FILE
        return EntryKind.NON_LINK_REPARSE_FILE
    return EntryKind.NORMAL_DIR if is_dir else EntryKind.NORMAL_FILE


def _common_attr_flags(attrs: int) -> int:
    value = 0
    if attrs & FILE_ATTRIBUTE_SYSTEM:
        value |= DirFlags.SYSTEM
    if attrs & FILE_ATTRIBUTE_HIDDEN:
        value |= DirFlags.HIDDEN
    return value


def dir_flags_for(kind: EntryKind, attrs: int) -> DirFlags:
    """Return the scanner-owned flags for a directory record of ``kind``.

    REPARSE for LINK_DIR, CLOUD for CLOUD_DIR, CLOUD_TAGGED for SYNC_DIR, plus SYSTEM/HIDDEN
    from ``attrs``. Flags the scanner discovers later (DENIED, PARTIAL, EXCLUDED) and
    aggregation flags (CLOUD_DESCENDANT) are OR-ed in by their owners.

    Raises:
        ValueError: if ``kind`` is a file kind.
    """
    flags = DirFlags(_common_attr_flags(attrs))
    if kind is EntryKind.NORMAL_DIR:
        return flags
    if kind is EntryKind.LINK_DIR:
        return flags | DirFlags.REPARSE
    if kind is EntryKind.CLOUD_DIR:
        return flags | DirFlags.CLOUD
    if kind is EntryKind.SYNC_DIR:
        return flags | DirFlags.CLOUD_TAGGED
    raise ValueError(f"not a directory kind: {kind}")


def file_flags_for(kind: EntryKind, attrs: int) -> FileFlags:
    """Return the scanner-owned flags for a file record of ``kind``.

    REPARSE for LINK_FILE, REPARSE_NONLINK for NON_LINK_REPARSE_FILE, CLOUD for CLOUD_FILE,
    CLOUD_TAGGED for SYNC_FILE, plus SYSTEM/HIDDEN/COMPRESSED/SPARSE from ``attrs``.

    Raises:
        ValueError: if ``kind`` is a directory kind.
    """
    flags = FileFlags(_common_attr_flags(attrs))
    if attrs & FILE_ATTRIBUTE_COMPRESSED:
        flags |= FileFlags.COMPRESSED
    if attrs & FILE_ATTRIBUTE_SPARSE_FILE:
        flags |= FileFlags.SPARSE
    if kind is EntryKind.NORMAL_FILE:
        return flags
    if kind is EntryKind.LINK_FILE:
        return flags | FileFlags.REPARSE
    if kind is EntryKind.NON_LINK_REPARSE_FILE:
        return flags | FileFlags.REPARSE_NONLINK
    if kind is EntryKind.CLOUD_FILE:
        return flags | FileFlags.CLOUD
    if kind is EntryKind.SYNC_FILE:
        return flags | FileFlags.CLOUD_TAGGED
    raise ValueError(f"not a file kind: {kind}")


def posix_attrs(st_mode: int, name: str) -> tuple[int, int]:
    """Synthesize ``(attrs, reparse_tag)`` from an ``lstat`` mode on non-Windows platforms.

    Directories get ``FILE_ATTRIBUTE_DIRECTORY``; symlinks get ``FILE_ATTRIBUTE_REPARSE_POINT``
    with ``IO_REPARSE_TAG_SYMLINK`` (plus the directory bit is NOT added, because ``lstat``
    does not say what a link points to, so links always classify as LINK_FILE); dot-names get
    ``FILE_ATTRIBUTE_HIDDEN``. Other file types (fifo, socket, device) are reported as
    ``FILE_ATTRIBUTE_DEVICE`` regular files so the scanner records them with their size.
    """
    attrs = 0
    tag = 0
    if _stat.S_ISLNK(st_mode):
        attrs |= FILE_ATTRIBUTE_REPARSE_POINT
        tag = IO_REPARSE_TAG_SYMLINK
    elif _stat.S_ISDIR(st_mode):
        attrs |= FILE_ATTRIBUTE_DIRECTORY
    elif not _stat.S_ISREG(st_mode):
        attrs |= FILE_ATTRIBUTE_DEVICE
    if name.startswith("."):
        attrs |= FILE_ATTRIBUTE_HIDDEN
    return attrs, tag
