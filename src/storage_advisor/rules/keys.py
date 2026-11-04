r"""Pure helpers on path keys for the judgement layer (DESIGN §4.3, §6).

Path keys come from ``core.paths.key_from_canonical`` (scan.db) or from :func:`string_key`
(known folders, environment values, templates). Everything here is string work: no file
system call is ever made, which is what lets the rule engine compare against folders such
as OneDrive without touching them.

Windows keys use ``\`` and keep the trailing separator only on drive roots (``c:\``);
POSIX keys use ``/``.
"""

from __future__ import annotations

import ntpath
import posixpath
import sys
from collections.abc import Iterator

from storage_advisor.core import paths

__all__ = [
    "SEP",
    "ancestor_keys",
    "depth",
    "fold",
    "is_drive_root_key",
    "is_strict_ancestor",
    "join_key",
    "parent_key",
    "split_key",
    "string_key",
]

_IS_WINDOWS = sys.platform == "win32"
SEP = "\\" if _IS_WINDOWS else "/"


def fold(text: str) -> str:
    """Fold one name or path the way ``scan.db`` keys are folded."""
    return paths.key_from_canonical(text)


def split_key(key: str) -> tuple[str, ...]:
    r"""Segments of a key: ``c:\a\b`` -> ``("c:", "a", "b")``; ``c:\`` -> ``("c:",)``;
    POSIX ``/a/b`` -> ``("", "a", "b")``, ``/`` -> ``("",)``."""
    if _IS_WINDOWS:
        key = key.replace("/", "\\")
        stripped = key.rstrip("\\")
        return tuple(stripped.split("\\")) if stripped else ("",)
    stripped = key.rstrip("/")
    return tuple(stripped.split("/")) if stripped else ("",)


def join_key(segments: tuple[str, ...] | list[str]) -> str:
    """Inverse of :func:`split_key`."""
    if not segments:
        return ""
    if len(segments) == 1:
        return segments[0] + SEP
    return SEP.join(segments)


def depth(key: str) -> int:
    r"""Segments below the drive (POSIX: below ``/``): ``c:\`` -> 0, ``c:\a\b`` -> 2."""
    return len(split_key(key)) - 1


def is_drive_root_key(key: str) -> bool:
    """True for ``c:\\`` style keys (POSIX: ``/``)."""
    return depth(key) == 0 and bool(key)


def parent_key(key: str) -> str | None:
    """The parent key, or None for a drive root."""
    segs = split_key(key)
    if len(segs) <= 1:
        return None
    return join_key(segs[:-1])


def ancestor_keys(key: str) -> Iterator[str]:
    """Every proper ancestor of ``key``, nearest first (ends with the drive root)."""
    segs = split_key(key)
    for n in range(len(segs) - 1, 0, -1):
        yield join_key(segs[:n])


def is_strict_ancestor(a_key: str, b_key: str) -> bool:
    """``a_key`` is a proper ancestor of ``b_key`` (segment-wise)."""
    return a_key != b_key and paths.is_same_or_ancestor(a_key, b_key)


def string_key(path: str) -> str | None:
    r"""Key of an absolute local path given as text, without touching the file system.

    ``ntpath.normpath`` (POSIX: ``posixpath.normpath``), trailing separators dropped except
    on drive roots, then folded. Returns None for blank, relative, drive-relative, UNC and
    device paths (``\\server\share``, ``\\?\...``, ``\\.\...``) and for text that still
    holds an unexpanded ``%VAR%``.
    """
    text = path.strip()
    if not text or "%" in text:
        return None
    if _IS_WINDOWS:
        t = text.replace("/", "\\")
        if t.startswith("\\\\"):
            return None
        if len(t) < 3 or not t[0].isalpha() or t[1] != ":" or t[2] != "\\":
            return None
        norm = ntpath.normpath(t)
        if len(norm) == 2:
            norm += "\\"
        if len(norm) > 3:
            norm = norm.rstrip("\\")
        return fold(norm[0].upper() + norm[1:])
    if not text.startswith("/"):
        return None
    norm = posixpath.normpath(text)
    if norm.startswith("//"):
        norm = "/" + norm.lstrip("/")
    return fold(norm)
