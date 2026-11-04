"""In-memory trees for pure rule-engine tests (no file system, no database).

``TreeBuilder(r"C:\\Users\\alice")`` creates the scan root; ``b.d("a/b/c")`` creates the
folders along a relative path (reusing existing ones), ``b.f("a/b/x.txt", alloc=...)``
adds a file. ``b.build()`` computes the aggregates bottom-up like ``store.aggregate``
(allocated size, newest mtime, CLOUD_DESCENDANT) and returns the
:class:`~storage_advisor.rules.tree.TreeView`. Every folder's files are marked complete.
"""

from __future__ import annotations

from fixtures.system import NOW_NS
from storage_advisor.core import paths
from storage_advisor.core.models import DirFlags, FileFlags, ext_of
from storage_advisor.rules import keys
from storage_advisor.rules.tree import DirNode, FileNode, TreeView

__all__ = ["DAY_NS", "OLD_NS", "TreeBuilder"]

DAY_NS = 86_400 * 1_000_000_000
#: An mtime well before every age/idle threshold of the catalog (400 days ago).
OLD_NS = NOW_NS - 400 * DAY_NS


class TreeBuilder:
    def __init__(self, root: str, *, scan_id: int = 1, mtime_ns: int = OLD_NS) -> None:
        self.tree = TreeView(scan_id)
        self._next_dir = 1
        self._next_file = 1
        self._extra: dict[int, int] = {}
        self._mtime = mtime_ns
        self.root = self._add_dir(None, root, flags=int(DirFlags.SCAN_ROOT))

    def _add_dir(self, parent: DirNode | None, path: str, *, flags: int = 0) -> DirNode:
        key = paths.key_from_canonical(path)
        node = DirNode(
            id=self._next_dir,
            parent_id=None if parent is None else parent.id,
            path=path,
            key=key,
            name=keys.split_key(key)[-1],
            flags=flags,
            mtime_ns=self._mtime,
            files_complete=True,
        )
        self._next_dir += 1
        return self.tree.add_dir(node)

    def d(
        self,
        rel: str,
        *,
        flags: int = 0,
        alloc: int = 0,
        mtime_ns: int | None = None,
    ) -> DirNode:
        """The folder at ``rel`` below the root (created with its parents if needed).

        ``alloc`` adds bytes not represented by file nodes; ``flags``/``mtime_ns`` apply to
        the last folder only.
        """
        cur = self.root
        parts = [p for p in rel.replace("\\", "/").split("/") if p]
        for i, part in enumerate(parts):
            found = self.tree.child_by_name(cur.id, keys.fold(part))
            if found is None:
                found = self._add_dir(cur, paths.join(cur.path, part))
            cur = found
            if i == len(parts) - 1:
                cur.flags |= flags
                if mtime_ns is not None:
                    cur.mtime_ns = mtime_ns
        if alloc:
            self._extra[cur.id] = self._extra.get(cur.id, 0) + alloc
        return cur

    def f(
        self,
        rel: str,
        *,
        alloc: int = 4096,
        size: int | None = None,
        mtime_ns: int | None = None,
        flags: int = 0,
    ) -> FileNode:
        head, _, name = rel.replace("\\", "/").rpartition("/")
        parent = self.d(head) if head else self.root
        node = FileNode(
            id=self._next_file,
            dir_id=parent.id,
            name=name,
            name_key=keys.fold(name),
            ext=ext_of(name),
            size=alloc if size is None else size,
            alloc=alloc,
            mtime_ns=self._mtime if mtime_ns is None else mtime_ns,
            flags=flags,
        )
        self._next_file += 1
        return self.tree.add_file(node)

    def tag(self, rel: str) -> DirNode:
        """Mark ``rel`` as holding a valid CACHEDIR.TAG (and add the file)."""
        node = self.d(rel)
        self.f(f"{rel}/CACHEDIR.TAG", alloc=4096, size=43)
        self.tree.cachedir_tags.add(node.id)
        return node

    def build(self) -> TreeView:
        t = self.tree
        for d in t.dirs.values():
            d.alloc = self._extra.get(d.id, 0)
            d.files = 0
            d.newest_mtime_ns = d.mtime_ns
            d.flags &= ~int(DirFlags.CLOUD_DESCENDANT)
        for f in t.files.values():
            d = t.dirs[f.dir_id]
            d.alloc += f.alloc
            d.files += 1
            if f.mtime_ns is not None and (
                d.newest_mtime_ns is None or f.mtime_ns > d.newest_mtime_ns
            ):
                d.newest_mtime_ns = f.mtime_ns
            if f.flags & FileFlags.CLOUD:
                d.flags |= int(DirFlags.CLOUD_DESCENDANT)
        for d in reversed(t.ordered()):
            p = t.parent(d)
            if p is None:
                continue
            p.alloc += d.alloc
            p.files += d.files
            if d.newest_mtime_ns is not None and (
                p.newest_mtime_ns is None or d.newest_mtime_ns > p.newest_mtime_ns
            ):
                p.newest_mtime_ns = d.newest_mtime_ns
            if d.flags & (DirFlags.CLOUD | DirFlags.CLOUD_DESCENDANT):
                p.flags |= int(DirFlags.CLOUD_DESCENDANT)
        for d in t.dirs.values():
            newest_file = [t.files[i].mtime_ns for i in d.file_ids if t.files[i].mtime_ns]
            d.own_files_newest_ns = max(newest_file) if newest_file else None  # type: ignore[type-var]
        return t
