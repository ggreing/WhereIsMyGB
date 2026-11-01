"""Canonical path identity: the single normalization used by every layer (DESIGN §4.3).

This module is a documented stub. Nothing here is implemented yet.
"""

from __future__ import annotations

from pathlib import Path

__all__ = ["canonical", "path_key"]


def canonical(p: str | Path) -> str:
    r"""Return the canonical on-disk form of ``p``.

    Planned behaviour (DESIGN §4.3):

    1. Open ``p`` with ``CreateFileW(FILE_READ_ATTRIBUTES, share=R|W|D,
       FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT)``.
    2. Normalize with ``GetFinalPathNameByHandleW(FILE_NAME_NORMALIZED | VOLUME_NAME_DOS)``.
    3. Strip ``\\?\`` and turn ``\\?\UNC\`` into ``\\``.

    The result has on-disk casing, long names, and SUBST / mapped drives resolved.
    Paths that do not exist are resolved up to their longest existing prefix.

    Raises:
        NotImplementedError: always, until the M0 spikes settle the design.
    """
    # TODO(DESIGN §4.3): implement with ctypes (CreateFileW + GetFinalPathNameByHandleW),
    # plus golden tests: mixed-case roots, 8.3 %TEMP%, SUBST, Korean user names.
    raise NotImplementedError("canonical() is not implemented yet; see DESIGN §4.3")


def path_key(p: str | Path) -> str:
    """Return the comparison key ``canonical(p).casefold()``.

    Keys must only be compared segment by segment (``Temp2`` never matches ``Temp``).

    Raises:
        NotImplementedError: always, until :func:`canonical` exists.
    """
    # TODO(DESIGN §4.3): return canonical(p).casefold() once canonical() is implemented.
    raise NotImplementedError("path_key() is not implemented yet; see DESIGN §4.3")
