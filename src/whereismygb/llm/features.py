r"""Feature records for the advisory labeller (DESIGN §8.1, §8.2).

**Candidates** (:func:`select_candidates`): space-view items the rules do not explain
(``subcategory_source == "none"``) of at least ``LIST_MIN_BYTES`` (100 MiB), never a
structural / protected item and never a DANGER item, largest first, at most ``cap``
(local 20, cloud 200, DESIGN §8.1); the rest are counted as skipped by the cap.

**Features** (:func:`build_features`): one compact record per candidate, read from a
read-only scan.db connection: the path, the exact size and file count, the depth below the
drive, the top-5 extensions by allocated share, the age of the newest change relative to
the scan, markers (git repository, project manifests, Python venv, ``CACHEDIR.TAG``,
uninstallers, game files, sync clients; the same marker names the rule layer uses where
it has them), whether any ``.exe`` is inside, up to 8 sample child names and the
sync-root flag. Exact numbers go into the prompt; :meth:`Features.bucketed` (with the
masked text actually sent) goes into the cache key, so a rescan that changes a size by a
few megabytes still hits the cache.

**Names are data** (DESIGN §8.2): :func:`display_name` strips control / bidi characters
and truncates to 64 characters; :func:`suspicious_name` spots names that contain a label
string or instruction-like text. Such an item is never sent: it is labelled ``unknown``
locally (``Features.forced_unknown``). The check covers the item's path segments, its
sample children **and every extension of** ``ext_top`` (an extension is the text after
the last dot of any file deep inside the folder, so it is a name too). Extensions are
sent through the masker as well (``Masker.ext``).
"""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from whereismygb.core.models import DirFlags, FindingSource, ScanRow, ext_of
from whereismygb.llm import contract
from whereismygb.rules import keys
from whereismygb.rules.structural import SYNC_MARKER_NAMES
from whereismygb.rules.tree import CACHEDIR_TAG_NAME
from whereismygb.session.explain import Grade
from whereismygb.session.space import LIST_MIN_BYTES, SpaceItem
from whereismygb.store import queries

__all__ = [
    "CLOUD_CAP",
    "LOCAL_CAP",
    "NAME_MAX",
    "Features",
    "age_bucket",
    "build_features",
    "display_name",
    "files_bucket",
    "is_candidate",
    "select_candidates",
    "size_bucket",
    "suspicious_name",
]

#: Candidates per run (DESIGN §8.1).
LOCAL_CAP = 20
CLOUD_CAP = 200
#: Longest name sent (characters).
NAME_MAX = 64
_SAMPLE_CHILDREN = 8
_TOP_EXTS = 5
_DAY_S = 86_400
_MIB = 1024 * 1024
_GIB = 1024 * _MIB

#: Extensions of documents, photos and media: the "user content" signal of DESIGN §8.3.
USER_CONTENT_EXTS: frozenset[str] = frozenset(
    {
        *("pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "hwp", "hwpx", "odt", "txt"),
        *("jpg", "jpeg", "png", "heic", "heif", "gif", "bmp", "tif", "tiff", "webp"),
        *("raw", "cr2", "cr3", "nef", "arw", "dng", "orf", "rw2", "psd"),
        *("mp4", "mov", "mkv", "avi", "wmv", "m4v", "webm", "mts", "m2ts", "3gp"),
        *("mp3", "flac", "wav", "m4a", "aac", "ogg", "wma"),
    }
)
#: Share of the allocated bytes above which documents / photos / media are a strong signal.
USER_CONTENT_SHARE = 0.6

#: Folded child names -> marker. CACHEDIR.TAG and the sync-client names are the rule
#: layer's own constants.
_MARKER_NAMES: dict[str, str] = {
    ".git": "git_repo",
    **dict.fromkeys(
        (
            "package.json",
            "pyproject.toml",
            "setup.py",
            "requirements.txt",
            "cargo.toml",
            "go.mod",
            "pom.xml",
            "build.gradle",
            "build.gradle.kts",
            "cmakelists.txt",
            "makefile",
            "composer.json",
        ),
        "project_manifest",
    ),
    "pyvenv.cfg": "python_venv",
    "node_modules": "node_modules",
    CACHEDIR_TAG_NAME: "cachedir_tag",
    **dict.fromkeys(("unins000.exe", "uninstall.exe", "uninst.exe"), "uninstaller"),
    **dict.fromkeys(("steam_appid.txt", "steamapps"), "game_files"),
    **dict.fromkeys(SYNC_MARKER_NAMES, "sync_client"),
}
_MARKER_SUFFIXES: dict[str, str] = {".sln": "project_manifest", ".csproj": "project_manifest"}

# --- names --------------------------------------------------------------------------------


def display_name(name: str) -> str:
    """``name`` as data: control, format (bidi) and other non-printing characters removed,
    at most :data:`NAME_MAX` characters."""
    kept = "".join(ch for ch in name if unicodedata.category(ch)[0] != "C" or ch in (" ",)).strip()
    return kept[:NAME_MAX]


_INJECTION = re.compile(
    r"ignore\s+(all|any|the|previous|above|prior)|disregard|system\s*prompt|"
    r"you\s+(are|must|should)|instruction|assistant\s*:|user\s*:|"
    r"(respond|reply|answer|output)\s+(with|only)|set\s+(the\s+)?label|"
    r"classify\s+(this|it|as)|confidence|\{\s*\"|\"\s*:",
    re.IGNORECASE,
)
_LABEL_WORDS = tuple(contract.label_values())


def suspicious_name(name: str) -> bool:
    """A name that contains a label string (``regenerable_cache``...) or instruction-like
    text: the item is labelled ``unknown`` without asking the model (DESIGN §8.2)."""
    folded = name.casefold()
    if any(word in folded for word in _LABEL_WORDS if word != "unknown"):
        return True
    return _INJECTION.search(name) is not None


# --- buckets ------------------------------------------------------------------------------


def size_bucket(size: int) -> str:
    for bound, label in (
        (500 * _MIB, "<500MB"),
        (_GIB, "500MB-1GB"),
        (5 * _GIB, "1-5GB"),
        (20 * _GIB, "5-20GB"),
        (100 * _GIB, "20-100GB"),
    ):
        if size < bound:
            return label
    return ">100GB"


def files_bucket(files: int) -> str:
    for bound, label in (
        (10, "<10"),
        (100, "10-100"),
        (1_000, "100-1k"),
        (10_000, "1k-10k"),
        (100_000, "10k-100k"),
    ):
        if files < bound:
            return label
    return ">100k"


def age_bucket(days: int | None) -> str:
    if days is None:
        return "unknown"
    for bound, label in ((7, "<1w"), (31, "1w-1m"), (183, "1-6m"), (366, "6m-1y")):
        if days < bound:
            return label
    return ">1y"


def _share_bucket(share: float) -> int:
    """A share rounded to the nearest 10 percent (cache key only)."""
    return round(share * 10) * 10


# --- the record ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Features:
    """What the labeller knows about one candidate (see module docstring)."""

    item_id: str
    scan_uid: str
    kind: str
    """``"folder"`` or ``"file"``."""
    path: str
    """The canonical path (raw: masking happens when the prompt is rendered)."""
    size: int
    files: int
    depth: int
    ext_top: tuple[tuple[str, float], ...]
    """``(extension without the dot or "", share of allocated bytes)``, largest first."""
    newest_age_days: int | None
    markers: tuple[str, ...]
    has_exe: bool
    children: tuple[tuple[str, bool], ...]
    """``(raw name, is folder)``, at most 8, largest first."""
    sync_root: bool
    forced_unknown: bool = False
    """A name looked like an instruction or a label: never sent, labelled unknown."""

    @property
    def user_content(self) -> bool:
        """Strong user-content signal (DESIGN §8.3): documents / photos / media hold at
        least :data:`USER_CONTENT_SHARE` of the bytes and no marker is present."""
        if self.markers:
            return False
        share = sum(s for ext, s in self.ext_top if ext in USER_CONTENT_EXTS)
        return share >= USER_CONTENT_SHARE

    def bucketed(
        self,
        path_text: str,
        children_text: Sequence[str],
        ext_text: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """The cache-key form: the path, child names and extensions *as sent* (masked or
        raw) and buckets instead of exact numbers."""
        exts = list(ext_text) if ext_text is not None else [e for e, _ in self.ext_top]
        return {
            "kind": self.kind,
            "path": path_text,
            "size": size_bucket(self.size),
            "files": files_bucket(self.files),
            "depth": self.depth,
            "ext": [
                [ext, _share_bucket(share)]
                for ext, (_raw, share) in zip(exts, self.ext_top, strict=True)
            ],
            "age": age_bucket(self.newest_age_days),
            "markers": list(self.markers),
            "has_exe": self.has_exe,
            "children": list(children_text),
            "sync_root": self.sync_root,
        }


# --- candidates ---------------------------------------------------------------------------


def is_candidate(item: SpaceItem, *, min_bytes: int = LIST_MIN_BYTES) -> bool:
    """See module docstring."""
    return (
        item.subcategory_source == "none"
        and item.size >= min_bytes
        and item.grade is not Grade.DANGER
        and item.source not in (FindingSource.STRUCTURAL, FindingSource.PROTECTED)
    )


def select_candidates(
    items: Iterable[SpaceItem], cap: int, *, min_bytes: int = LIST_MIN_BYTES
) -> tuple[list[SpaceItem], int]:
    """``(the cap largest candidates, how many more the cap left out)``."""
    found = sorted(
        (i for i in items if is_candidate(i, min_bytes=min_bytes)),
        key=lambda i: (-i.size, i.id),
    )
    return found[:cap], max(0, len(found) - cap)


# --- building -----------------------------------------------------------------------------


def _markers(names: Iterable[tuple[str, bool]]) -> tuple[str, ...]:
    found: set[str] = set()
    for name, _is_dir in names:
        folded = keys.fold(name)
        marker = _MARKER_NAMES.get(folded)
        if marker is None:
            marker = next((m for s, m in _MARKER_SUFFIXES.items() if folded.endswith(s)), None)
        if marker is not None:
            found.add(marker)
    return tuple(sorted(found))


def _age_days(newest_ns: int | None, scan: ScanRow) -> int | None:
    if newest_ns is None or newest_ns <= 0:
        return None
    return max(0, (scan.started_at - newest_ns // 1_000_000_000) // _DAY_S)


def _forced(path: str, children: Iterable[tuple[str, bool]], exts: Iterable[str] = ()) -> bool:
    segments = [s for s in path.replace("/", "\\").split("\\") if s]
    return (
        any(suspicious_name(s) for s in segments[1:])
        or any(suspicious_name(n) for n, _ in children)
        or any(suspicious_name(e) for e in exts)
    )


def build_features(conn: sqlite3.Connection, scan: ScanRow, item: SpaceItem) -> Features | None:
    """The record of ``item`` (a candidate of ``scan``), or None when scan.db no longer has
    it."""
    depth = keys.depth(item.path_key)
    if item.target_kind == "dir":
        d = queries.find_dir(conn, scan.id, item.path_key)
        if d is None:
            return None
        exts, total = queries.subtree_ext_alloc(conn, d.id, limit=_TOP_EXTS)
        all_children = queries.child_names(conn, d.id)
        sample = tuple(
            (n, is_dir)
            for n, is_dir, _size in sorted(all_children, key=lambda c: (-c[2], c[0]))[
                :_SAMPLE_CHILDREN
            ]
        )
        children_for_markers = [(n, is_dir) for n, is_dir, _ in all_children]
        ext_top = tuple((e, (a / total) if total else 0.0) for e, a in exts)
        return Features(
            item_id=item.id,
            scan_uid=scan.scan_uid,
            kind="folder",
            path=item.path,
            size=item.size,
            files=d.files,
            depth=depth,
            ext_top=ext_top,
            newest_age_days=_age_days(d.newest_mtime_ns, scan),
            markers=_markers(children_for_markers),
            has_exe=queries.subtree_has_ext(conn, d.id, "exe"),
            children=sample,
            sync_root=bool(d.flags & DirFlags.SYNC_ROOT),
            forced_unknown=_forced(item.path, children_for_markers, (e for e, _ in ext_top)),
        )
    parent = keys.parent_key(item.path_key)
    pd = queries.find_dir(conn, scan.id, parent) if parent else None
    name = item.path.replace("/", "\\").rsplit("\\", 1)[-1]
    f = queries.file_by_name(conn, pd.id, name) if pd is not None else None
    ext = ext_of(name) or ""
    return Features(
        item_id=item.id,
        scan_uid=scan.scan_uid,
        kind="file",
        path=item.path,
        size=item.size,
        files=1,
        depth=depth,
        ext_top=((ext, 1.0),),
        newest_age_days=_age_days(f.mtime_ns if f is not None else None, scan),
        markers=(),
        has_exe=ext == "exe",
        children=(),
        sync_root=bool(pd is not None and pd.flags & DirFlags.SYNC_ROOT),
        forced_unknown=_forced(item.path, ()),
    )
