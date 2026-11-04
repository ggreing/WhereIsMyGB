"""Allocation estimates and size formatting (DESIGN §4.4). Pure functions, no I/O."""

from __future__ import annotations

from storage_advisor.core.models import FsType

__all__ = ["NTFS_RESIDENT_MAX", "estimate_alloc", "format_size"]

#: Files up to this size are assumed MFT-resident on NTFS (alloc 0). This is a deliberately
#: conservative approximation: the real limit depends on the MFT record and name lengths.
NTFS_RESIDENT_MAX = 512


def _round_up(value: int, unit: int) -> int:
    return -(-value // unit) * unit


def estimate_alloc(size: int, cluster_size: int, fs_type: FsType) -> int:
    """Estimate on-disk allocation of a regular (non-compressed, non-sparse) file.

    * NTFS: 0 if ``size <= NTFS_RESIDENT_MAX`` else ``ceil(size/cluster)*cluster``.
    * ReFS: ``ceil(max(size, 1)/cluster)*cluster``.
    * Others: ``ceil(size/cluster)*cluster`` (0 for empty files).
    * ``cluster_size <= 0`` (unknown): returns ``size``.

    Compressed, sparse and WOF/dedup files must use ``GetCompressedFileSizeW`` instead.
    """
    if size < 0:
        raise ValueError("size must be >= 0")
    if cluster_size <= 0:
        return size
    if fs_type is FsType.REFS:
        return _round_up(max(size, 1), cluster_size)
    if fs_type is FsType.NTFS and size <= NTFS_RESIDENT_MAX:
        return 0
    return _round_up(size, cluster_size)


_UNITS = ("B", "KB", "MB", "GB", "TB", "PB")


def format_size(n: int) -> str:
    """Format bytes with 1024-based units labelled like Explorer ("KB", "MB", "GB", ...).

    ``0`` -> ``"0 B"``, ``1023`` -> ``"1023 B"``, ``1536`` -> ``"1.5 KB"``,
    ``10 * 1024**3`` -> ``"10.0 GB"``. Negative values keep their sign.
    """
    sign = "-" if n < 0 else ""
    value = float(abs(n))
    if value < 1024:
        return f"{sign}{int(value)} B"
    unit = 0
    while value >= 1024 and unit < len(_UNITS) - 1:
        value /= 1024
        unit += 1
    return f"{sign}{value:.1f} {_UNITS[unit]}"
