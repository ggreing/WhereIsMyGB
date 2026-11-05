r"""Everything the judge needs from the system, gathered once per run (DESIGN §6.1, §6.3, §6.6).

:class:`JudgeContext` is plain data; :func:`gather_context` fills it from

* ``SHGetKnownFolderPath`` (``platform.known_folders``, ``KF_FLAG_DONT_VERIFY``),
* ``HKCU\Environment`` TEMP/TMP (``platform.win_env.user_environment``, read only),
* sync roots: the OneDrive environment variables (``scan.router.sync_root_keys``), the
  registry registrations (``platform.win_env.registered_sync_roots``) and sync-client
  marker entries in the folders *above* the scan root,
* stadv's own data/cache/log folders and the folders it runs from (``sys.prefix``,
  ``sys.base_prefix``, the package folder and, in the frozen exe, the folder holding
  ``stadv.exe``): all protected as tool folders.

**Canonical alignment.** Tree keys come from ``core.paths.canonical`` (final path, so an
intermediate junction such as ``C:\Users -> D:\Users`` is resolved), but known folders
and environment values are configured paths. Anchor folders (the profile, the profiles
folder, every local known folder that is not inside a sync root, the tool folders) are
canonicalized the same way (``canonical_provider``: opens the folder for attributes
only, never lists it); every other configured path is remapped by the longest anchor
prefix (``TemplateContext.prefix_map``). If the profile itself cannot be canonicalized,
``reconciled`` is False and the judge fails closed (no rule or residual findings).

Known folders inside a sync root (e.g. a Desktop moved into OneDrive), UNC paths and
environment values are never opened. TEMP values with 8.3 short names are refused by the
template layer instead of being expanded (``GetLongPathNameW`` would touch the folder).

The ancestor marker probe looks up a fixed set of names in each ancestor of the scan root
with a single-name directory query (``FindFirstFileExW``): at most ~30 ancestors x 10
names, nothing is opened or listed, and ancestors inside a known sync root are skipped.
``.sync_*.db`` (a glob) cannot be probed this way and is only detected inside the tree.

The providers are module attributes so tests can replace them (they must never read the
real registry).
"""

from __future__ import annotations

import ntpath
import os
import posixpath
import sys
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field

import storage_advisor
from storage_advisor.core import paths
from storage_advisor.core.appdirs import AppDirs
from storage_advisor.core.models import DriveType, Preflight
from storage_advisor.platform import known_folders, win_env
from storage_advisor.rules import keys
from storage_advisor.rules.templates import TemplateContext

__all__ = [
    "SYNC_ANCESTOR_MARKERS",
    "JudgeContext",
    "ancestor_sync_roots",
    "canonical_provider",
    "entry_exists_provider",
    "gather_context",
    "install_dirs_provider",
    "known_folders_provider",
    "sync_roots_provider",
    "user_env_provider",
]

_IS_WINDOWS = sys.platform == "win32"
_USER_ENV_NAMES = ("TEMP", "TMP")
_MAX_ANCESTORS = 32

#: Entry names (relative to an ancestor of the scan root) that mark a sync-client root.
SYNC_ANCESTOR_MARKERS: tuple[str, ...] = (
    ".stfolder",
    ".owncloudsync.log",
    ".SynologyWorkingDirectory",
    ".SynologyDrive",
    ".dropbox",
    ".dropbox.cache",
    ".tmp.drivedownload",
    ".tmp.driveupload",
    ".sync\\ID" if _IS_WINDOWS else ".sync/ID",
)


def _canonical_or_none(path: str) -> str | None:
    try:
        return paths.canonical(path)
    except OSError:
        return None


def _entry_exists(path: str) -> bool:
    if sys.platform == "win32":
        from storage_advisor.platform import _win32

        return _win32.find_entry(path) is not None
    else:
        try:
            os.lstat(path)
        except OSError:
            return False
        return True


def _install_dirs() -> list[str]:
    package = os.path.dirname(os.path.abspath(storage_advisor.__file__))  # noqa: PTH100, PTH120
    dirs = [sys.prefix, sys.base_prefix, package]
    if getattr(sys, "frozen", False):
        # PyInstaller onedir: sys.prefix is ``<app>\_internal``; protect the folder that
        # holds stadv.exe too, so a scan of e.g. Downloads never offers stadv itself.
        dirs.append(os.path.dirname(os.path.abspath(sys.executable)))  # noqa: PTH100, PTH120
    return dirs


known_folders_provider: Callable[[], dict[str, str]] = known_folders.all_known_folders
user_env_provider: Callable[[str], str | None] = win_env.user_environment
sync_roots_provider: Callable[[], list[str]] = win_env.registered_sync_roots
canonical_provider: Callable[[str], str | None] = _canonical_or_none
entry_exists_provider: Callable[[str], bool] = _entry_exists
install_dirs_provider: Callable[[], list[str]] = _install_dirs


@dataclass(frozen=True, slots=True)
class JudgeContext:
    templates: TemplateContext = field(default_factory=TemplateContext)
    profile_key: str | None = None
    profiles_dir_key: str | None = None
    now_ns: int = 0
    """Reference time for age/idle conditions (epoch ns)."""
    drive_fixed: bool = True
    """The scanned volume is DRIVE_FIXED (template roots on other media are refused)."""
    scan_root_key: str | None = None
    reconciled: bool = True
    """False when the profile could not be aligned with canonical tree keys: the judge
    then emits only structural and protected findings (fail closed)."""

    @property
    def sync_root_keys(self) -> tuple[str, ...]:
        return self.templates.sync_root_keys

    @property
    def tool_dir_keys(self) -> tuple[str, ...]:
        return self.templates.tool_dir_keys

    @property
    def known_keys(self) -> tuple[str, ...]:
        return self.templates.known_keys()

    def known_key(self, name: str) -> str | None:
        return self.templates.known_key(name)


def _norm(path: str) -> str | None:
    """Normalized (not folded) form of an absolute local path, or None (see string_key)."""
    if keys.string_key(path) is None:
        return None
    text = path.strip()
    if _IS_WINDOWS:
        norm = ntpath.normpath(text.replace("/", "\\"))
        if len(norm) == 2:
            norm += "\\"
        return norm.rstrip("\\") if len(norm) > 3 else norm
    return posixpath.normpath(text)


def _in_any(key: str, roots: Iterable[str]) -> bool:
    return any(paths.is_same_or_ancestor(r, key) for r in roots)


def _raw_sync_keys(env: Mapping[str, str]) -> list[str]:
    from storage_advisor.scan.router import sync_root_keys

    found = list(sync_root_keys(env))
    for p in sync_roots_provider():
        k = keys.string_key(p)
        if k:
            found.append(k)
    return list(dict.fromkeys(found))


def _prefix_map(anchors: Iterable[str], skip: list[str]) -> tuple[dict[str, str], set[str]]:
    """Canonicalize each anchor path; return (string key -> canonical key, failed keys)."""
    mapping: dict[str, str] = {}
    failed: set[str] = set()
    for path in anchors:
        key = keys.string_key(path)
        if key is None or key in mapping or _in_any(key, skip):
            continue
        canon = canonical_provider(path)
        ckey = keys.string_key(canon) if canon else None
        if ckey is None:
            failed.add(key)
            continue
        mapping[key] = ckey
    return mapping, failed


def ancestor_sync_roots(root: str, skip: list[str]) -> list[str]:
    """Keys of ancestors of ``root`` that hold a sync-client marker entry (``root`` itself
    is not probed; ancestors inside ``skip`` stop the walk)."""
    norm = _norm(root)
    if norm is None:
        return []
    found: list[str] = []
    cur = norm
    for _ in range(_MAX_ANCESTORS):
        parent = ntpath.dirname(cur) if _IS_WINDOWS else posixpath.dirname(cur)
        if not parent or parent == cur:
            break
        cur = parent
        key = keys.string_key(cur)
        if key is None or _in_any(key, skip):
            break  # already a known sync root: the scan root is treated as synced anyway
        if any(entry_exists_provider(paths.join(cur, m)) for m in SYNC_ANCESTOR_MARKERS):
            found.append(key)
    return found


def gather_context(
    *,
    dirs: AppDirs | None = None,
    preflight: Preflight | None = None,
    env: Mapping[str, str] | None = None,
    now_ns: int | None = None,
) -> JudgeContext:
    """Collect the system values for one judgement run (see module docstring)."""
    # Keep os.environ itself: on Windows it is case-insensitive ("OneDrive" == "ONEDRIVE"),
    # a dict copy is not.
    env = os.environ if env is None else env
    known = {k: v for k, v in known_folders_provider().items() if v}
    raw_sync = _raw_sync_keys(env)
    user_env: dict[str, str] = {}
    for name in _USER_ENV_NAMES:
        value = user_env_provider(name)
        if value is not None:
            user_env[name] = value

    profile_path = known.get("Profile") or env.get("USERPROFILE", "").strip()
    profiles_path = known.get("UserProfiles") or (
        os.path.dirname(profile_path.rstrip("\\/")) if profile_path else ""  # noqa: PTH120
    )
    anchors = [p for p in (profile_path, profiles_path) if p]
    anchors.extend(v for v in known.values() if not paths.is_unc(v))
    mapping, failed = _prefix_map(anchors, raw_sync)
    profile_raw_key = keys.string_key(profile_path) if profile_path else None
    reconciled = profile_raw_key is not None and profile_raw_key not in failed
    if not _IS_WINDOWS and profile_raw_key is None:
        reconciled = True  # POSIX without HOME: nothing to align
    prefix_map = tuple(
        sorted(
            ((src, dst) for src, dst in mapping.items() if src != dst),
            key=lambda item: -len(item[0]),
        )
    )
    probe = TemplateContext(prefix_map=prefix_map)
    sync = [probe.remap_key(k) or k for k in raw_sync]
    if preflight is not None:
        sync.extend(ancestor_sync_roots(preflight.root, sync))
    tool_paths: list[str] = []
    if dirs is not None:
        tool_paths.extend(os.fspath(d) for d in (dirs.data, dirs.cache, dirs.log))
    tool_paths.extend(install_dirs_provider())
    tool: list[str] = []
    for t in tool_paths:
        canon = canonical_provider(t)
        k = keys.string_key(canon) if canon else probe.path_key(t)
        if k:
            tool.append(k)
    tctx = TemplateContext(
        known=known,
        user_env=user_env,
        env=dict(env),
        sync_root_keys=tuple(dict.fromkeys(sync)),
        tool_dir_keys=tuple(dict.fromkeys(tool)),
        prefix_map=prefix_map,
    )
    profile = tctx.path_key(profile_path) if profile_path else None
    profiles = tctx.path_key(profiles_path) if profiles_path else None
    return JudgeContext(
        templates=tctx,
        profile_key=profile,
        profiles_dir_key=profiles,
        now_ns=time.time_ns() if now_ns is None else now_ns,
        drive_fixed=True if preflight is None else preflight.drive_type is DriveType.FIXED,
        scan_root_key=None if preflight is None else preflight.root_key,
        reconciled=reconciled,
    )
