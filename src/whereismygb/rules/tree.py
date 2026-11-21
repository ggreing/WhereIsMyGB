r"""In-memory view of one scan's tree for the judgement layer (DESIGN §6.1).

The judge (``rules.engine.judge``) is pure over a :class:`TreeView`; only the loaders in
this module touch scan.db or the file system:

* :func:`load_dirs`: every ``dir`` row of the scan (aggregates included).
* :func:`load_files`: only the ``file`` rows the rules and protection layers can look at
  (:class:`FileInterest`): files with a listed extension or name (markers, protected
  extensions such as ``vhdx``) and all direct files of a few folders (``contents`` roots,
  ``file_pattern`` folders). A profile scan has millions of files, almost none relevant.
* :func:`read_cachedir_tags`: reads the first 43 bytes of ``CACHEDIR.TAG`` files (DESIGN
  §6.3 rule 6). Cloud placeholders, hydrated sync files, link/reparse files, files inside
  cloud sync folders and unstorable names are never opened.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from whereismygb.core import paths
from whereismygb.core.models import DirFlags, FileFlags
from whereismygb.rules import keys

__all__ = [
    "CACHEDIR_TAG_NAME",
    "CACHEDIR_TAG_SIGNATURE",
    "DirNode",
    "FileInterest",
    "FileNode",
    "TreeView",
    "load_dirs",
    "load_files",
    "read_cachedir_tags",
    "read_head",
]

#: Folded like scan.db name keys (case-sensitive on Linux, where the spec name is exact).
CACHEDIR_TAG_NAME = paths.key_from_canonical("CACHEDIR.TAG")
CACHEDIR_TAG_SIGNATURE = b"Signature: 8a477f597d28d172789f06886806bc55"

_NO_OPEN_FILE = int(
    FileFlags.CLOUD
    | FileFlags.CLOUD_TAGGED
    | FileFlags.REPARSE
    | FileFlags.REPARSE_NONLINK
    | FileFlags.NAME_LOSSY
)
_NO_OPEN_DIR = int(DirFlags.CLOUD | DirFlags.CLOUD_TAGGED | DirFlags.REPARSE | DirFlags.NAME_LOSSY)


@dataclass(slots=True)
class DirNode:
    id: int
    parent_id: int | None
    path: str
    key: str
    name: str
    """Folded last path segment (the drive itself for a drive root)."""
    flags: int
    mtime_ns: int | None
    files: int = 0
    logical: int = 0
    alloc: int = 0
    shared: int = 0
    newest_mtime_ns: int | None = None
    own_files_newest_ns: int | None = None
    """MAX(mtime) of the folder's direct files; only loaded for project folders."""
    children: list[int] = field(default_factory=list)
    file_ids: list[int] = field(default_factory=list)
    """Loaded direct files (a subset unless ``files_complete``)."""
    files_complete: bool = False

    @property
    def exclusive_alloc(self) -> int:
        return max(0, self.alloc - self.shared)


@dataclass(slots=True)
class FileNode:
    id: int
    dir_id: int
    name: str
    """On-disk name (display)."""
    name_key: str
    """Folded name."""
    ext: str | None
    size: int
    alloc: int
    mtime_ns: int | None
    flags: int


@dataclass(frozen=True, slots=True)
class FileInterest:
    names: frozenset[str] = frozenset()
    """Folded file names to load anywhere (ASCII)."""
    exts: frozenset[str] = frozenset()
    """Casefolded extensions to load anywhere."""
    name_globs: frozenset[str] = frozenset()
    """Folded ASCII name globs (``*``/``?`` only) to load anywhere."""
    dir_ids: frozenset[int] = frozenset()
    """Folders whose direct files are all loaded."""
    newest_dir_ids: frozenset[int] = frozenset()
    """Folders whose ``own_files_newest_ns`` is computed."""


class TreeView:
    """Dirs and the loaded files of one scan. Dir ids grow from parent to child."""

    def __init__(self, scan_id: int = 0) -> None:
        self.scan_id = scan_id
        self.dirs: dict[int, DirNode] = {}
        self.files: dict[int, FileNode] = {}
        self.by_key: dict[str, int] = {}
        self.root_id: int | None = None
        self.cachedir_tags: set[int] = set()
        """Dir ids holding a ``CACHEDIR.TAG`` with the exact signature."""
        self._names: dict[int, dict[str, int]] | None = None

    # --- building ----------------------------------------------------------------------------

    def add_dir(self, node: DirNode) -> DirNode:
        self.dirs[node.id] = node
        self.by_key[node.key] = node.id
        parent = None if node.parent_id is None else self.dirs.get(node.parent_id)
        if parent is not None:
            parent.children.append(node.id)
        elif self.root_id is None:
            self.root_id = node.id
        self._names = None
        return node

    def add_file(self, node: FileNode) -> FileNode:
        if node.id in self.files:
            return self.files[node.id]
        self.files[node.id] = node
        parent = self.dirs.get(node.dir_id)
        if parent is not None:
            parent.file_ids.append(node.id)
        return node

    # --- lookups -----------------------------------------------------------------------------

    def ordered(self) -> list[DirNode]:
        """Dirs in ascending id order (every parent before its children)."""
        return [self.dirs[i] for i in sorted(self.dirs)]

    def child_by_name(self, dir_id: int, name_key: str) -> DirNode | None:
        if self._names is None:
            self._names = {}
            for d in self.dirs.values():
                if d.parent_id is not None and d.parent_id in self.dirs:
                    self._names.setdefault(d.parent_id, {})[d.name] = d.id
        cid = self._names.get(dir_id, {}).get(name_key)
        return None if cid is None else self.dirs[cid]

    def children(self, dir_id: int) -> list[DirNode]:
        return [self.dirs[c] for c in self.dirs[dir_id].children]

    def dir_files(self, dir_id: int) -> list[FileNode]:
        return [self.files[f] for f in self.dirs[dir_id].file_ids]

    def parent(self, node: DirNode) -> DirNode | None:
        return None if node.parent_id is None else self.dirs.get(node.parent_id)

    def ancestors(self, node: DirNode) -> Iterable[DirNode]:
        """Proper ancestors inside the tree, nearest first."""
        cur = self.parent(node)
        while cur is not None:
            yield cur
            cur = self.parent(cur)

    def file_path(self, f: FileNode) -> str:
        return paths.join(self.dirs[f.dir_id].path, f.name)

    def has_entry(self, dir_id: int, name_key: str) -> bool:
        """A loaded file or a child folder named ``name_key`` exists in ``dir_id``."""
        if self.child_by_name(dir_id, name_key) is not None:
            return True
        return any(self.files[f].name_key == name_key for f in self.dirs[dir_id].file_ids)

    def has_ext(self, dir_id: int, ext: str) -> bool:
        return any(self.files[f].ext == ext for f in self.dirs[dir_id].file_ids)


def _name_of(key: str) -> str:
    segs = keys.split_key(key)
    return segs[-1]


# --- loaders (scan.db / file system) ------------------------------------------------------------


def load_dirs(conn: sqlite3.Connection, scan_id: int) -> TreeView:
    """Load every dir of ``scan_id`` (aggregates must be computed already)."""
    tree = TreeView(scan_id)
    for row in conn.execute(
        "SELECT id, parent_id, path, path_key, flags, mtime_ns, agg_files, agg_logical, "
        "agg_alloc, agg_shared_alloc, agg_newest_mtime_ns FROM dir WHERE scan_id = ? ORDER BY id",
        (scan_id,),
    ):
        key = str(row[3])
        tree.add_dir(
            DirNode(
                id=int(row[0]),
                parent_id=None if row[1] is None else int(row[1]),
                path=str(row[2]),
                key=key,
                name=_name_of(key),
                flags=int(row[4]),
                mtime_ns=None if row[5] is None else int(row[5]),
                files=int(row[6] or 0),
                logical=int(row[7] or 0),
                alloc=int(row[8] or 0),
                shared=int(row[9] or 0),
                newest_mtime_ns=None if row[10] is None else int(row[10]),
            )
        )
    return tree


_FILE_COLS = "id, dir_id, name, ext, size, alloc_est, mtime_ns, flags"


def _add_file_row(tree: TreeView, row: Any) -> None:
    name = str(row[2])
    tree.add_file(
        FileNode(
            id=int(row[0]),
            dir_id=int(row[1]),
            name=name,
            name_key=keys.fold(name),
            ext=None if row[3] is None else str(row[3]),
            size=int(row[4]),
            alloc=int(row[5]),
            mtime_ns=None if row[6] is None else int(row[6]),
            flags=int(row[7]),
        )
    )


def load_files(conn: sqlite3.Connection, tree: TreeView, interest: FileInterest) -> None:
    """Load the files ``interest`` asks for into ``tree`` (idempotent)."""
    if not tree.dirs:
        return
    lo, hi = min(tree.dirs), max(tree.dirs)
    names = sorted(interest.names)
    exts = sorted(interest.exts)
    clauses: list[str] = []
    params: list[object] = [lo, hi]
    if exts:
        clauses.append(f"ext IN ({', '.join('?' * len(exts))})")
        params.extend(exts)
    if names:
        clauses.append(f"lower(name) IN ({', '.join('?' * len(names))})")
        params.extend(names)
    for glob in sorted(interest.name_globs):
        clauses.append("lower(name) GLOB ?")
        params.append(glob)
    if clauses:
        sql = (
            f"SELECT {_FILE_COLS} FROM file WHERE dir_id BETWEEN ? AND ? "  # noqa: S608
            f"AND ({' OR '.join(clauses)})"
        )
        for row in conn.execute(sql, params):
            if int(row[1]) in tree.dirs:
                _add_file_row(tree, row)
    for dir_id in sorted(interest.dir_ids):
        node = tree.dirs.get(dir_id)
        if node is None or node.files_complete:
            continue
        for row in conn.execute(
            f"SELECT {_FILE_COLS} FROM file WHERE dir_id = ?",  # noqa: S608
            (dir_id,),
        ):
            _add_file_row(tree, row)
        node.files_complete = True
    for dir_id in sorted(interest.newest_dir_ids):
        node = tree.dirs.get(dir_id)
        if node is None:
            continue
        row = conn.execute("SELECT MAX(mtime_ns) FROM file WHERE dir_id = ?", (dir_id,)).fetchone()
        node.own_files_newest_ns = None if row is None or row[0] is None else int(row[0])


def read_head(path: str, n: int) -> bytes | None:
    """The first ``n`` bytes of the file at canonical ``path`` (``\\\\?\\`` form), or None."""
    try:
        with open(paths.to_extended(path), "rb") as fh:  # noqa: PTH123
            return fh.read(n)
    except (OSError, ValueError):
        return None


def read_cachedir_tags(
    tree: TreeView,
    *,
    skip_dir: Callable[[DirNode], bool] | None = None,
    reader: Callable[[str, int], bytes | None] = read_head,
) -> None:
    """Fill ``tree.cachedir_tags`` from the loaded ``CACHEDIR.TAG`` files.

    A file is read only if it is a plain local file (no cloud/sync/link/reparse flag, a
    storable name, size >= 43) in a folder that is not itself a placeholder, sync folder,
    link or bad name, and ``skip_dir`` (e.g. "inside a sync root") does not refuse its
    folder. Only the first 43 bytes are read.
    """
    n = len(CACHEDIR_TAG_SIGNATURE)
    for f in list(tree.files.values()):
        if f.name_key != CACHEDIR_TAG_NAME or f.flags & _NO_OPEN_FILE or f.size < n:
            continue
        parent = tree.dirs.get(f.dir_id)
        if parent is None or parent.flags & _NO_OPEN_DIR:
            continue
        if skip_dir is not None and skip_dir(parent):
            continue
        head = reader(tree.file_path(f), n)
        if head == CACHEDIR_TAG_SIGNATURE:
            tree.cachedir_tags.add(parent.id)
