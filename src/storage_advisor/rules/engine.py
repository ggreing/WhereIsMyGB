r"""The judge: one verdict per target from the layered model of DESIGN §6.1.

Layers, strictest first::

    [0] structural  (rules.structural)    never / explain_only / not selectable
    [1] protected   (rules.protected)     never / explain_only / not selectable
    [2] YAML rules  (rules.matchers)      strictest of all matched rules wins
    [4] unmatched residual                review, individually selectable only

:func:`judge` is pure over a :class:`~storage_advisor.rules.tree.TreeView`;
:func:`run_judgement` is the impure wrapper that loads the tree from scan.db and reads
``CACHEDIR.TAG`` signatures.

How targets are decided (implementation decisions are marked in DESIGN §6.1):

* **Merge.** All hits on one target merge: risk = strictest; ``default_selected`` only when
  every hit is ``safe`` + default-selected; action = strictest (``explain_only`` >
  ``native_command`` > ``trash``); ``requires_admin`` already demoted to ``explain_only``.
* **Generic yield.** A generic ``cachedir_tag`` hit (no ``dir_name``) is dropped when a
  specific *built-in* rule matches the same folder, an ancestor or a descendant: the
  specific rule is the informed verdict (e.g. per-model Hugging Face items stay separate
  instead of one likely-safe hub folder). User rules never trigger the yield, so they
  cannot loosen a built-in verdict this way. Generic matches are never ``bulk_ok``.
* **Subsumption.** A ``trash`` dir target swallows every target below it (one finding per
  removable unit); the swallowed hits still count for the merge (strictest wins, and the
  outer item is default-selected only if every inner item was). Advisory targets
  (``native_command`` / ``explain_only``) do not swallow anything; inside a ``trash``
  target they are folded like any other hit (their risk counts) and the outer item loses
  ``default_selected`` and ``bulk_ok``.
* **Protection.** Every folder below a protected folder or a ``risk: never`` rule target
  (also when that folder lies above the scan root) is covered by that finding: rule hits
  there are not emitted, except advisory hits, which are emitted as ``source=protected``
  findings so their guidance (e.g. Disk Cleanup for ``%WINDIR%\Temp``) is shown.
  Ancestors of protected items are never selectable (``block_reason='contains_protected'``).
* **Selectability** needs ``action=trash``, risk below ``never`` and none of:
  a target directly at a drive root (``drive_root_child``: the executor refuses those),
  reparse point, unstorable name, cloud placeholder (``CLOUD`` / ``CLOUD_DESCENDANT``),
  incomplete listing in the subtree (``DENIED``/``PARTIAL``/``EXCLUDED``/``NAME_LOSSY``),
  protected descendants. The scan root itself is never a rule target.
* **Sync roots** (DESIGN §6.5): inside one, risk = max(risk, review),
  ``default_selected=0``, ``sync_root=1``.
* ``bulk_ok`` = selectable rule finding with risk ``safe``/``likely_safe`` outside sync roots.
* **Reclaim**: ``reclaim_alloc`` = allocated minus the hard-link shared estimate
  (``agg_alloc - agg_shared_alloc``); ``shared_alloc`` = ``agg_shared_alloc``. M1 does not
  measure link counts yet, so the shared part is usually 0 and ``hardlink_role`` is only
  reported (best effort, see report notes).
* **Profiles found by layout** (``structural.discovered_profiles``) get the structural
  and protected profile entries too; if the context could not align the profile with the
  canonical tree keys (``JudgeContext.reconciled`` False) no rule or residual finding is
  emitted at all (fail closed).
* **Unmatched residual**: the deepest folders of at least :data:`UNMATCHED_MIN_ALLOC`
  allocated bytes whose whole subtree no other layer explains (no structural, protected
  or rule target in or above it). They never overlap each other or any other finding.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from storage_advisor.core import paths
from storage_advisor.core.models import (
    DirFlags,
    FileFlags,
    FindingAction,
    FindingRecord,
    FindingSource,
    Notice,
    Risk,
)
from storage_advisor.rules import keys
from storage_advisor.rules.context import JudgeContext
from storage_advisor.rules.matchers import (
    CompiledRule,
    Hit,
    RuleFailure,
    compile_rules,
    failure_notices,
    file_interest,
    glob_match,
    match_rule,
)
from storage_advisor.rules.model import MatchKind, Rule, Target, Unit
from storage_advisor.rules.protected import (
    PACKAGE_SOFT_EXTS,
    ProtectedSpec,
    build_protected,
    dir_protection,
    file_protection,
    in_package_tree,
)
from storage_advisor.rules.structural import (
    discovered_profiles,
    marker_sync_roots,
    structural_dirs,
)
from storage_advisor.rules.tree import (
    DirNode,
    FileNode,
    TreeView,
    load_dirs,
    load_files,
    read_cachedir_tags,
    read_head,
)

__all__ = [
    "DRIVE_ROOT_CHILD",
    "UNMATCHED_MIN_ALLOC",
    "InvariantError",
    "Judgement",
    "RiskTotals",
    "judge",
    "run_judgement",
    "validate_record",
]

#: Folders below this allocated size are never reported as unmatched residue (1 GiB).
UNMATCHED_MIN_ALLOC = 1 << 30
#: ``block_reason`` of a folder target directly at a drive root (``D:\Games``):
#: the executor refuses drive roots and their direct children (DESIGN §7.1 step 3), so
#: the plan never offers them (ADR-0011).
DRIVE_ROOT_CHILD = "drive_root_child"

_INCOMPLETE = int(DirFlags.DENIED | DirFlags.PARTIAL | DirFlags.EXCLUDED | DirFlags.NAME_LOSSY)
_CLOUD_DIR = int(DirFlags.CLOUD | DirFlags.CLOUD_DESCENDANT)
_ACTION_ORDER = {
    FindingAction.TRASH: 0,
    FindingAction.NATIVE_COMMAND: 1,
    FindingAction.EXPLAIN_ONLY: 2,
}
_NEVER_REASON = "rule:never"

type _Target = tuple[str, int]


class InvariantError(AssertionError):
    """A finding would violate the verdict invariants (a bug in the engine)."""


@dataclass(frozen=True, slots=True)
class RiskTotals:
    count: int = 0
    reclaim: int = 0
    selectable: int = 0
    default_selected_reclaim: int = 0


@dataclass(frozen=True, slots=True)
class Judgement:
    records: list[FindingRecord]
    notices: list[Notice] = field(default_factory=list)
    totals: dict[str, RiskTotals] = field(default_factory=dict)
    """Per risk over rule/unmatched ``trash`` findings (non-overlapping)."""
    structural: int = 0
    protected: int = 0
    advisory: int = 0
    """Rule findings shown as guidance only (native commands, explain-only)."""


def validate_record(r: FindingRecord) -> None:
    """Raise :class:`InvariantError` if ``r`` breaks a DESIGN §5.3 CHECK or §6.1 invariant."""
    problems: list[str] = []
    if r.target_kind not in ("dir", "file"):
        problems.append("target_kind")
    if r.selectable and r.action != FindingAction.TRASH:
        problems.append("selectable needs action=trash")
    if r.default_selected and not (
        r.selectable and r.risk == Risk.SAFE and r.source == FindingSource.RULE and not r.sync_root
    ):
        problems.append("default_selected needs a selectable safe rule finding outside sync roots")
    if r.source in (FindingSource.STRUCTURAL, FindingSource.PROTECTED) and not (
        r.risk == Risk.NEVER and not r.selectable and r.action == FindingAction.EXPLAIN_ONLY
    ):
        problems.append("structural/protected must be never/explain_only/not selectable")
    if r.source in (FindingSource.UNMATCHED, FindingSource.DUPLICATE) and not (
        r.risk == Risk.REVIEW and not r.default_selected
    ):
        problems.append("unmatched/duplicate must be review and not default-selected")
    if r.sync_root and not (r.risk in (Risk.REVIEW, Risk.NEVER) and not r.default_selected):
        problems.append("sync_root needs review/never and no default selection")
    if r.bulk_ok and r.source != FindingSource.RULE:
        problems.append("bulk_ok needs source=rule")
    if r.risk == Risk.NEVER and r.selectable:
        problems.append("risk never is never selectable")
    if r.bulk_ok and not r.selectable:
        problems.append("bulk_ok needs selectable")
    if r.reclaim_alloc < 0 or r.shared_alloc < 0:
        problems.append("negative size")
    if problems:
        raise InvariantError(f"finding {r.target_kind}:{r.target_id}: {'; '.join(problems)}")


# --- passes -------------------------------------------------------------------------------------


def sync_dirs(tree: TreeView, ctx: JudgeContext, tops: set[int]) -> set[int]:
    """Folders at or below a sync root (flag, marker or context key), top-down."""
    root_in_sync = False
    if tree.root_id is not None:
        rk = tree.dirs[tree.root_id].key
        root_in_sync = any(paths.is_same_or_ancestor(s, rk) for s in ctx.sync_root_keys)
    sync_keys = set(ctx.sync_root_keys)
    inside: set[int] = set()
    for d in tree.ordered():
        if (
            d.id in tops
            or d.flags & DirFlags.CLOUD_TAGGED
            or d.key in sync_keys
            or (d.parent_id in inside)
            or (d.id == tree.root_id and root_in_sync)
        ):
            inside.add(d.id)
    return inside


def _sync_tops(tree: TreeView, ctx: JudgeContext) -> set[int]:
    tops = marker_sync_roots(tree)
    tops.update(d.id for d in tree.dirs.values() if d.flags & DirFlags.CLOUD_TAGGED)
    for k in ctx.sync_root_keys:
        did = tree.by_key.get(k)
        if did is not None:
            tops.add(did)
    return tops


@dataclass(slots=True)
class _Protection:
    self_dirs: dict[int, str] = field(default_factory=dict)
    """Folder -> reason (protected list or never rule) for folders that protect themselves."""
    covered: dict[int, tuple[str, int]] = field(default_factory=dict)
    """Folder -> (reason, id of the protecting folder; -1 above the scan root)."""
    files: dict[int, str] = field(default_factory=dict)
    """Loaded protected files (and never-rule file targets) -> reason."""
    contains: set[int] = field(default_factory=set)
    """Folders with a protected folder/file strictly below them."""
    incomplete: set[int] = field(default_factory=set)
    """Folders whose subtree (themselves included) was not completely listed."""


def _protection(
    tree: TreeView,
    spec: ProtectedSpec,
    never_dirs: set[int],
    never_files: set[int],
    never_above: bool = False,
) -> _Protection:
    p = _Protection()
    inherited_root: tuple[str, int] | None = (_NEVER_REASON, -1) if never_above else None
    if tree.root_id is not None:
        root = tree.dirs[tree.root_id]
        for anc in keys.ancestor_keys(root.key):
            name = keys.split_key(anc)[-1]
            reason = dir_protection(anc, name, keys.depth(anc) == 1, spec)
            if reason is not None and inherited_root is None:
                inherited_root = (reason, -1)
    for d in tree.ordered():
        reason = dir_protection(d.key, d.name, keys.depth(d.key) == 1, spec)
        if reason is None and d.id in never_dirs:
            reason = _NEVER_REASON
        if reason is not None:
            p.self_dirs[d.id] = reason
        parent_cov = p.covered.get(d.parent_id) if d.parent_id is not None else None
        if d.id == tree.root_id and inherited_root is not None:
            parent_cov = inherited_root
        if parent_cov is not None:
            p.covered[d.id] = parent_cov
        elif reason is not None:
            p.covered[d.id] = (reason, d.id)
    for f in tree.files.values():
        parent = tree.dirs.get(f.dir_id)
        if parent is None:
            continue
        reason = file_protection(f.name_key, f.ext, keys.is_drive_root_key(parent.key), spec)
        if reason is None and f.id in never_files:
            reason = _NEVER_REASON
        if reason is not None:
            p.files[f.id] = reason
    files_by_dir: dict[int, bool] = {}
    package_tree: dict[int, bool] = {}
    for fid in p.files:
        f = tree.files[fid]
        if f.ext in PACKAGE_SOFT_EXTS and p.files[fid] != _NEVER_REASON:
            # A key file shipped inside a package tree stays protected itself but does
            # not block its ancestors (DESIGN §6.6).
            soft = package_tree.get(f.dir_id)
            if soft is None:
                soft = package_tree[f.dir_id] = in_package_tree(tree, f.dir_id)
            if soft:
                continue
        files_by_dir[f.dir_id] = True
    for d in reversed(tree.ordered()):
        if d.flags & _INCOMPLETE:
            p.incomplete.add(d.id)
        if files_by_dir.get(d.id):
            p.contains.add(d.id)
        parent = tree.parent(d)
        if parent is None:
            continue
        if d.id in p.self_dirs or d.id in p.contains:
            p.contains.add(parent.id)
        if d.id in p.incomplete:
            p.incomplete.add(parent.id)
    return p


def _target_dir(tree: TreeView, t: _Target) -> DirNode:
    kind, tid = t
    return tree.dirs[tid] if kind == "dir" else tree.dirs[tree.files[tid].dir_id]


def _dir_chain(tree: TreeView, t: _Target) -> Iterable[DirNode]:
    """Proper ancestors of a target, nearest first (a file's folder comes first)."""
    kind, tid = t
    if kind == "file":
        d = tree.dirs[tree.files[tid].dir_id]
        yield d
        yield from tree.ancestors(d)
    else:
        yield from tree.ancestors(tree.dirs[tid])


@dataclass(slots=True)
class _Merged:
    hits: list[Hit]
    folded: list[Hit] = field(default_factory=list)
    no_bulk: bool = False
    """An advisory target was folded in: never bulk-selectable."""

    @property
    def bulk_allowed(self) -> bool:
        return not self.no_bulk and all(h.rule.bulk_allowed for h in self.all_hits)

    @property
    def all_hits(self) -> list[Hit]:
        return self.hits + self.folded

    @property
    def risk(self) -> Risk:
        return Risk.strictest(h.risk for h in self.all_hits)

    @property
    def action(self) -> FindingAction:
        return max((h.rule.action for h in self.hits), key=_ACTION_ORDER.__getitem__)

    @property
    def advisory(self) -> bool:
        return self.action is not FindingAction.TRASH

    @property
    def default_selected(self) -> bool:
        return all(h.rule.default_selected and h.risk is Risk.SAFE for h in self.all_hits)

    def rule_ids(self) -> list[str]:
        ordered = sorted(self.hits, key=lambda h: (-h.risk.strictness, h.rule.id))
        ids = [h.rule.id for h in ordered] + [h.rule.id for h in self.folded]
        return list(dict.fromkeys(ids))


def _is_builtin_specific(h: Hit) -> bool:
    return not h.rule.rule.is_generic and h.rule.rule.is_builtin


def _apply_generic_yield(tree: TreeView, merged: dict[_Target, _Merged]) -> None:
    specific: set[int] = set()
    for t, m in merged.items():
        if t[0] == "dir" and any(_is_builtin_specific(h) for h in m.hits):
            specific.add(t[1])
            m.hits = [h for h in m.hits if not h.rule.rule.is_generic]
    above_specific: set[int] = set()
    for sid in specific:
        above_specific.update(a.id for a in tree.ancestors(tree.dirs[sid]))
    for t in list(merged):
        m = merged[t]
        if t[0] != "dir" or not any(h.rule.rule.is_generic for h in m.hits):
            continue
        if any(_is_builtin_specific(h) for h in m.hits):
            continue
        node = tree.dirs[t[1]]
        if t[1] in above_specific or any(a.id in specific for a in tree.ancestors(node)):
            del merged[t]


# --- judge ---------------------------------------------------------------------------------------


def judge(
    tree: TreeView,
    compiled: list[CompiledRule],
    ctx: JudgeContext,
    *,
    failures: Iterable[RuleFailure] = (),
    unmatched_min_alloc: int = UNMATCHED_MIN_ALLOC,
) -> Judgement:
    """Compute one finding per target (see module docstring). Pure."""
    all_failures = list(failures)
    extra_notices: list[Notice] = []
    if not ctx.reconciled:
        compiled = []
        unmatched_min_alloc = -1
        extra_notices.append(
            Notice(
                "profile_unreconciled",
                "the user profile could not be matched with the scanned paths; only "
                "protected and structural items are shown",
            )
        )
    hits: list[Hit] = []
    for cr in compiled:
        rule_hits, rule_failures = match_rule(tree, cr, ctx.now_ns)
        hits.extend(rule_hits)
        all_failures.extend(rule_failures)
    merged: dict[_Target, _Merged] = {}
    for h in hits:
        merged.setdefault((h.kind, h.target_id), _Merged([])).hits.append(h)
    _apply_generic_yield(tree, merged)

    profiles = discovered_profiles(tree) - {ctx.profile_key}
    spec = build_protected(ctx, profiles)
    tops = _sync_tops(tree, ctx)
    structural = structural_dirs(tree, ctx, tops, profiles)
    in_sync = sync_dirs(tree, ctx, tops)
    never_dirs = {t[1] for t, m in merged.items() if t[0] == "dir" and m.risk is Risk.NEVER}
    never_files = {t[1] for t, m in merged.items() if t[0] == "file" and m.risk is Risk.NEVER}
    never_above = _never_covers_root(tree, compiled)
    prot = _protection(tree, spec, never_dirs, never_files, never_above)

    records: list[FindingRecord] = []
    covered_dirs: set[int] = set()
    n_structural = n_protected = n_advisory = 0

    def rule_ids_of(t: _Target) -> str | None:
        m = merged.get(t)
        return None if m is None else json.dumps(m.rule_ids())

    # [0] structural
    for did in sorted(structural):
        d = tree.dirs[did]
        records.append(
            FindingRecord(
                tree.scan_id,
                "dir",
                did,
                FindingSource.STRUCTURAL.value,
                rule_ids_of(("dir", did)),
                Risk.NEVER.value,
                FindingAction.EXPLAIN_ONLY.value,
                0,
                0,
                int(did in in_sync),
                0,
                d.exclusive_alloc,
                d.shared,
                "structural",
            )
        )
        n_structural += 1

    # [1] protected (top-most protected folders and protected files outside them)
    for did, reason in sorted(prot.self_dirs.items()):
        if did in structural or prot.covered.get(did, (None, did))[1] != did:
            continue
        if reason == _NEVER_REASON:
            continue  # emitted as a rule finding below
        d = tree.dirs[did]
        records.append(
            FindingRecord(
                tree.scan_id,
                "dir",
                did,
                FindingSource.PROTECTED.value,
                rule_ids_of(("dir", did)),
                Risk.NEVER.value,
                FindingAction.EXPLAIN_ONLY.value,
                0,
                0,
                int(did in in_sync),
                0,
                d.exclusive_alloc,
                d.shared,
                reason,
            )
        )
        covered_dirs.add(did)
        n_protected += 1
    for fid, reason in sorted(prot.files.items()):
        f = tree.files[fid]
        if f.dir_id in prot.covered or reason == _NEVER_REASON:
            continue
        records.append(
            FindingRecord(
                tree.scan_id,
                "file",
                fid,
                FindingSource.PROTECTED.value,
                rule_ids_of(("file", fid)),
                Risk.NEVER.value,
                FindingAction.EXPLAIN_ONLY.value,
                0,
                0,
                int(f.dir_id in in_sync),
                0,
                *_file_sizes(f),
                reason,
            )
        )
        n_protected += 1

    # [2] rule targets
    candidates: dict[_Target, _Merged] = {}
    for t, m in merged.items():
        kind, tid = t
        if kind == "dir" and (tid in structural):
            continue
        if kind == "dir" and tid in prot.self_dirs and prot.self_dirs[tid] != _NEVER_REASON:
            continue
        if kind == "file" and tid in prot.files and prot.files[tid] != _NEVER_REASON:
            continue
        cov = _covering(tree, t, prot)
        if cov is not None and not (kind == "dir" and cov[1] == tid):
            if m.advisory and cov[0] != _NEVER_REASON:
                d = _target_dir(tree, t)
                size = (
                    (d.exclusive_alloc, d.shared) if kind == "dir" else _file_sizes(tree.files[tid])
                )
                records.append(
                    FindingRecord(
                        tree.scan_id,
                        kind,
                        tid,
                        FindingSource.PROTECTED.value,
                        json.dumps(m.rule_ids()),
                        Risk.NEVER.value,
                        FindingAction.EXPLAIN_ONLY.value,
                        0,
                        0,
                        int(d.id in in_sync),
                        0,
                        *size,
                        cov[0],
                    )
                )
                n_protected += 1
            continue
        candidates[t] = m

    trash_dirs = {t[1] for t, m in candidates.items() if t[0] == "dir" and not m.advisory}
    never_cover = {t[1] for t, m in candidates.items() if t[0] == "dir" and m.risk is Risk.NEVER}
    emitted: dict[_Target, _Merged] = {}
    for t in sorted(candidates, key=lambda x: (x[0] != "dir", _depth_of(tree, x), x[1])):
        m = candidates[t]
        outer: int | None = None
        for anc in _dir_chain(tree, t):
            if anc.id in trash_dirs or anc.id in never_cover:
                outer = anc.id
        if outer is not None:
            host = emitted.get(("dir", outer))
            if host is not None:
                host.folded.extend(m.all_hits)
                if m.advisory:
                    host.no_bulk = True
            continue
        emitted[t] = m

    for t in sorted(emitted):
        m = emitted[t]
        kind, tid = t
        node = _target_dir(tree, t)
        risk = m.risk
        action = m.action
        if risk is Risk.NEVER:
            action = FindingAction.EXPLAIN_ONLY
        sync = node.id in in_sync
        if kind == "dir":
            block = _dir_block(node, prot)
            reclaim, shared = node.exclusive_alloc, node.shared
            covered_dirs.add(tid)
        else:
            f = tree.files[tid]
            block = _file_block(f)
            reclaim, shared = _file_sizes(f)
        if block is None and any(h.rule.rule.requires_admin for h in m.hits):
            block = "requires_admin"
        selectable = action is FindingAction.TRASH and risk is not Risk.NEVER and block is None
        if sync:
            risk = Risk.strictest([risk, Risk.REVIEW])
        default_selected = selectable and m.default_selected and risk is Risk.SAFE and not sync
        bulk_ok = (
            selectable and risk in (Risk.SAFE, Risk.LIKELY_SAFE) and not sync and m.bulk_allowed
        )
        if action is not FindingAction.TRASH:
            n_advisory += 1
        records.append(
            FindingRecord(
                tree.scan_id,
                kind,
                tid,
                FindingSource.RULE.value,
                json.dumps(m.rule_ids()),
                risk.value,
                action.value,
                int(selectable),
                int(default_selected),
                int(sync),
                int(bulk_ok),
                reclaim,
                shared,
                block,
            )
        )

    # [4] unmatched residual
    if unmatched_min_alloc >= 0:
        records.extend(
            _unmatched(tree, structural, prot, covered_dirs, emitted, in_sync, unmatched_min_alloc)
        )

    for r in records:
        validate_record(r)
    return Judgement(
        records=records,
        notices=[*extra_notices, *failure_notices(all_failures)],
        totals=_totals(records),
        structural=n_structural,
        protected=n_protected,
        advisory=n_advisory,
    )


def _never_covers_root(tree: TreeView, compiled: list[CompiledRule]) -> bool:
    """A ``risk: never`` rule covers the scan root or one of its ancestors (folders the
    tree does not hold, so ``match_rule`` cannot see them). Markers and conditions are
    ignored here: erring on the strict side."""
    if tree.root_id is None:
        return False
    root_key = tree.dirs[tree.root_id].key
    candidates = [keys.split_key(root_key)]
    candidates.extend(keys.split_key(a) for a in keys.ancestor_keys(root_key))
    for cr in compiled:
        if cr.risk is not Risk.NEVER:
            continue
        kind = cr.rule.match.kind
        if kind is MatchKind.PATH:
            children = cr.rule.target is Target.CONTENTS or cr.rule.unit is Unit.CHILD_DIRS
            for rp in cr.patterns:
                pat = keys.split_key(rp.base_key) + rp.segments
                if children:
                    pat = (*pat, "*")
                if any(glob_match(segs, pat) for segs in candidates):
                    return True
        elif kind in (MatchKind.PROJECT_ARTIFACT, MatchKind.CACHEDIR_TAG):
            # The matched folder on the root's path covers the root; with unit: child_dirs a
            # root inside one of its children is covered by the same test (the folder is
            # one of the root's ancestors), and so is a scan of the folder itself.
            for dn in cr.dir_names:
                for segs in candidates:
                    if len(segs) > len(dn) and segs[-len(dn) :] == dn:
                        return True
        elif kind is MatchKind.MARKER_DIR:
            # The schema and overrides never let a marker_dir rule be never (its markers
            # cannot be seen above the scan root). Defence in depth: a root that holds the
            # marker itself is covered.
            if cr.contains.present(tree, tree.root_id):
                return True
    return False


def _depth_of(tree: TreeView, t: _Target) -> int:
    return keys.depth(_target_dir(tree, t).key) + (1 if t[0] == "file" else 0)


def _covering(tree: TreeView, t: _Target, prot: _Protection) -> tuple[str, int] | None:
    """The protection covering target ``t`` (for a folder: itself or an ancestor)."""
    kind, tid = t
    did = tid if kind == "dir" else tree.files[tid].dir_id
    return prot.covered.get(did)


def _file_sizes(f: FileNode) -> tuple[int, int]:
    if f.flags & FileFlags.HARDLINKED:
        return 0, f.alloc
    return f.alloc, 0


def _dir_block(d: DirNode, prot: _Protection) -> str | None:
    if d.flags & DirFlags.REPARSE:
        return "reparse_point"
    if d.flags & DirFlags.NAME_LOSSY:
        return "name_not_unicode"
    if d.flags & _CLOUD_DIR:
        return "cloud_placeholder"
    if d.id in prot.incomplete:
        return "incomplete_listing"
    if d.id in prot.contains:
        return "contains_protected"
    if keys.depth(d.key) <= 1:
        return DRIVE_ROOT_CHILD
    return None


def _file_block(f: FileNode) -> str | None:
    # No rule can target a file directly at a drive root (patterns rooted at a drive root
    # are refused at compile time), so ``drive_root_child`` is a folder-only reason.
    if f.flags & (FileFlags.REPARSE | FileFlags.REPARSE_NONLINK):
        return "reparse_point"
    if f.flags & FileFlags.NAME_LOSSY:
        return "name_not_unicode"
    if f.flags & FileFlags.CLOUD:
        return "cloud_placeholder"
    return None


def _unmatched(
    tree: TreeView,
    structural: set[int],
    prot: _Protection,
    covered_dirs: set[int],
    emitted: dict[_Target, _Merged],
    in_sync: set[int],
    threshold: int,
) -> list[FindingRecord]:
    explained: set[int] = set(covered_dirs) | set(prot.covered)
    for t in emitted:
        if t[0] == "dir":
            explained.add(t[1])
    dirty: set[int] = set()  # has an explained folder or file strictly below
    for t in emitted:
        if t[0] == "file":
            dirty.add(tree.files[t[1]].dir_id)
    for fid in prot.files:
        dirty.add(tree.files[fid].dir_id)
    ordered = tree.ordered()
    inside: set[int] = set()
    for d in ordered:  # top-down: inside an explained folder
        if d.id in explained or (d.parent_id is not None and d.parent_id in inside):
            inside.add(d.id)
    eligible: set[int] = set()
    for d in reversed(ordered):
        parent = tree.parent(d)
        if d.id in inside or d.id in dirty:
            if parent is not None:
                dirty.add(parent.id)
            continue
        if d.id not in structural and d.id != tree.root_id and d.alloc >= threshold:
            eligible.add(d.id)
    out: list[FindingRecord] = []
    for did in sorted(eligible):
        d = tree.dirs[did]
        if any(c in eligible for c in d.children):
            continue
        block = _dir_block(d, prot)
        out.append(
            FindingRecord(
                tree.scan_id,
                "dir",
                did,
                FindingSource.UNMATCHED.value,
                None,
                Risk.REVIEW.value,
                FindingAction.TRASH.value,
                int(block is None),
                0,
                int(did in in_sync),
                0,
                d.exclusive_alloc,
                d.shared,
                block,
            )
        )
    return out


def _totals(records: list[FindingRecord]) -> dict[str, RiskTotals]:
    acc: dict[str, list[int]] = {r.value: [0, 0, 0, 0] for r in Risk}
    for r in records:
        if r.source not in (FindingSource.RULE, FindingSource.UNMATCHED):
            continue
        if r.action != FindingAction.TRASH:
            continue
        a = acc[r.risk]
        a[0] += 1
        a[1] += r.reclaim_alloc
        a[2] += r.selectable
        if r.default_selected:
            a[3] += r.reclaim_alloc
    return {k: RiskTotals(*v) for k, v in acc.items()}


# --- impure wrapper ------------------------------------------------------------------------------


def run_judgement(
    conn: sqlite3.Connection,
    scan_id: int,
    rules: Iterable[Rule],
    ctx: JudgeContext,
    *,
    extra_notices: Iterable[Notice] = (),
    tag_reader: Callable[[str, int], bytes | None] = read_head,
    unmatched_min_alloc: int = UNMATCHED_MIN_ALLOC,
) -> Judgement:
    """Load the tree of ``scan_id`` from ``conn`` (aggregated already) and judge it."""
    tree = load_dirs(conn, scan_id)
    compiled, failures = compile_rules(list(rules), ctx)
    spec = build_protected(ctx)
    interest = file_interest(
        tree, compiled, extra_names=spec.interest_names, extra_exts=spec.interest_exts
    )
    load_files(conn, tree, interest)
    in_sync = sync_dirs(tree, ctx, _sync_tops(tree, ctx))
    read_cachedir_tags(tree, skip_dir=lambda d: d.id in in_sync, reader=tag_reader)
    result = judge(tree, compiled, ctx, failures=failures, unmatched_min_alloc=unmatched_min_alloc)
    if extra_notices:
        return Judgement(
            records=result.records,
            notices=[*extra_notices, *result.notices],
            totals=result.totals,
            structural=result.structural,
            protected=result.protected,
            advisory=result.advisory,
        )
    return result
