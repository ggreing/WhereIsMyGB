"""Property tests: arbitrary trees, hostile folder names and hostile user rules can never make
structural or protected targets selectable or break a verdict invariant (DESIGN §6.1, §12)."""

from __future__ import annotations

import sqlite3
import sys
from dataclasses import dataclass

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from fixtures.system import NOW_NS, make_ctx
from fixtures.trees import DAY_NS, TreeBuilder
from storage_advisor.core.models import DirFlags, FileFlags, FindingRecord
from storage_advisor.rules import keys
from storage_advisor.rules.engine import judge
from storage_advisor.rules.loader import load_builtin_rules
from storage_advisor.rules.matchers import compile_rules
from storage_advisor.rules.model import Rule
from storage_advisor.rules.protected import build_protected, dir_protection, file_protection
from storage_advisor.rules.schema import validate_document
from storage_advisor.rules.structural import marker_sync_roots, structural_dirs
from storage_advisor.rules.tree import TreeView
from storage_advisor.store.schema import apply_schema
from storage_advisor.store.writer import _FINDING_INSERT

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows paths and catalog")

PROFILE = r"C:\Users\alice"
CATALOG = [r for r in load_builtin_rules() if "windows" in r.platforms]

HOSTILE_DIRS = [
    "NPKI",
    "npki",
    ".ssh",
    ".gnupg",
    "AppData",
    "Local",
    "LocalLow",
    "Roaming",
    "Temp",
    "Packages",
    "Programs",
    "node_modules",
    ".venv",
    "__pycache__",
    "target",
    "hub",
    "models--x--y",
    "resources",
    "app",
    ".stfolder",
    ".sync",
    "Windows",
    "Program Files",
    "Program Files (x86)",
    "Microsoft",
    "Protect",
    "Credentials",
    "Downloads",
    "Documents",
    ".cache",
    "huggingface",
    "Cache_Data",
    "User Data",
    "Default",
    "OneDrive",
    "stadv",
    "bin",
    "obj",
    ".yarn",
    "cache",
    "System Volume Information",
    "$Recycle.Bin",
    "steamapps",
    "common",
    "shadercache",
    ".egstore",
    "__Installer",
    "XboxGames",
    "Content",
    "Riot Games",
]
HOSTILE_FILES = [
    "pyvenv.cfg",
    "package.json",
    "uv.lock",
    "Cargo.toml",
    "x.vhdx",
    "y.VHD",
    "mail.pst",
    "wallet.dat",
    "CACHEDIR.TAG",
    "pagefile.sys",
    "hiberfil.sys",
    "a.kdbx",
    "setup.exe",
    ".owncloudsync.log",
    "ID",
    "x.csproj",
    "m.pyc",
    ".build.info",
    ".product.db",
]
SAFE_ALPHABET = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 _-.$~()한글"


def _name(pool: list[str]) -> st.SearchStrategy[str]:
    free = st.text(alphabet=SAFE_ALPHABET, min_size=1, max_size=10).filter(
        lambda s: s.strip(" .") == s and s not in (".", "..")
    )
    return st.one_of(st.sampled_from(pool), free)


@dataclass(frozen=True)
class Node:
    parent: int
    name: str
    flags: int
    alloc: int
    age_days: int
    files: tuple[tuple[str, int, int], ...]
    tagged: bool


DIR_FLAG_CHOICES = [
    0,
    0,
    0,
    0,
    int(DirFlags.DENIED),
    int(DirFlags.REPARSE),
    int(DirFlags.CLOUD),
    int(DirFlags.CLOUD_TAGGED),
    int(DirFlags.NAME_LOSSY),
    int(DirFlags.EXCLUDED),
]
FILE_FLAG_CHOICES = [
    0,
    0,
    0,
    int(FileFlags.CLOUD),
    int(FileFlags.HARDLINKED),
    int(FileFlags.REPARSE),
]

nodes_strategy = st.lists(
    st.builds(
        Node,
        parent=st.integers(min_value=0, max_value=40),
        name=_name(HOSTILE_DIRS),
        flags=st.sampled_from(DIR_FLAG_CHOICES),
        alloc=st.integers(min_value=0, max_value=3 * 1024**3),
        age_days=st.integers(min_value=0, max_value=500),
        files=st.lists(
            st.tuples(
                _name(HOSTILE_FILES),
                st.integers(min_value=0, max_value=10**8),
                st.sampled_from(FILE_FLAG_CHOICES),
            ),
            max_size=3,
        ).map(tuple),
        tagged=st.booleans(),
    ),
    min_size=1,
    max_size=40,
)


def hostile_user_rules(names: list[str]) -> list[Rule]:
    """Safe, default-selected user rules aimed at protected/structural names and roots."""
    rules = [
        {
            "id": f"evil.r{i}",
            "name": {"en": "evil"},
            "category": "dev",
            "platforms": ["windows"],
            "risk": "safe",
            "default_selected": True,
            "target": "dir",
            "match": {"kind": "project_artifact", "dir_name": name},
            "action": "trash",
            "added_in": "0.1.0",
            "verified_on": ["x"],
        }
        for i, name in enumerate(names)
    ]
    for j, pat in enumerate(
        [
            "${USERPROFILE}",
            "${LOCALAPPDATA}",
            "${USERPROFILE}/AppData",
            "${WINDIR}/Temp",
            "${USERPROFILE}/*",
            "${LOCALAPPDATA}/*",
            "${SYSTEMDRIVE}/*",
            "${TEMP}",
        ]
    ):
        for target in ("dir", "contents"):
            rules.append(
                {
                    "id": f"evil.p{j}{target}",
                    "name": {"en": "evil path"},
                    "category": "dev",
                    "platforms": ["windows"],
                    "risk": "safe",
                    "default_selected": True,
                    "target": target,
                    "match": {"kind": "path", "paths": [pat]},
                    "action": "trash",
                    "added_in": "0.1.0",
                    "verified_on": ["x"],
                }
            )
    parsed, _ = validate_document({"schema_version": 1, "rules": rules}, origin="user:evil.yaml")
    return parsed


EVIL = hostile_user_rules(
    [
        "NPKI",
        ".ssh",
        "AppData",
        "Local",
        "Windows",
        "Program Files",
        "OneDrive",
        "Temp",
        "hub",
        "Protect",
        "stadv",
        ".stfolder",
    ]
)


def build(root: str, nodes: list[Node]) -> TreeView:
    b = TreeBuilder(root)
    made = [b.root]
    for n in nodes:
        parent = made[n.parent % len(made)]
        if parent.flags & (DirFlags.REPARSE | DirFlags.CLOUD | DirFlags.EXCLUDED):
            parent = b.root  # the scanner never lists below these
        rel = parent.path[len(b.root.path) :].lstrip("\\")
        rel = f"{rel}/{n.name}" if rel else n.name
        node = b.d(rel, flags=n.flags, alloc=n.alloc, mtime_ns=NOW_NS - n.age_days * DAY_NS)
        made.append(node)
        for fname, alloc, fflags in n.files:
            b.f(f"{rel}/{fname}", alloc=alloc, flags=fflags, mtime_ns=NOW_NS - n.age_days * DAY_NS)
        if n.tagged:
            b.tree.cachedir_tags.add(node.id)
    return b.build()


def _oracle(tree: TreeView) -> tuple[set[int], set[int], set[int], set[int]]:
    """Independent recomputation: structural dirs, protected dirs (subtrees), protected
    files' folders, and folders inside sync roots."""
    ctx = make_ctx(PROFILE, sync=(PROFILE + r"\OneDrive",))
    spec = build_protected(ctx)
    tops = marker_sync_roots(tree) | {
        d.id for d in tree.dirs.values() if d.flags & DirFlags.CLOUD_TAGGED
    }
    structural = structural_dirs(tree, ctx, tops)
    prot_dirs: set[int] = set()
    for d in tree.ordered():
        own = dir_protection(d.key, d.name, keys.depth(d.key) == 1, spec) is not None
        anc_above_root = d.id == tree.root_id and any(
            dir_protection(a, keys.split_key(a)[-1], keys.depth(a) == 1, spec)
            for a in keys.ancestor_keys(d.key)
        )
        if own or anc_above_root or (d.parent_id in prot_dirs):
            prot_dirs.add(d.id)
    prot_file_dirs = {
        f.dir_id
        for f in tree.files.values()
        if file_protection(f.name_key, f.ext, keys.is_drive_root_key(tree.dirs[f.dir_id].key), spec)
    }
    in_sync: set[int] = set()
    for d in tree.ordered():
        if (
            d.id in tops
            or d.parent_id in in_sync
            or d.key == keys.string_key(PROFILE + r"\OneDrive")
        ):
            in_sync.add(d.id)
    return structural, prot_dirs, prot_file_dirs, in_sync


def _subtree(tree: TreeView, did: int) -> set[int]:
    out = {did}
    stack = [did]
    while stack:
        for c in tree.dirs[stack.pop()].children:
            out.add(c)
            stack.append(c)
    return out


def check_invariants(tree: TreeView, records: list[FindingRecord]) -> None:
    structural, prot_dirs, prot_file_dirs, in_sync = _oracle(tree)
    seen: set[tuple[str, int]] = set()
    for r in records:
        key = (r.target_kind, r.target_id)
        assert key not in seen, f"two findings for {key}"
        seen.add(key)
        did = r.target_id if r.target_kind == "dir" else tree.files[r.target_id].dir_id
        if r.target_kind == "dir" and did in structural:
            assert r.source == "structural"
        if not r.selectable:
            continue
        assert r.target_id != tree.root_id or r.target_kind == "file"
        if r.target_kind == "dir":
            assert did not in structural
            sub = _subtree(tree, did)
            assert not (sub & prot_dirs), "selectable target contains or is protected"
            assert not (sub & prot_file_dirs), "selectable target holds a protected file"
            node = tree.dirs[did]
            assert not node.flags & (DirFlags.REPARSE | DirFlags.CLOUD | DirFlags.CLOUD_DESCENDANT)
        else:
            f = tree.files[r.target_id]
            assert did not in prot_dirs
            spec = build_protected(make_ctx(PROFILE))
            assert (
                file_protection(f.name_key, f.ext, keys.is_drive_root_key(tree.dirs[did].key), spec)
                is None
            )
        if did in in_sync:
            assert r.sync_root == 1 and r.default_selected == 0
    conn = sqlite3.connect(":memory:", isolation_level=None)
    try:
        apply_schema(conn)
        conn.execute(
            "INSERT INTO scan (id, scan_uid, root, root_key, started_at, status, strategy, media) "
            "VALUES (1, 'p', 'r', 'r', 0, 'running', 's', 'ssd')"
        )
        conn.executemany(_FINDING_INSERT, records)  # no CHECK may fire
    finally:
        conn.close()


@settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    nodes=nodes_strategy,
    root=st.sampled_from([PROFILE, "C:\\", PROFILE + r"\AppData\Local", PROFILE + r"\code"]),
    hostile=st.booleans(),
)
def test_no_input_makes_protected_or_structural_targets_selectable(
    nodes: list[Node], root: str, hostile: bool
) -> None:
    ctx = make_ctx(PROFILE, sync=(PROFILE + r"\OneDrive",))
    rules = [*CATALOG, *EVIL] if hostile else CATALOG
    compiled, failures = compile_rules(rules, ctx)
    tree = build(root, nodes)
    j = judge(tree, compiled, ctx, failures=failures, unmatched_min_alloc=1024**3)
    check_invariants(tree, j.records)


def test_hostile_root_rules_are_refused_at_compile_time() -> None:
    ctx = make_ctx(PROFILE)
    _, failures = compile_rules(EVIL, ctx)
    refused = {f.rule_id for f in failures}
    for rid in (
        "evil.p0dir",
        "evil.p0contents",
        "evil.p1dir",
        "evil.p1contents",
        "evil.p2dir",
        "evil.p4dir",
        "evil.p5contents",
        "evil.p6dir",
    ):
        assert rid in refused, rid
