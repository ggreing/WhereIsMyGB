"""Strategy router (DESIGN §4.1, Phase 1). Owner: scanner agent."""

from __future__ import annotations

import ntpath
import os
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path

from whereismygb.core import appdirs, paths
from whereismygb.core.appdirs import AppDirs
from whereismygb.core.errors import ScanRefusedError, WhereIsMyGBError
from whereismygb.core.models import Media, Preflight, ScanPlan, ScanStrategy

__all__ = [
    "DEFAULT_EXCLUDE_NAMES",
    "MAX_WORKERS",
    "SEQUENTIAL_MEDIA_MAX_WORKERS",
    "SHARED_PROFILE_NAMES",
    "SYNC_ROOT_ENVS",
    "default_exclude_keys",
    "parallel_workers",
    "plan",
    "sync_root_keys",
]

_IS_WINDOWS = sys.platform == "win32"

#: Casefolded directory names never descended anywhere (DESIGN §4.2 default excludes).
DEFAULT_EXCLUDE_NAMES: frozenset[str] = frozenset({"$recycle.bin", "system volume information"})

#: Casefolded children of the profiles directory that are not "other users' profiles".
SHARED_PROFILE_NAMES: frozenset[str] = frozenset(
    {"public", "default", "default user", "all users", "shared"}
)

# Namespaces that must never be walked (keys are compared casefolded on Windows).
_WINDOWS_NAMESPACE_KEYS = (r"\\wsl$", r"\\wsl.localhost", r"\\?\globalroot", r"\\.\globalroot")

#: Hard ceiling for worker threads, whatever ``--workers`` says (heavy concurrent file
#: system load is exactly what this tool must never generate).
MAX_WORKERS = 8
#: Ceiling for a ``--workers`` override on HDD / UNKNOWN media (sequential by default).
SEQUENTIAL_MEDIA_MAX_WORKERS = 2

#: Environment variables naming OneDrive sync roots (Windows). Their values are used as
#: strings only: the folders are never opened or listed to build the keys.
SYNC_ROOT_ENVS = ("OneDrive", "OneDriveConsumer", "OneDriveCommercial")


def _current_profile(env: Mapping[str, str]) -> str | None:
    if _IS_WINDOWS:
        profile = env.get("USERPROFILE", "").strip()
        return profile or None
    home = env.get("HOME", "").strip()
    return home or str(Path.home())


def _other_profile_keys(root_key: str, env: Mapping[str, str]) -> list[str]:
    """Keys of sibling profile dirs of the current user, if the root contains them."""
    profile = _current_profile(env)
    if not profile:
        return []
    try:
        profile_canon = paths.canonical(profile)
    except OSError:
        return []
    profiles_dir = os.path.dirname(profile_canon.rstrip("\\/"))  # noqa: PTH120
    if not profiles_dir or profiles_dir == profile_canon:
        return []
    profiles_key = paths.key_from_canonical(profiles_dir)
    # Only a root that contains the profiles directory can reach other profiles.
    if not paths.is_same_or_ancestor(root_key, profiles_key):
        return []
    own_key = paths.key_from_canonical(profile_canon)
    keys: list[str] = []
    try:
        with os.scandir(paths.to_extended(profiles_dir)) as it:
            for entry in it:
                if entry.name.casefold() in SHARED_PROFILE_NAMES:
                    continue
                try:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                key = paths.key_from_canonical(paths.join(profiles_dir, entry.name))
                if key != own_key:
                    keys.append(key)
    except OSError:
        return []
    return keys


def _own_dir_keys(env: Mapping[str, str], dirs: AppDirs | None = None) -> list[str]:
    """Keys of whereismygb's own data/cache/log dirs (computed only, nothing is created).

    ``dirs`` are the directories this scan actually writes to; without it they are resolved
    from ``env``.
    """
    if dirs is None:
        try:
            dirs = appdirs.resolve_dirs(env)
        except WhereIsMyGBError:
            return []
    keys: list[str] = []
    for d in (dirs.data, dirs.cache, dirs.log):
        try:
            keys.append(paths.path_key(d))
        except OSError:
            continue
    return keys


def _strip_sep(p: str) -> str:
    """Drop trailing separators except on drive roots (``C:\\``)."""
    stripped = p.rstrip("\\/")
    if len(stripped) == 2 and stripped[1] == ":":
        return stripped + "\\"
    return stripped or p


def sync_root_keys(env: Mapping[str, str] | None = None) -> tuple[str, ...]:
    r"""Keys of the OneDrive sync roots named by ``SYNC_ROOT_ENVS`` (Windows only).

    Pure string work (``ntpath.normpath`` + ``key_from_canonical``): the folders are never
    opened, listed or probed, which is the point (DESIGN §4.2, ADR-0009). Blank and
    non-absolute values are ignored. ``env`` defaults to ``os.environ``.
    """
    if not _IS_WINDOWS:
        return ()
    env = os.environ if env is None else env
    keys: list[str] = []
    for name in SYNC_ROOT_ENVS:
        value = env.get(name, "").strip()
        if not value or not ntpath.isabs(value) or paths.is_unc(value):
            continue
        keys.append(paths.key_from_canonical(_strip_sep(ntpath.normpath(value))))
    return tuple(dict.fromkeys(keys))


def default_exclude_keys(
    preflight: Preflight,
    env: Mapping[str, str] | None = None,
    *,
    dirs: AppDirs | None = None,
    include_sync_roots: bool = False,
) -> tuple[str, ...]:
    r"""Path keys excluded by default (DESIGN §4.2): other users' profile dirs under the
    profiles directory (every child of the parent of ``%USERPROFILE%`` except the current
    profile and ``Public``/``Default``/``All Users`` are excluded), whereismygb's own data, cache
    and log dirs (``dirs`` when given, else ``core.appdirs.resolve_dirs()``, no creation),
    the OneDrive sync roots from the environment (:func:`sync_root_keys`, unless
    ``include_sync_roots``), and any ``\\wsl$`` / ``\\wsl.localhost`` / ``GLOBALROOT``
    keys. Only keys inside the scan root matter, but returning extra keys is harmless.

    ``env`` defaults to ``os.environ`` (a parameter for tests). The profiles directory is
    listed (names and lstat-like attributes only) only when the scan root contains it.
    """
    env = os.environ if env is None else env
    keys: list[str] = []
    keys.extend(_other_profile_keys(preflight.root_key, env))
    keys.extend(_own_dir_keys(env, dirs))
    if not include_sync_roots:
        keys.extend(sync_root_keys(env))
    if _IS_WINDOWS:
        keys.extend(paths.key_from_canonical(k) for k in _WINDOWS_NAMESPACE_KEYS)
    return tuple(dict.fromkeys(keys))


def parallel_workers(cpu_count: int | None = None) -> int:
    """Worker threads for SSDs: ``min(8, max(4, cpu_count))`` (DESIGN §4.1, M0-S5 pending)."""
    cpus = cpu_count if cpu_count is not None else (os.cpu_count() or 4)
    return min(MAX_WORKERS, max(4, cpus))


def plan(
    preflight: Preflight,
    *,
    workers: int | None = None,
    extra_excludes: Iterable[str] = (),
    include_sync_roots: bool = False,
    dirs: AppDirs | None = None,
    env: Mapping[str, str] | None = None,
) -> ScanPlan:
    """Choose strategy and concurrency.

    * ``preflight.is_remote`` or ``media is Media.REMOTE`` -> raise
      ``ScanRefusedError(code="remote")``.
    * A root that is a sync folder itself (``preflight.root_sync``) or lies inside a
      OneDrive sync root named by the environment -> raise
      ``ScanRefusedError(code="sync_root")`` unless ``include_sync_roots`` (DESIGN §4.2,
      ADR-0009).
    * SSD -> ``SCANDIR_PARALLEL`` with ``min(8, max(4, os.cpu_count() or 4))`` workers.
    * HDD / UNKNOWN -> ``SCANDIR_SEQUENTIAL`` with 1 worker.
    * ``workers`` (>= 1) overrides the count, clamped to ``MAX_WORKERS`` on SSDs and to
      ``SEQUENTIAL_MEDIA_MAX_WORKERS`` on HDD / UNKNOWN media (``reason`` says so);
      1 forces ``SCANDIR_SEQUENTIAL``.
    * ``exclude_keys`` = :func:`default_exclude_keys` (with ``dirs``, the directories this
      scan writes to) + ``extra_excludes`` (keys), deduplicated; ``exclude_names`` =
      ``DEFAULT_EXCLUDE_NAMES``. Keys that are not strictly inside the scan root are dropped
      (an exclude can never swallow the root the user asked for).
    * ``descend_sync_dirs`` = ``include_sync_roots``.

    ``env`` defaults to ``os.environ``.

    Raises:
        ScanRefusedError: for remote roots and, without the opt-in, sync roots.
        ValueError: if ``workers < 1``.
    """
    if workers is not None and workers < 1:
        raise ValueError("workers must be >= 1")
    env = os.environ if env is None else env
    if preflight.is_remote or preflight.media is Media.REMOTE:
        raise ScanRefusedError(
            f"refusing to scan a network location: {preflight.root} "
            "(remote scans are not supported)",
            code="remote",
        )
    root_key = preflight.root_key
    if not include_sync_roots and (
        preflight.root_sync
        or any(paths.is_same_or_ancestor(k, root_key) for k in sync_root_keys(env))
    ):
        raise ScanRefusedError(
            f"refusing to scan a cloud sync folder: {preflight.root} "
            "(pass --include-sync-roots to scan its local contents)",
            code="sync_root",
        )

    if preflight.media is Media.SSD:
        count = parallel_workers()
        reason = f"SSD: parallel scandir with {count} workers"
        ceiling = MAX_WORKERS
    else:
        count = 1
        reason = f"{preflight.media.value.upper()} media: sequential scandir"
        ceiling = SEQUENTIAL_MEDIA_MAX_WORKERS
    if workers is not None:
        count = min(workers, ceiling)
        reason += f"; workers overridden to {count}"
        if count != workers:
            reason += f" (requested {workers}, capped at {ceiling} for this medium)"
    strategy = ScanStrategy.SCANDIR_PARALLEL if count > 1 else ScanStrategy.SCANDIR_SEQUENTIAL

    candidates = [
        *default_exclude_keys(preflight, env, dirs=dirs, include_sync_roots=include_sync_roots),
        *extra_excludes,
    ]
    exclude_keys = tuple(
        k
        for k in dict.fromkeys(candidates)
        if k != root_key
        and paths.is_same_or_ancestor(root_key, k)
        and not paths.is_same_or_ancestor(k, root_key)
    )
    return ScanPlan(
        strategy=strategy,
        workers=count,
        exclude_keys=exclude_keys,
        exclude_names=DEFAULT_EXCLUDE_NAMES,
        reason=reason,
        descend_sync_dirs=include_sync_roots,
    )
