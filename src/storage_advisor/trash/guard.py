r"""Per-item re-checks before anything is moved (DESIGN §7.1 steps 2-4).

:class:`Guard` re-examines one :class:`~storage_advisor.trash.model.Item` right before it
is handed to the executor:

* **Identity** (step 2): the target still exists, is neither a reparse point nor a cloud
  placeholder, has the same kind (folder/file), ``canonical()`` of its path still has the
  scan's path key, no ancestor below the drive root has become a reparse point, and its
  ``(volume serial, file ID)`` equals the one recorded at scan time (a target without a
  recorded identity is refused).
* **Protection** (step 3), with the M2 rule code (``rules.structural``,
  ``rules.protected``): drive roots and their direct children, profile roots, known
  folders and every other structural folder (or an ancestor of one) are refused, as is
  anything inside a protected folder, a protected file, and a target with a protected
  folder below it (``lexists`` probe of every protected key under the target). Profile
  roots recognised by their ``AppData`` layout in the target's own path count as well.
  A target that is now inside a sync root (registered, or a sync-client marker in an
  ancestor) although its finding was not marked ``sync_root`` is refused.
* **Re-walk** (step 4), within :class:`~storage_advisor.trash.model.Budget`: every entry is
  read from its parent's listing (nothing is opened; the listing handles are closed
  before the walk returns). Any reparse point inside the target (junction, symbolic link
  or any other tag: the executor must never follow one, DESIGN §7.1 M2 note), a cloud
  placeholder, a ``.git`` entry, a sync-client marker, a protected folder or file (key
  files inside package trees excepted, as in M2), a path of 260 characters or more, an
  unreadable folder or an exceeded budget refuses the item.
* **Rule conditions** of the primary rule are evaluated again on the fresh values:
  ``min_age_hours`` against the newest mtime, ``project_idle_days`` against the project
  folder's own mtime and the mtimes of its direct entries other than the target branch
  (a bounded single listing; 〔M3 구현 결정〕), and for ``target: contents`` rules each file
  must not be in use (:func:`platform.fileid.is_locked`).
* **Change detection**: a folder whose file count or logical size differs from the scan,
  or anything modified after ``scan.started_at``, is reported as ``changed``: the caller
  asks for reconfirmation, or skips it under ``--yes``.

Every probe goes through :class:`FsProbe` so tests can inject a fake file system.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from storage_advisor.core import paths
from storage_advisor.core.attrs import is_cloud_placeholder, is_directory, is_reparse
from storage_advisor.core.models import FindingSource, ext_of
from storage_advisor.platform import fileid
from storage_advisor.platform.fileid import ListedEntry
from storage_advisor.rules import keys
from storage_advisor.rules.context import SYNC_ANCESTOR_MARKERS, JudgeContext
from storage_advisor.rules.model import Rule, Target, Unit
from storage_advisor.rules.protected import (
    PACKAGE_SOFT_EXTS,
    ProtectedSpec,
    build_protected,
    dir_protection,
    file_protection,
)
from storage_advisor.rules.structural import (
    APPDATA_CHILDREN,
    PROFILE_SUFFIXES,
    SYNC_MARKER_NAMES,
    base_structural_keys,
)
from storage_advisor.trash.model import (
    MAX_PATH_CHARS,
    Budget,
    Item,
    Reason,
    WalkStats,
    utf16_len,
)

__all__ = ["FsProbe", "Guard", "Verdict", "path_lexists"]

_HOUR_NS = 3_600 * 1_000_000_000
_DAY_NS = 24 * _HOUR_NS
_PACKAGE_DIR_NAMES = frozenset({"node_modules", "site-packages", "dist-packages"})
_PACKAGE_DIR_PAIRS = frozenset(
    {(".cargo", "registry"), ("pkg", "mod"), (".gradle", "caches"), (".m2", "repository")}
)
_VENDOR_MARKERS = frozenset({"go.mod", "composer.json"})
_VENV_MARKER = "pyvenv.cfg"


def path_lexists(path: str) -> bool:
    r"""``os.path.lexists`` on the ``\\?\`` form (long paths; links are not followed)."""
    return os.path.lexists(paths.to_extended(path))  # noqa: PTH110 - extended form


@dataclass(frozen=True, slots=True)
class FsProbe:
    """File system access used by :class:`Guard` (tests replace every field)."""

    entry: Callable[[str], ListedEntry | None] = fileid.entry_info
    listdir: Callable[[str], list[ListedEntry]] = fileid.list_entries
    canonical: Callable[[str], str] = paths.canonical
    file_id: Callable[[str], str | None] = fileid.file_id
    is_locked: Callable[[str], bool] = fileid.is_locked
    lexists: Callable[[str], bool] = path_lexists
    clock: Callable[[], float] = time.monotonic
    now_ns: Callable[[], int] = time.time_ns


@dataclass(frozen=True, slots=True)
class Verdict:
    """Result of :meth:`Guard.check`: refused (``reason``), changed, or ready."""

    reason: Reason | None = None
    detail: str = ""
    changed: bool = False
    stats: WalkStats | None = None
    skip: bool = False
    """The refusal is a §7.1 step 4 "skip": a ``target: contents`` child that is too
    recent or in use (recorded as SKIPPED, not REFUSED)."""

    @property
    def ok(self) -> bool:
        return self.reason is None and not self.changed


class _Refused(Exception):
    def __init__(self, reason: Reason, detail: str = "", *, skip: bool = False) -> None:
        super().__init__(reason.value)
        self.reason = reason
        self.detail = detail
        self.skip = skip


def _segments(path: str) -> tuple[str, ...]:
    return keys.split_key(path)


def _profiles_in(key: str) -> tuple[str, ...]:
    """Profile roots recognised by an ``AppData\\{Local,Roaming,LocalLow}`` layout in
    ``key`` itself (as ``rules.structural.discovered_profiles`` does above a scan root)."""
    segs = keys.split_key(key)
    found: list[str] = []
    for i in range(1, len(segs)):
        if segs[i] == "appdata" and (i + 1 == len(segs) or segs[i + 1] in APPDATA_CHILDREN):
            found.append(keys.join_key(segs[:i]))
    return tuple(found)


def _in_package_tree(segs: tuple[str, ...], marked: bool) -> bool:
    if marked or any(s in _PACKAGE_DIR_NAMES for s in segs):
        return True
    return any(pair in _PACKAGE_DIR_PAIRS for pair in zip(segs, segs[1:], strict=False))


@dataclass(slots=True)
class _Walk:
    budget: Budget
    started: float
    clock: Callable[[], float]
    files: int = 0
    logical: int = 0
    newest: int | None = None
    entries: int = 0
    longest: int = 0

    def see_mtime(self, mtime: int | None) -> None:
        if mtime is not None and (self.newest is None or mtime > self.newest):
            self.newest = mtime

    def tick(self) -> None:
        if self.entries > self.budget.max_entries:
            raise _Refused(Reason.BUDGET_EXCEEDED, f"more than {self.budget.max_entries} entries")
        if self.clock() - self.started > self.budget.max_seconds:
            raise _Refused(Reason.BUDGET_EXCEEDED, f"more than {self.budget.max_seconds:g} s")


@dataclass(slots=True)
class Guard:
    """Steps 2-4 of DESIGN §7.1 for one item at a time (see module docstring)."""

    ctx: JudgeContext
    rules: Mapping[str, Rule]
    fs: FsProbe = field(default_factory=FsProbe)
    budget: Budget = field(default_factory=Budget)
    _specs: dict[tuple[str, ...], ProtectedSpec] = field(default_factory=dict)
    _markers: dict[str, bool] = field(default_factory=dict)

    def check(self, item: Item) -> Verdict:
        """Run identity, protection, re-walk and rule checks for ``item``."""
        try:
            entry, _canon = self._identity(item)
            spec = self._protection(item)
            rule = self._primary_rule(item)
            contents = rule is not None and rule.target is Target.CONTENTS
            stats = self._walk(item, entry, spec, contents)
            self._conditions(item, rule, stats, contents)
        except _Refused as r:
            return Verdict(reason=r.reason, detail=r.detail, skip=r.skip)
        return Verdict(changed=self._changed(item, stats), stats=stats)

    def revalidate(self, item: Item) -> str | tuple[Reason, str]:
        """Repeat the cheap identity checks of step 2 right before the shell call.

        Returns the validated canonical path to build the IShellItem from, or
        ``(reason, detail)`` when the target changed since :meth:`check` (the re-walk can
        take a while, so the target may have been swapped meanwhile).
        """
        try:
            _entry, canon = self._identity(item)
        except _Refused as r:
            return r.reason, r.detail
        return canon

    # --- step 2 ---------------------------------------------------------------------------

    def _identity(self, item: Item) -> tuple[ListedEntry, str]:
        t = item.target
        path = item.path
        entry = self.fs.entry(path)
        if entry is None:
            raise _Refused(Reason.MISSING)
        if is_cloud_placeholder(entry.attrs):
            raise _Refused(Reason.CLOUD)
        if is_reparse(entry.attrs):
            raise _Refused(Reason.REPARSE)
        if is_directory(entry.attrs) != (t.finding.target_kind == "dir"):
            raise _Refused(Reason.KIND_CHANGED)
        try:
            canon = self.fs.canonical(path)
        except OSError as exc:
            raise _Refused(Reason.MISSING, str(exc)) from None
        if paths.key_from_canonical(canon) != t.path_key:
            raise _Refused(Reason.PATH_CHANGED, canon)
        segs = _segments(path)
        for n in range(len(segs) - 1, 1, -1):
            anc = keys.join_key(segs[:n])
            info = self.fs.entry(anc)
            if info is None:
                raise _Refused(Reason.MISSING, anc)
            if is_reparse(info.attrs) or is_cloud_placeholder(info.attrs):
                raise _Refused(Reason.ANCESTOR_REPARSE, anc)
        if t.file_id is None:
            raise _Refused(Reason.IDENTITY_UNKNOWN)
        if self.fs.file_id(path) != t.file_id:
            raise _Refused(Reason.IDENTITY_CHANGED)
        return entry, canon

    # --- step 3 ---------------------------------------------------------------------------

    def _spec(self, profiles: tuple[str, ...]) -> ProtectedSpec:
        spec = self._specs.get(profiles)
        if spec is None:
            spec = self._specs[profiles] = build_protected(self.ctx, profiles)
        return spec

    def _structural(self, key: str, profiles: tuple[str, ...]) -> bool:
        base = set(base_structural_keys(self.ctx))
        for p in profiles:
            base.add(p)
            segs = keys.split_key(p)
            base.update(
                keys.join_key(segs + tuple(keys.fold(s) for s in suf)) for suf in PROFILE_SUFFIXES
            )
        if self.ctx.profiles_dir_key is not None and keys.parent_key(key) == (
            self.ctx.profiles_dir_key
        ):
            return True  # a profile root
        return any(paths.is_same_or_ancestor(key, b) for b in base)

    def _marker_above(self, anc: str) -> bool:
        found = self._markers.get(anc)
        if found is None:
            found = any(self.fs.lexists(paths.join(anc, m)) for m in SYNC_ANCESTOR_MARKERS)
            self._markers[anc] = found
        return found

    def _protection(self, item: Item) -> ProtectedSpec:
        f = item.target.finding
        key = item.target.path_key
        segs = keys.split_key(key)
        if len(segs) <= 2:
            raise _Refused(Reason.DRIVE_ROOT)
        profiles = _profiles_in(key)
        if self._structural(key, profiles):
            raise _Refused(Reason.STRUCTURAL)
        spec = self._spec(profiles)
        last = len(segs) if f.target_kind == "dir" else len(segs) - 1
        for n in range(2, last + 1):
            reason = dir_protection(keys.join_key(segs[:n]), segs[n - 1], n == 2, spec)
            if reason is not None:
                raise _Refused(Reason.PROTECTED, reason)
        if f.target_kind == "file":
            reason = file_protection(segs[-1], ext_of(segs[-1]), len(segs) == 2, spec)
            if reason is not None:
                raise _Refused(Reason.PROTECTED, reason)
        for pkey, reason in spec.subtree_keys.items():
            if keys.is_strict_ancestor(key, pkey) and self.fs.lexists(pkey):
                raise _Refused(Reason.CONTAINS_PROTECTED, reason)
        in_sync = any(paths.is_same_or_ancestor(s, key) for s in self.ctx.sync_root_keys)
        if not in_sync:
            psegs = _segments(item.path)
            in_sync = any(
                self._marker_above(keys.join_key(psegs[:n])) for n in range(len(psegs) - 1, 0, -1)
            )
        if in_sync and not f.sync_root:
            raise _Refused(Reason.SYNC_ROOT_CHANGED)
        return spec

    # --- step 4 ---------------------------------------------------------------------------

    def _primary_rule(self, item: Item) -> Rule | None:
        f = item.target.finding
        if f.source != FindingSource.RULE:
            return None
        rule = self.rules.get(f.rule_ids[0]) if f.rule_ids else None
        if rule is None:
            raise _Refused(Reason.RULE_UNKNOWN, ",".join(f.rule_ids))
        return rule

    def _walk(
        self, item: Item, entry: ListedEntry, spec: ProtectedSpec, contents: bool
    ) -> WalkStats:
        path = item.path
        if utf16_len(path) >= MAX_PATH_CHARS:
            raise _Refused(Reason.PATH_TOO_LONG, str(utf16_len(path)))
        if item.target.finding.target_kind == "file":
            if contents and self.fs.is_locked(path):
                raise _Refused(Reason.LOCKED, skip=True)
            return WalkStats(1, entry.size, entry.mtime_ns, 1, utf16_len(path))
        w = _Walk(self.budget, self.fs.clock(), self.fs.clock, longest=utf16_len(path))
        w.see_mtime(entry.mtime_ns)
        key_segs = keys.split_key(item.target.path_key)
        marked = key_segs[-1] == "vendor" and any(
            self.fs.lexists(paths.join(os.path.dirname(path), m))  # noqa: PTH120
            for m in _VENDOR_MARKERS
        )
        stack: list[tuple[str, tuple[str, ...], bool]] = [(path, key_segs, marked)]
        while stack:
            current, segs, pkg = stack.pop()
            w.tick()
            try:
                listed = self.fs.listdir(current)
            except OSError as exc:
                raise _Refused(Reason.UNREADABLE, f"{current}: {exc}") from None
            names = {keys.fold(e.name) for e in listed}
            here_pkg = pkg or _VENV_MARKER in names
            vendor_parent = bool(names & _VENDOR_MARKERS)
            for e in listed:
                w.entries += 1
                w.tick()
                self._entry(e, current, segs, here_pkg, vendor_parent, spec, contents, w, stack)
        return WalkStats(w.files, w.logical, w.newest, w.entries, w.longest)

    def _entry(
        self,
        e: ListedEntry,
        parent: str,
        parent_segs: tuple[str, ...],
        pkg: bool,
        vendor_parent: bool,
        spec: ProtectedSpec,
        contents: bool,
        w: _Walk,
        stack: list[tuple[str, tuple[str, ...], bool]],
    ) -> None:
        full = paths.join(parent, e.name)
        w.longest = max(w.longest, utf16_len(full))
        if utf16_len(full) >= MAX_PATH_CHARS:
            raise _Refused(Reason.PATH_TOO_LONG, full)
        if is_cloud_placeholder(e.attrs):
            raise _Refused(Reason.PLACEHOLDER_INSIDE, full)
        if is_reparse(e.attrs):
            raise _Refused(Reason.LINK_INSIDE, f"{full} (tag 0x{e.reparse_tag:08x})")
        name = keys.fold(e.name)
        if name == ".git":
            raise _Refused(Reason.GIT_INSIDE, full)
        if name in SYNC_MARKER_NAMES:
            raise _Refused(Reason.SYNC_ROOT_CHANGED, full)
        segs = (*parent_segs, name)
        w.see_mtime(e.mtime_ns)
        if is_directory(e.attrs):
            reason = dir_protection(keys.join_key(segs), name, False, spec)
            if reason is not None:
                raise _Refused(Reason.CONTAINS_PROTECTED, f"{full} ({reason})")
            stack.append((full, segs, pkg or (vendor_parent and name == "vendor")))
            return
        ext = ext_of(name)
        reason = file_protection(name, ext, False, spec)
        soft = ext in PACKAGE_SOFT_EXTS and _in_package_tree(segs, pkg)
        if reason is not None and not soft:
            raise _Refused(Reason.CONTAINS_PROTECTED, f"{full} ({reason})")
        if contents and self.fs.is_locked(full):
            raise _Refused(Reason.LOCKED, full, skip=True)
        w.files += 1
        w.logical += e.size

    def _conditions(self, item: Item, rule: Rule | None, stats: WalkStats, contents: bool) -> None:
        if rule is None:
            return
        c = rule.conditions
        now = self.fs.now_ns()
        if c.min_age_hours is not None and (
            stats.newest_mtime_ns is None
            or now - stats.newest_mtime_ns < c.min_age_hours * _HOUR_NS
        ):
            raise _Refused(Reason.TOO_RECENT, skip=contents)
        if c.project_idle_days is not None:
            newest = self._project_newest(item, rule)
            if newest is None or now - newest < c.project_idle_days * _DAY_NS:
                raise _Refused(Reason.PROJECT_ACTIVE)

    def _project_newest(self, item: Item, rule: Rule) -> int | None:
        key_segs = keys.split_key(item.target.path_key)
        # With unit: child_dirs the target is one child of the matched folder (ADR-0011):
        # the project is above the matched folder, exactly as the engine measured it.
        child = 1 if rule.unit is Unit.CHILD_DIRS else 0
        artifact = key_segs[: len(key_segs) - child]
        depth = 1
        for dn in rule.match.dir_name:
            folded = tuple(keys.fold(s) for s in dn)
            if artifact[-len(folded) :] == folded:
                depth = len(folded)
        depth += child
        psegs = _segments(item.path)
        project = keys.join_key(psegs[:-depth])
        branch = key_segs[-depth]
        info = self.fs.entry(project)
        try:
            listed = self.fs.listdir(project)
        except OSError as exc:
            raise _Refused(Reason.UNREADABLE, f"{project}: {exc}") from None
        values = [None if info is None else info.mtime_ns]
        values.extend(e.mtime_ns for e in listed if keys.fold(e.name) != branch)
        known = [v for v in values if v is not None]
        return max(known) if known else None

    def _changed(self, item: Item, stats: WalkStats) -> bool:
        t = item.target
        started_ns = item.scan_started_at * 1_000_000_000
        if stats.newest_mtime_ns is not None and stats.newest_mtime_ns > started_ns:
            return True
        if t.finding.target_kind == "file":
            return stats.logical != t.agg_logical or stats.newest_mtime_ns != t.mtime_ns
        return stats.files != t.agg_files or stats.logical != t.agg_logical
