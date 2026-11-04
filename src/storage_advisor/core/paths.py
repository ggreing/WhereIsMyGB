r"""Canonical path identity: the single normalization used by every layer (DESIGN §4.3).

Owner: platform agent.

Terminology:

* *canonical path*: on-disk casing, long names, SUBST/mapped drives resolved, no ``\\?\``
  prefix, ``\\?\UNC\`` rewritten to ``\\``. Drive roots keep their trailing separator
  (``C:\``); every other canonical path has none.
* *path key*: :func:`key_from_canonical` of a canonical path. Compare keys only with
  :func:`is_same_or_ancestor` (segment-wise), never with ``str.startswith``.

All functions accept ``str`` or ``os.PathLike[str]`` where a path is taken. On non-Windows
platforms they must work with POSIX semantics (see each docstring).

The pure string helpers exist in a Windows and a POSIX variant (``_win_*``/``_posix_*``)
so that both can be unit tested on any OS; the public functions dispatch on
``sys.platform``.
"""

from __future__ import annotations

import errno
import ntpath
import os
import posixpath
import sys

from storage_advisor.core.attrs import is_cloud_placeholder

__all__ = [
    "StrPath",
    "canonical",
    "display_name",
    "expand_long_name",
    "from_extended",
    "is_same_or_ancestor",
    "is_storable",
    "is_unc",
    "join",
    "key_from_canonical",
    "path_key",
    "to_extended",
]

type StrPath = str | os.PathLike[str]

_EXT_PREFIX = "\\\\?\\"
_EXT_UNC_PREFIX = "\\\\?\\UNC\\"
_DEVICE_PREFIX = "\\\\.\\"
_DEVICE_UNC_PREFIX = "\\\\.\\UNC\\"


# --- pure helpers: Windows variants ------------------------------------------------------------


def _win_is_unc(p: str) -> bool:
    t = p.replace("/", "\\")
    head = t[: len(_EXT_UNC_PREFIX)].casefold()
    if head in (_EXT_UNC_PREFIX.casefold(), _DEVICE_UNC_PREFIX.casefold()):
        return True
    if t.startswith((_EXT_PREFIX, _DEVICE_PREFIX)):
        return False
    return len(t) > 2 and t.startswith("\\\\") and t[2] != "\\"


def _win_from_extended(p: str) -> str:
    if p[: len(_EXT_UNC_PREFIX)].casefold() == _EXT_UNC_PREFIX.casefold():
        return "\\\\" + p[len(_EXT_UNC_PREFIX) :]
    if p.startswith(_EXT_PREFIX):
        return p[len(_EXT_PREFIX) :]
    return p


def _win_to_extended(p: str) -> str:
    if p.startswith((_EXT_PREFIX, _DEVICE_PREFIX)):
        return p
    t = p.replace("/", "\\")
    if len(t) > 2 and t.startswith("\\\\") and t[2] != "\\":
        return _EXT_UNC_PREFIX + t[2:]
    if len(t) >= 3 and t[0].isalpha() and t[1] == ":" and t[2] == "\\":
        return _EXT_PREFIX + t
    raise ValueError(f"not an absolute path: {p!r}")


def _win_join(parent: str, name: str) -> str:
    if not parent:
        return name
    if parent.endswith(("\\", "/")):
        return parent + name
    return parent + "\\" + name


def _is_drive_root(p: str) -> bool:
    return len(p) == 3 and p[0].isalpha() and p[1] == ":" and p[2] in "\\/"


def _win_strip_trailing(p: str) -> str:
    """Drop trailing separators except on drive roots (``C:\\``)."""
    if _is_drive_root(p):
        return p[:2] + "\\"
    stripped = p.rstrip("\\/")
    if len(stripped) == 2 and stripped[1] == ":":
        return stripped + "\\"
    return stripped or p


def _segments(key: str, sep: str) -> list[str]:
    stripped = key.rstrip(sep)
    if not stripped:
        return [""]  # the root itself ("/" or "\")
    return stripped.split(sep)


def _win_is_same_or_ancestor(a_key: str, b_key: str) -> bool:
    if not a_key or not b_key:
        return False
    a = _segments(a_key.replace("/", "\\"), "\\")
    b = _segments(b_key.replace("/", "\\"), "\\")
    return len(a) <= len(b) and b[: len(a)] == a


# --- pure helpers: POSIX variants --------------------------------------------------------------


def _posix_join(parent: str, name: str) -> str:
    if not parent:
        return name
    if parent.endswith("/"):
        return parent + name
    return parent + "/" + name


def _posix_is_same_or_ancestor(a_key: str, b_key: str) -> bool:
    if not a_key or not b_key:
        return False
    a = _segments(a_key, "/")
    b = _segments(b_key, "/")
    return len(a) <= len(b) and b[: len(a)] == a


def _posix_to_extended(p: str) -> str:
    if not p.startswith("/"):
        raise ValueError(f"not an absolute path: {p!r}")
    return p


def _posix_canonical(s: str) -> str:
    full = posixpath.abspath(s)
    parent, name = posixpath.split(full)
    if not name:
        return full  # "/"
    return posixpath.join(posixpath.realpath(parent), name)


# --- Windows filesystem helpers ----------------------------------------------------------------

if sys.platform == "win32":
    from storage_advisor.platform import _win32 as _w

    def _win_canonical(s: str) -> str:
        if s.startswith(_DEVICE_PREFIX):
            raise OSError(errno.EINVAL, "device paths cannot be canonicalized", s)
        full = ntpath.abspath(_win_from_extended(s))
        tail: list[str] = []
        cur = full
        first_error: OSError | None = None
        while True:
            name = ntpath.basename(cur)
            probed = _w.probe_attributes(cur)
            if probed is not None and is_cloud_placeholder(probed[0]):
                # Never open a placeholder: take its on-disk name from the parent listing
                # and canonicalize the parent instead.
                found = _w.find_entry(cur)
                if found is not None and found[0]:
                    name = found[0]
            else:
                try:
                    handle = _w.open_meta(cur)
                except OSError as exc:
                    first_error = first_error or exc
                else:
                    try:
                        raw = _w.final_path(handle)
                    except OSError as exc:
                        first_error = first_error or exc
                    else:
                        break
                    finally:
                        _w.close(handle)
            parent = ntpath.dirname(cur)
            if parent == cur or not name:
                raise first_error or OSError(errno.ENOENT, "path cannot be opened", s)
            tail.append(name)
            cur = parent
        result = _win_from_extended(raw)
        for part in reversed(tail):
            result = _win_join(result, part)
        return _win_strip_trailing(result)

    def _win_expand_long_name(s: str) -> str:
        if not s or s.startswith(_DEVICE_PREFIX):
            return s
        was_extended = s.startswith(_EXT_PREFIX)
        absolute = was_extended or ntpath.isabs(s)
        cur = _w.api_path(s) if absolute else s
        tail: list[str] = []
        while True:
            try:
                out = _w.long_path_name(cur)
                break
            except OSError:
                parent = ntpath.dirname(cur)
                name = ntpath.basename(cur)
                if not parent or parent == cur or not name:
                    return s
                tail.append(name)
                cur = parent
        for part in reversed(tail):
            out = _win_join(out, part)
        return out if was_extended else _win_from_extended(out)


# --- public API --------------------------------------------------------------------------------


def canonical(p: StrPath) -> str:
    r"""Return the canonical on-disk form of ``p``.

    Windows (DESIGN §4.3):

    1. Open ``p`` with ``CreateFileW(FILE_READ_ATTRIBUTES, share=R|W|D,
       FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT)``. A reparse point is
       therefore NOT followed: a junction canonicalizes to the junction's own path.
       (Junctions in *intermediate* components are traversed by the open, so a path
       *below* a junction canonicalizes to the target side.)
    2. ``GetFinalPathNameByHandleW(FILE_NAME_NORMALIZED | VOLUME_NAME_DOS)``.
    3. Strip ``\\?\``; turn ``\\?\UNC\`` into ``\\``.

    If ``p`` does not exist, canonicalize its longest existing prefix and append the
    remaining segments unchanged. Relative paths are made absolute against the current
    directory first. Cloud placeholders (recall/offline attributes) are never opened: their
    on-disk name is read from the parent's directory listing and the parent is
    canonicalized instead. The scanner calls this once, on the root.

    POSIX: ``os.path.realpath`` of the parent joined with the final name (the final
    component is not followed, matching OPEN_REPARSE_POINT).

    Raises:
        OSError: if no prefix of ``p`` can be opened.
    """
    s = os.fspath(p)
    if sys.platform == "win32":
        return _win_canonical(s)
    else:
        return _posix_canonical(s)


def is_storable(s: str) -> bool:
    """Return True if ``s`` is valid Unicode text (no lone UTF-16 surrogate). Pure.

    NTFS allows names that are not valid UTF-16, and ``os.scandir`` returns them with lone
    surrogates (POSIX: undecodable bytes become ``surrogateescape`` characters). SQLite,
    JSON output and UTF-8 terminals all reject such text, so the scanner never stores it.
    """
    if s.isascii():
        return True
    try:
        s.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def display_name(s: str) -> str:
    """Replace every lone surrogate in ``s`` with ``U+FFFD`` followed by its hex code
    (``"a\\ud800"`` -> ``"a\\ufffdD800"``): stable, storable and visibly not the real name.
    Pure; storable text is returned unchanged.
    """
    if is_storable(s):
        return s
    return "".join(f"�{ord(ch):04X}" if 0xD800 <= ord(ch) <= 0xDFFF else ch for ch in s)


def _simple_fold(c: str) -> str:
    """Length-preserving, per-character case fold that approximates the NTFS upcase table.

    ``str.casefold`` applies *full* Unicode folding (``"ß"`` -> ``"ss"``, ``"ﬁ"`` -> ``"fi"``),
    but NTFS compares names with a simple 1:1 upcase table, so ``Straße`` and ``Strasse``
    are different names that may sit in the same folder. Here every character maps to
    exactly one character, and two characters share a key character only when their simple
    upper cases are equal (which is how NTFS compares them):

    * the simple upper case ``U`` of the character is not a single character (``"ß"``):
      the character is kept;
    * ``U`` lowercases to one character that uppercases back to ``U`` (``"Ä"``/``"ä"``,
      ASCII): that lower case, so keys keep their familiar ``c:\\users\\äbc`` look;
    * otherwise (``"ẞ"``, the Kelvin sign): ``U`` itself, so it never merges with a
      different lower case (``"ß"``, ``"k"``).
    """
    if c.isascii():
        return c.lower()
    return "".join(_fold_char(ch) for ch in c)


def _fold_char(ch: str) -> str:
    if ch.isascii():
        return ch.lower()
    up = ch.upper()
    if len(up) != 1:
        return ch
    low = up.lower()
    if len(low) == 1 and low.upper() == up:
        return low
    return up


def key_from_canonical(c: str) -> str:
    """Return the path key of an already-canonical path, without touching the filesystem.

    Windows and macOS: a simple per-character fold (:func:`_simple_fold`) that, unlike
    ``str.casefold``, never merges two names NTFS keeps apart (``ß``/``ss``, ``ﬁ``/``fi``).
    Linux: ``c`` unchanged (case-sensitive file systems; folding would make
    ``UNIQUE(scan_id, path_key)`` collide). The scanner uses this for every entry instead of
    :func:`path_key`; it still guards against sibling keys that collide (per-directory
    case-sensitive folders).
    """
    if sys.platform == "win32" or sys.platform == "darwin":
        return _simple_fold(c)
    else:
        return c


def path_key(p: StrPath) -> str:
    """Return ``key_from_canonical(canonical(p))``.

    Raises:
        OSError: as :func:`canonical`.
    """
    return key_from_canonical(canonical(p))


def is_same_or_ancestor(a_key: str, b_key: str) -> bool:
    r"""Return True if ``a_key`` equals ``b_key`` or is an ancestor of it, segment-wise.

    Pure string logic on path keys (no filesystem access). Trailing separators are ignored
    except for drive roots. Examples (Windows keys): ``c:\temp`` vs ``c:\temp\x`` -> True;
    ``c:\temp`` vs ``c:\temp2`` -> False; ``c:\`` vs ``c:\anything`` -> True;
    ``c:\a`` vs ``d:\a`` -> False. Both ``\`` and ``/`` are accepted as separators on
    Windows; only ``/`` on POSIX. An empty key is never an ancestor or descendant.
    """
    if sys.platform == "win32":
        return _win_is_same_or_ancestor(a_key, b_key)
    else:
        return _posix_is_same_or_ancestor(a_key, b_key)


def join(parent: str, name: str) -> str:
    r"""Join a canonical parent path and one entry name without normalizing anything.

    ``join("C:\\", "Users")`` -> ``C:\Users``; ``join("C:\\Users", "a")`` -> ``C:\Users\a``;
    ``join("\\\\srv\\share", "x")`` -> ``\\srv\share\x``. POSIX: ``/`` separator. Pure.
    """
    if sys.platform == "win32":
        return _win_join(parent, name)
    else:
        return _posix_join(parent, name)


def is_unc(p: StrPath) -> bool:
    r"""Return True for UNC paths: ``\\server\share``, ``\\?\UNC\...``, ``\\.\UNC\...`` and
    ``//server/share``.

    ``\\?\C:\...`` and other ``\\.\`` device paths return False (device paths are rejected
    by callers separately). Pure. Always False on POSIX.
    """
    if sys.platform == "win32":
        return _win_is_unc(os.fspath(p))
    else:
        return False


def to_extended(p: str) -> str:
    r"""Return the ``\\?\`` form of an absolute canonical path, for walking long paths.

    ``C:\a`` -> ``\\?\C:\a``; ``\\srv\share\a`` -> ``\\?\UNC\srv\share\a``; already
    extended paths (and ``\\.\`` device paths) are returned unchanged. ``/`` is turned into
    ``\`` because the ``\\?\`` namespace does no normalization; ``.``/``..`` are not
    resolved (pass canonical paths). Never pass the result to shell APIs (IShellItem
    rejects it). Pure. On POSIX returns ``p`` unchanged.

    Raises:
        ValueError: if ``p`` is not absolute (also on POSIX).
    """
    if sys.platform == "win32":
        return _win_to_extended(p)
    else:
        return _posix_to_extended(p)


def from_extended(p: str) -> str:
    r"""Inverse of :func:`to_extended`: strip ``\\?\``; ``\\?\UNC\`` becomes ``\\``. Pure.

    Paths without the prefix are returned unchanged. On POSIX returns ``p`` unchanged.
    """
    if sys.platform == "win32":
        return _win_from_extended(p)
    else:
        return p


def expand_long_name(p: StrPath) -> str:
    r"""Expand 8.3 short names with ``GetLongPathNameW`` (e.g. ``C:\Users\USER~1\...``).

    If ``p`` does not fully exist, expand the longest existing prefix and append the rest
    unchanged. Does not resolve links. Absolute input is made absolute/normalized
    (``GetFullPathNameW``) and long-path safe; ``\\?\`` input keeps its prefix. Returns
    the input unchanged when nothing can be expanded. POSIX: returns ``os.fspath(p)``.
    """
    s = os.fspath(p)
    if sys.platform == "win32":
        return _win_expand_long_name(s)
    else:
        return s
