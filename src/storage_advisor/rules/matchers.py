r"""Rule compilation and matching over a :class:`~storage_advisor.rules.tree.TreeView`
(DESIGN §6.3). Pure: no file system or database access.

Matching runs after the scan, over the stored tree, never during the walk.

Kinds:

* ``path``: patterns resolved through ``rules.templates``; the target is the matched
  folder (``target: dir``), each of its child folders (``unit: child_dirs``) or each child
  folder and file (``target: contents``). ``contains_any`` markers must be inside the
  matched folder.
* ``project_artifact``: a folder named ``dir_name`` (``.yarn/cache`` means a ``cache``
  folder whose parent is ``.yarn``); the *project* is the folder holding the first name
  segment. ``markers_any`` must be in the project, ``contains_any`` in the target;
  ``confidence_boost_if`` missing -> risk raised to ``review``; ``outermost_only`` skips
  folders that have an ancestor with the same name; ``exclude_ancestors`` globs are
  tested against every proper ancestor (and ``**/a/b`` matches any ancestor ending so).
  With ``unit: child_dirs`` each child folder of the artifact is an item (one game in
  ``steamapps/common``); ``contains_any`` and the conditions are then checked per child.
  A ``never`` verdict keeps the matched folder itself as the target (everything in it
  stays covered, also files directly in it).
* ``file_pattern``: files directly in the ``in`` folders whose name matches ``names``.
* ``cachedir_tag``: folders holding a ``CACHEDIR.TAG`` with the exact 43-byte signature
  (``TreeView.cachedir_tags``); with ``dir_name`` (and ``markers_any``) the rule is
  specific, otherwise generic (see ``rules.engine`` for how generic matches yield).
* ``marker_dir``: every folder below the scan root that directly holds one of the
  literal ``contains_any`` names (a file the scan loaded or a child folder), e.g. a game
  install holding ``.egstore``; ``exclude_ancestors`` and the conditions apply. Advisory
  rules only (ADR-0011).

Conditions: ``min_size_mb`` (allocated size), ``min_age_hours`` (newest mtime in the
subtree, or the file's mtime; unknown mtime never satisfies it) and ``project_idle_days``
(newest of: the project folder's mtime, the newest of its direct files and the newest
mtime of every sibling subtree except the one holding the target).

Root checks (DESIGN §6.3 rule 2) on the literal root of every pattern (template value plus
leading literal segments): never a drive root; for rules acting on the root itself
(``dir``/``self`` without globs), on its children (``contents``, ``child_dirs``) never a
profile, profiles folder, known folder, sync root, stadv folder, ``AppData`` folder or an
ancestor of one; for other patterns never the profile, profiles folder, a sync root or a
stadv folder (or their ancestors); never inside a stadv folder; and never on a non-fixed
scanned volume. A root found in the tree as a reparse point disables the rule for the run.
"""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field

from storage_advisor.core import paths
from storage_advisor.core.models import DirFlags, FindingAction, Notice, Risk
from storage_advisor.rules import keys
from storage_advisor.rules.context import JudgeContext
from storage_advisor.rules.model import MatchKind, Rule, Target, Unit
from storage_advisor.rules.structural import (
    PROFILE_SUFFIXES,
    SYNC_MARKER_GLOBS,
    SYNC_MARKER_NAMES,
)
from storage_advisor.rules.templates import (
    ResolvedPattern,
    TemplateFailure,
    parse_pattern,
    resolve,
)
from storage_advisor.rules.tree import CACHEDIR_TAG_NAME, DirNode, FileInterest, FileNode, TreeView

__all__ = [
    "CompiledRule",
    "Hit",
    "Markers",
    "RuleFailure",
    "compile_rules",
    "file_interest",
    "glob_match",
    "match_rule",
    "resolve_nodes",
]

_MIB = 1024 * 1024
_HOUR_NS = 3_600 * 1_000_000_000
_DAY_NS = 24 * _HOUR_NS


@dataclass(frozen=True, slots=True)
class Markers:
    names: frozenset[str] = frozenset()
    exts: frozenset[str] = frozenset()

    @classmethod
    def of(cls, items: tuple[str, ...]) -> Markers:
        names = {keys.fold(i) for i in items if not i.startswith("*.")}
        exts = {i[2:].casefold() for i in items if i.startswith("*.")}
        return cls(frozenset(names), frozenset(exts))

    @property
    def empty(self) -> bool:
        return not self.names and not self.exts

    def present(self, tree: TreeView, dir_id: int) -> bool:
        return any(tree.has_entry(dir_id, n) for n in self.names) or any(
            tree.has_ext(dir_id, e) for e in self.exts
        )


@dataclass(frozen=True, slots=True)
class CompiledRule:
    rule: Rule
    risk: Risk
    default_selected: bool
    action: FindingAction
    patterns: tuple[ResolvedPattern, ...] = ()
    excludes: tuple[ResolvedPattern, ...] = ()
    dir_names: tuple[tuple[str, ...], ...] = ()
    names: tuple[str, ...] = ()
    markers: Markers = field(default_factory=Markers)
    contains: Markers = field(default_factory=Markers)
    boost: Markers = field(default_factory=Markers)
    relocated: bool = False
    bulk_allowed: bool = True
    """False for generic rules and relocated TEMP: matches are selected one by one only."""

    @property
    def id(self) -> str:
        return self.rule.id

    @property
    def advisory(self) -> bool:
        """Native-command or explain-only: shown, never moved by stadv."""
        return self.action is not FindingAction.TRASH


@dataclass(frozen=True, slots=True)
class RuleFailure:
    rule_id: str
    template: str
    code: str
    message: str


@dataclass(frozen=True, slots=True)
class Hit:
    kind: str
    """``"dir"`` or ``"file"``."""
    target_id: int
    rule: CompiledRule
    risk: Risk


# --- compilation --------------------------------------------------------------------------------


def _mode(rule: Rule, rp: ResolvedPattern) -> str:
    if rule.match.kind is MatchKind.FILE_PATTERN:
        return "files"
    if rule.target is Target.CONTENTS:
        return "children"
    if rp.glob_segments:
        return "glob"
    if rule.unit is Unit.CHILD_DIRS:
        return "children"
    return "self"


def _root_violation(root: str, mode: str, ctx: JudgeContext) -> tuple[str, str] | None:
    if keys.is_drive_root_key(root):
        return "drive_root", "a drive root"
    for tool in ctx.tool_dir_keys:
        if paths.is_same_or_ancestor(root, tool) or paths.is_same_or_ancestor(tool, root):
            return "tool_dir", "stadv's own folder, inside it or one of its parents"
    guarded: list[str] = [k for k in (ctx.profile_key, ctx.profiles_dir_key) if k]
    guarded.extend(ctx.sync_root_keys)
    if mode in ("self", "children"):
        guarded.extend(ctx.known_keys)
        if ctx.profile_key:
            base = keys.split_key(ctx.profile_key)
            guarded.extend(
                keys.join_key(base + tuple(keys.fold(s) for s in suf)) for suf in PROFILE_SUFFIXES
            )
    for g in guarded:
        if paths.is_same_or_ancestor(root, g):
            return "protected_location", "a profile/known/sync folder or one of its parents"
    same_drive = bool(ctx.scan_root_key) and (
        keys.split_key(root)[:1] == keys.split_key(ctx.scan_root_key or "")[:1]
    )
    if not ctx.drive_fixed and same_drive:
        return "not_fixed", "the scanned volume is not a fixed drive"
    return None


def _compile_one(rule: Rule, ctx: JudgeContext) -> CompiledRule | RuleFailure:
    m = rule.match
    resolved: list[ResolvedPattern] = []
    for text in m.paths:
        rp = resolve(parse_pattern(text), ctx.templates)
        if isinstance(rp, TemplateFailure):
            return RuleFailure(rule.id, rp.template, rp.code, rp.message)
        bad = _root_violation(rp.literal_root_key, _mode(rule, rp), ctx)
        if bad is not None:
            code, why = bad
            return RuleFailure(rule.id, text, code, f"{text} -> {rp.literal_root_key}: {why}")
        resolved.append(rp)
    excludes: list[ResolvedPattern] = []
    for text in m.exclude_ancestors:
        pat = parse_pattern(text, allow_double_star=True, allow_any_prefix=True)
        rp = resolve(pat, ctx.templates)
        if isinstance(rp, TemplateFailure):
            return RuleFailure(rule.id, rp.template, rp.code, rp.message)
        excludes.append(rp)
    relocated = any(rp.relocated for rp in resolved)
    relocated_temp = any(rp.relocated and rp.pattern.template.kind == "user_env" for rp in resolved)
    risk = rule.risk
    default_selected = rule.default_selected
    bulk_allowed = not rule.is_generic
    if relocated:  # rule 4: relocated roots are capped
        risk = Risk.strictest([risk, Risk.LIKELY_SAFE])
        default_selected = False
    if relocated_temp:  # a TEMP outside AppData has no structural marker: review only
        risk = Risk.strictest([risk, Risk.REVIEW])
        bulk_allowed = False
    action = FindingAction.EXPLAIN_ONLY if rule.requires_admin else rule.action
    if action is not FindingAction.TRASH:
        default_selected = False
    return CompiledRule(
        rule=rule,
        risk=risk,
        default_selected=default_selected and risk is Risk.SAFE,
        action=action,
        patterns=tuple(resolved),
        excludes=tuple(excludes),
        dir_names=tuple(tuple(keys.fold(s) for s in dn) for dn in m.dir_name),
        names=tuple(keys.fold(n) for n in m.names),
        markers=Markers.of(m.markers_any),
        contains=Markers.of(m.contains_any),
        boost=Markers.of(m.confidence_boost_if),
        relocated=relocated,
        bulk_allowed=bulk_allowed,
    )


def compile_rules(
    rules: tuple[Rule, ...] | list[Rule], ctx: JudgeContext
) -> tuple[list[CompiledRule], list[RuleFailure]]:
    """Resolve and check every enabled rule; failing ones are disabled for this run."""
    compiled: list[CompiledRule] = []
    failures: list[RuleFailure] = []
    for rule in rules:
        if not rule.enabled:
            continue
        out = _compile_one(rule, ctx)
        if isinstance(out, RuleFailure):
            failures.append(out)
        else:
            compiled.append(out)
    return compiled, failures


# --- node resolution ----------------------------------------------------------------------------


def _expand(tree: TreeView, nodes: list[DirNode], segs: tuple[str, ...]) -> list[DirNode]:
    for seg in segs:
        nxt: list[DirNode] = []
        for n in nodes:
            for c in tree.children(n.id):
                if fnmatch.fnmatchcase(c.name, seg):
                    nxt.append(c)
        nodes = nxt
        if not nodes:
            break
    return nodes


def resolve_nodes(tree: TreeView, rp: ResolvedPattern) -> tuple[list[DirNode], DirNode | None]:
    """Folders matched by ``rp`` and the literal root node when it is in the tree.

    When the scan root lies below the literal root, the scan root's relative segments are
    matched against the pattern first, so a scan of a sub folder still matches.
    """
    root_key = rp.literal_root_key
    globs = rp.glob_segments
    start_id = tree.by_key.get(root_key)
    if start_id is not None:
        start = tree.dirs[start_id]
        return _expand(tree, [start], globs), start
    if tree.root_id is None:
        return [], None
    root = tree.dirs[tree.root_id]
    if not keys.is_strict_ancestor(root_key, root.key):
        return [], None
    rel = keys.split_key(root.key)[len(keys.split_key(root_key)) :]
    if len(rel) > len(globs):
        return [], None
    for seg, pat in zip(rel, globs, strict=False):
        if not fnmatch.fnmatchcase(seg, pat):
            return [], None
    return _expand(tree, [root], globs[len(rel) :]), None


# --- matching -----------------------------------------------------------------------------------


def _glob_match(segs: tuple[str, ...], pat: tuple[str, ...]) -> bool:
    if not pat:
        return not segs
    head = pat[0]
    if head == "**":
        return any(_glob_match(segs[i:], pat[1:]) for i in range(len(segs) + 1))
    return bool(segs) and fnmatch.fnmatchcase(segs[0], head) and _glob_match(segs[1:], pat[1:])


def glob_match(segs: tuple[str, ...], pat: tuple[str, ...]) -> bool:
    """Folded key segments against pattern segments (``*``/``?`` per segment, ``**``)."""
    return _glob_match(segs, pat)


def _exclude_pattern(rp: ResolvedPattern) -> tuple[str, ...]:
    if rp.base_key:
        return keys.split_key(rp.base_key) + rp.segments
    return ("**", *rp.segments)


def _excluded(tree: TreeView, node: DirNode, excludes: tuple[ResolvedPattern, ...]) -> bool:
    """A proper ancestor of ``node`` (in the tree, or above the scan root) matches."""
    if not excludes:
        return False
    ancestor_keys = [a.key for a in tree.ancestors(node)]
    if tree.root_id is not None:
        ancestor_keys.extend(keys.ancestor_keys(tree.dirs[tree.root_id].key))
    pats = [_exclude_pattern(rp) for rp in excludes]
    for key in ancestor_keys:
        segs = keys.split_key(key)
        if any(_glob_match(segs, pat) for pat in pats):
            return True
    return False


def _age_ok(newest: int | None, hours: int | None, now_ns: int) -> bool:
    if hours is None:
        return True
    if newest is None:
        return False
    return now_ns - newest >= hours * _HOUR_NS


def _project_newest(tree: TreeView, project: DirNode, branch_id: int) -> int | None:
    values = [project.mtime_ns, project.own_files_newest_ns]
    values.extend(c.newest_mtime_ns for c in tree.children(project.id) if c.id != branch_id)
    known = [v for v in values if v is not None]
    return max(known) if known else None


def _dir_conditions(
    cr: CompiledRule,
    tree: TreeView,
    node: DirNode,
    now_ns: int,
    project: DirNode | None = None,
    branch_id: int | None = None,
) -> bool:
    c = cr.rule.conditions
    if c.min_size_mb is not None and node.alloc < c.min_size_mb * _MIB:
        return False
    if not _age_ok(node.newest_mtime_ns, c.min_age_hours, now_ns):
        return False
    if c.project_idle_days is not None:
        if project is None or branch_id is None:
            return False
        newest = _project_newest(tree, project, branch_id)
        if newest is None or now_ns - newest < c.project_idle_days * _DAY_NS:
            return False
    return True


def _file_conditions(cr: CompiledRule, f: FileNode, now_ns: int) -> bool:
    c = cr.rule.conditions
    if c.min_size_mb is not None and f.alloc < c.min_size_mb * _MIB:
        return False
    return _age_ok(f.mtime_ns, c.min_age_hours, now_ns)


def _not_root(tree: TreeView, node: DirNode) -> bool:
    return node.id != tree.root_id


def _match_path(
    tree: TreeView, cr: CompiledRule, now_ns: int
) -> tuple[list[Hit], list[RuleFailure]]:
    hits: list[Hit] = []
    rule = cr.rule
    for rp in cr.patterns:
        nodes, start = resolve_nodes(tree, rp)
        if start is not None and start.flags & DirFlags.REPARSE:
            return [], [
                RuleFailure(
                    rule.id,
                    rp.pattern.raw,
                    "reparse",
                    f"{rp.pattern.raw} -> {start.path}: a link or reparse point",
                )
            ]
        for node in nodes:
            if not cr.contains.empty and not cr.contains.present(tree, node.id):
                continue
            if rule.target is Target.CONTENTS:
                for child in tree.children(node.id):
                    if _dir_conditions(cr, tree, child, now_ns):
                        hits.append(Hit("dir", child.id, cr, cr.risk))
                for f in tree.dir_files(node.id):
                    if _file_conditions(cr, f, now_ns):
                        hits.append(Hit("file", f.id, cr, cr.risk))
            elif rule.unit is Unit.CHILD_DIRS:
                for child in tree.children(node.id):
                    if _dir_conditions(cr, tree, child, now_ns):
                        hits.append(Hit("dir", child.id, cr, cr.risk))
            elif _not_root(tree, node) and _dir_conditions(cr, tree, node, now_ns):
                hits.append(Hit("dir", node.id, cr, cr.risk))
    return hits, []


def _match_files(tree: TreeView, cr: CompiledRule, now_ns: int) -> list[Hit]:
    hits: list[Hit] = []
    for rp in cr.patterns:
        nodes, _ = resolve_nodes(tree, rp)
        for node in nodes:
            for f in tree.dir_files(node.id):
                if any(fnmatch.fnmatchcase(f.name_key, g) for g in cr.names) and _file_conditions(
                    cr, f, now_ns
                ):
                    hits.append(Hit("file", f.id, cr, cr.risk))
    return hits


def _project_of(tree: TreeView, node: DirNode, dir_name: tuple[str, ...]) -> DirNode | None:
    """The project folder for an artifact ``node`` named ``dir_name`` (1-2 segments)."""
    if node.name != dir_name[-1]:
        return None
    cur = tree.parent(node)
    if len(dir_name) == 2:
        if cur is None or cur.name != dir_name[0]:
            return None
        cur = tree.parent(cur)
    return cur


def _artifact_base(
    tree: TreeView, cr: CompiledRule, node: DirNode, *, need_tag: bool
) -> tuple[bool, DirNode | None]:
    """``(matched, project folder)`` for an artifact candidate ``node``: name, tag,
    project markers, ``outermost_only`` and ``exclude_ancestors`` (not the target checks)."""
    if not _not_root(tree, node):
        return False, None
    project: DirNode | None = None
    if cr.dir_names:
        for dn in cr.dir_names:
            project = _project_of(tree, node, dn)
            if project is not None:
                break
        else:
            return False, None  # no name matched, or the artifact has no project folder
    if need_tag and node.id not in tree.cachedir_tags:
        return False, None
    if not cr.markers.empty and (project is None or not cr.markers.present(tree, project.id)):
        return False, None
    if cr.rule.match.outermost_only:
        last = {dn[-1] for dn in cr.dir_names}
        if any(a.name in last for a in tree.ancestors(node)):
            return False, None
    if _excluded(tree, node, cr.excludes):
        return False, None
    return True, project


def _branch(tree: TreeView, node: DirNode, project: DirNode | None) -> DirNode:
    """The child of ``project`` that holds ``node`` (``node`` itself without a project)."""
    branch = node
    if project is not None:
        while branch.parent_id is not None and branch.parent_id != project.id:
            parent = tree.parent(branch)
            if parent is None:
                break
            branch = parent
    return branch


def _artifact_hits(
    tree: TreeView, cr: CompiledRule, node: DirNode, now_ns: int, *, need_tag: bool
) -> list[Hit]:
    """Hits for an artifact candidate: the folder itself, or each of its child folders
    with ``unit: child_dirs`` (``contains_any`` and the conditions apply to each item)."""
    matched, project = _artifact_base(tree, cr, node, need_tag=need_tag)
    if not matched:
        return []
    risk = cr.risk
    if not cr.boost.empty and (project is None or not cr.boost.present(tree, project.id)):
        risk = Risk.strictest([risk, Risk.REVIEW])
    # unit: child_dirs splits the folder into one item per child, except for a never
    # verdict: then the folder itself stays the target, so everything in it is covered
    # (also files directly in it), as before child_dirs was honoured here.
    children = cr.rule.unit is Unit.CHILD_DIRS and cr.risk is not Risk.NEVER
    targets = tree.children(node.id) if children else [node]
    hits: list[Hit] = []
    for target in targets:
        if not cr.contains.empty and not cr.contains.present(tree, target.id):
            continue
        branch = _branch(tree, target, project)
        if not _dir_conditions(cr, tree, target, now_ns, project, branch.id):
            continue
        hits.append(Hit("dir", target.id, cr, risk))
    return hits


def _match_marker_dirs(tree: TreeView, cr: CompiledRule, now_ns: int) -> list[Hit]:
    """``marker_dir``: every folder (not the scan root) holding a ``contains_any`` entry."""
    hits: list[Hit] = []
    for node in tree.ordered():
        if not _not_root(tree, node) or not cr.contains.present(tree, node.id):
            continue
        if _excluded(tree, node, cr.excludes):
            continue
        if _dir_conditions(cr, tree, node, now_ns):
            hits.append(Hit("dir", node.id, cr, cr.risk))
    return hits


def match_rule(
    tree: TreeView, cr: CompiledRule, now_ns: int
) -> tuple[list[Hit], list[RuleFailure]]:
    """Every target ``cr`` matches in ``tree``, and failures that disabled it."""
    kind = cr.rule.match.kind
    if kind is MatchKind.PATH:
        return _match_path(tree, cr, now_ns)
    if kind is MatchKind.FILE_PATTERN:
        return _match_files(tree, cr, now_ns), []
    if kind is MatchKind.MARKER_DIR:
        return _match_marker_dirs(tree, cr, now_ns), []
    hits: list[Hit] = []
    if kind is MatchKind.CACHEDIR_TAG:
        for did in sorted(tree.cachedir_tags):
            node = tree.dirs.get(did)
            if node is not None:
                hits.extend(_artifact_hits(tree, cr, node, now_ns, need_tag=True))
        return hits, []
    last = {dn[-1] for dn in cr.dir_names}
    for node in tree.ordered():
        if node.name in last:
            hits.extend(_artifact_hits(tree, cr, node, now_ns, need_tag=False))
    return hits, []


# --- what to load -------------------------------------------------------------------------------


def file_interest(
    tree: TreeView,
    compiled: list[CompiledRule],
    *,
    extra_names: frozenset[str] = frozenset(),
    extra_exts: frozenset[str] = frozenset(),
) -> FileInterest:
    """The files the rules (plus protection/sync markers given as extras) need loaded."""
    names: set[str] = {CACHEDIR_TAG_NAME, "id", *SYNC_MARKER_NAMES, *extra_names}
    exts: set[str] = set(extra_exts)
    dir_ids: set[int] = set()
    newest: set[int] = set()
    for cr in compiled:
        for mk in (cr.markers, cr.contains, cr.boost):
            names.update(mk.names)
            exts.update(mk.exts)
        rule = cr.rule
        if rule.match.kind is MatchKind.FILE_PATTERN or (
            rule.match.kind is MatchKind.PATH and rule.target is Target.CONTENTS
        ):
            for rp in cr.patterns:
                nodes, _ = resolve_nodes(tree, rp)
                dir_ids.update(n.id for n in nodes)
        if rule.conditions.project_idle_days is not None and cr.dir_names:
            last = {dn[-1] for dn in cr.dir_names}
            for node in tree.dirs.values():
                if node.name not in last:
                    continue
                for dn in cr.dir_names:
                    project = _project_of(tree, node, dn)
                    if project is not None:
                        newest.add(project.id)
    ascii_names = frozenset(n for n in names if n.isascii())
    return FileInterest(
        names=ascii_names,
        exts=frozenset(exts),
        name_globs=frozenset(SYNC_MARKER_GLOBS),
        dir_ids=frozenset(dir_ids),
        newest_dir_ids=frozenset(newest),
    )


def failure_notices(failures: list[RuleFailure]) -> list[Notice]:
    """One notice per (template, code), listing the rules it disabled."""
    grouped: dict[tuple[str, str], tuple[str, list[str]]] = {}
    for f in failures:
        entry = grouped.setdefault((f.template, f.code), (f.message, []))
        entry[1].append(f.rule_id)
    return [
        Notice(
            f"rule_disabled:{code}",
            f"{message}; disabled for this run: {', '.join(sorted(set(ids)))}",
        )
        for (_t, code), (message, ids) in sorted(grouped.items())
    ]
