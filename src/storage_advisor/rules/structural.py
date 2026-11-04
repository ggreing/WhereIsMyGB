r"""Layer [0]: structural roots (DESIGN §6.1).

A folder is structural when it is

* a drive root (any key with no segment below the drive);
* the profiles folder (``C:\Users``) or any profile root (each child of the profiles folder
  present in the tree, plus the current profile);
* a known folder (``SHGetKnownFolderPath``, KFM redirections included);
* a sync-root top: OneDrive/registered sync roots, any folder carrying a Cloud Files tag
  without being a placeholder (``DirFlags.CLOUD_TAGGED``), and folders holding a sync
  client marker (Syncthing ``.stfolder``, Nextcloud/ownCloud ``.sync_*.db`` /
  ``.owncloudsync.log``, Synology ``.SynologyWorkingDirectory`` / ``.SynologyDrive``,
  Resilio ``.sync\ID``, Dropbox ``.dropbox`` / ``.dropbox.cache``, Google Drive mirror
  ``.tmp.drivedownload`` / ``.tmp.driveupload``). Markers in folders *above* the scan root
  are probed by ``rules.context`` and arrive as context sync roots;
* a profile root found by its layout (a folder holding ``AppData\{Local,Roaming,
  LocalLow}``, in the tree or above the scan root): :func:`discovered_profiles`. This
  keeps the structural and protected layers working when the context's profile path does
  not match the tree's canonical keys (e.g. ``C:\Users`` is a junction);
* ``AppData``, ``AppData\Local``, ``LocalLow``, ``Roaming``, ``Local\Packages`` and
  ``Local\Programs`` of every profile root;
* or an ancestor of any of these.

Structural folders get ``source=structural, risk=never, action=explain_only,
selectable=0``. Their descendants are *not* protected by this layer.
"""

from __future__ import annotations

import fnmatch

from storage_advisor.core.models import DirFlags
from storage_advisor.rules import keys
from storage_advisor.rules.context import JudgeContext
from storage_advisor.rules.tree import DirNode, TreeView

__all__ = [
    "APPDATA_CHILDREN",
    "PROFILE_SUFFIXES",
    "SYNC_MARKER_GLOBS",
    "SYNC_MARKER_NAMES",
    "base_structural_keys",
    "discovered_profiles",
    "marker_sync_roots",
    "structural_dirs",
]

PROFILE_SUFFIXES: tuple[tuple[str, ...], ...] = (
    ("AppData",),
    ("AppData", "Local"),
    ("AppData", "LocalLow"),
    ("AppData", "Roaming"),
    ("AppData", "Local", "Packages"),
    ("AppData", "Local", "Programs"),
)

#: Folded names (file or folder) whose presence marks a sync-client root.
SYNC_MARKER_NAMES: frozenset[str] = frozenset(
    {
        ".stfolder",
        ".owncloudsync.log",
        ".synologyworkingdirectory",
        ".synologydrive",
        ".dropbox",
        ".dropbox.cache",
        ".tmp.drivedownload",
        ".tmp.driveupload",
    }
)
#: Folded file-name globs marking a sync-client root.
SYNC_MARKER_GLOBS: tuple[str, ...] = (".sync_*.db",)
#: Folded names of the folders below ``AppData`` that identify a profile root.
APPDATA_CHILDREN: frozenset[str] = frozenset({"local", "roaming", "locallow"})
_RESILIO_DIR = ".sync"
_RESILIO_ID = "id"


def _with_suffixes(profile_key: str) -> list[str]:
    base = keys.split_key(profile_key)
    return [keys.join_key(base + tuple(keys.fold(s) for s in suf)) for suf in PROFILE_SUFFIXES]


def base_structural_keys(ctx: JudgeContext) -> set[str]:
    """Structural keys known without the tree (ancestors not yet added)."""
    found: set[str] = set(ctx.known_keys)
    found.update(ctx.sync_root_keys)
    for k in (ctx.profile_key, ctx.profiles_dir_key):
        if k:
            found.add(k)
    if ctx.profile_key:
        found.update(_with_suffixes(ctx.profile_key))
    return found


def marker_sync_roots(tree: TreeView) -> set[int]:
    """Folders that hold a sync-client marker (needs the marker files loaded)."""
    found: set[int] = set()
    for f in tree.files.values():
        if f.name_key in SYNC_MARKER_NAMES or any(
            fnmatch.fnmatchcase(f.name_key, g) for g in SYNC_MARKER_GLOBS
        ):
            found.add(f.dir_id)
    for d in tree.dirs.values():
        pid = d.parent_id
        if pid is None or pid not in tree.dirs:
            continue
        if d.name in SYNC_MARKER_NAMES:
            found.add(pid)
        resilio = d.name == _RESILIO_DIR
        if resilio and any(tree.files[i].name_key == _RESILIO_ID for i in d.file_ids):
            found.add(pid)
    return found


def discovered_profiles(tree: TreeView) -> set[str]:
    """Keys of profile roots recognised by their layout, in the tree or above its root."""
    found: set[str] = set()
    for d in tree.dirs.values():
        if d.name != "appdata" or d.parent_id is None or d.parent_id not in tree.dirs:
            continue
        if any(c.name in APPDATA_CHILDREN for c in tree.children(d.id)):
            found.add(tree.dirs[d.parent_id].key)
    if tree.root_id is not None:
        segs = keys.split_key(tree.dirs[tree.root_id].key)
        for i in range(1, len(segs)):
            if segs[i] != "appdata":
                continue
            if i + 1 == len(segs) or segs[i + 1] in APPDATA_CHILDREN:
                found.add(keys.join_key(segs[:i]))
    return found


def structural_dirs(
    tree: TreeView,
    ctx: JudgeContext,
    sync_tops: set[int],
    extra_profiles: set[str] | None = None,
) -> set[int]:
    """Ids of every structural folder in ``tree`` (``sync_tops``: marker/flag sync roots;
    ``extra_profiles``: profile roots from :func:`discovered_profiles`)."""
    base = base_structural_keys(ctx)
    for p in extra_profiles or ():
        base.add(p)
        base.update(_with_suffixes(p))
    if ctx.profiles_dir_key is not None:
        pid = tree.by_key.get(ctx.profiles_dir_key)
        if pid is not None:
            for child in tree.children(pid):
                base.add(child.key)
                base.update(_with_suffixes(child.key))
    for did in sync_tops:
        node = tree.dirs.get(did)
        if node is not None:
            base.add(node.key)
    closed: set[str] = set(base)
    for k in base:
        closed.update(keys.ancestor_keys(k))
    result: set[int] = set()
    for d in tree.dirs.values():
        if d.key in closed or keys.is_drive_root_key(d.key) or _is_sync_flagged(d):
            result.add(d.id)
    # Ancestors of flagged sync folders found in the tree.
    for did in list(result):
        node = tree.dirs[did]
        if _is_sync_flagged(node):
            result.update(a.id for a in tree.ancestors(node))
    return result


def _is_sync_flagged(d: DirNode) -> bool:
    return bool(d.flags & DirFlags.CLOUD_TAGGED)
