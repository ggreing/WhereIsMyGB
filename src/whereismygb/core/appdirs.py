r"""Self-owned data/cache/log directories (DESIGN §9.1, §9.2).

* Default: ``platformdirs`` for :data:`APP_NAME` with ``appauthor=False`` (Windows:
  ``%LOCALAPPDATA%\WhereIsMyGB``, ``...\WhereIsMyGB\Cache``,
  ``...\WhereIsMyGB\Logs``).
* Override: environment variable ``WHEREISMYGB_HOME`` names a *parent root* only. The tool always
  works inside its own subfolder ``<root>\whereismygb-data`` (data), with ``cache`` and ``logs``
  below it. Drive roots, ``%USERPROFILE%`` (and its ancestors), well-known user folders,
  UNC and device paths are refused as override roots.
* Every owned directory carries a marker file ``.whereismygb-owned`` (JSON with the install id).
  An existing, non-empty directory without the marker is never adopted.

:func:`resolve_dirs` only computes paths; :func:`ensure_dirs` / :func:`app_dirs` create
directories and markers. Nothing outside the owned directories is ever written.
"""

from __future__ import annotations

import contextlib
import json
import os
import stat
import sys
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from platformdirs import PlatformDirs

from whereismygb.core.errors import UnsafeLocationError

__all__ = [
    "APP_NAME",
    "HOME_ENV",
    "MARKER_NAME",
    "OWNED_SUBDIR",
    "AppDirs",
    "app_dirs",
    "cache_dir",
    "claim_dir",
    "data_dir",
    "ensure_dirs",
    "is_owned",
    "log_dir",
    "read_install_id",
    "resolve_dirs",
    "sync_root_warning",
    "validate_override_root",
]

APP_NAME = "WhereIsMyGB"
"""The per-user folder name (platformdirs) and the ``app`` field of every marker."""
HOME_ENV = "WHEREISMYGB_HOME"
OWNED_SUBDIR = "whereismygb-data"
MARKER_NAME = ".whereismygb-owned"

_IS_WINDOWS = sys.platform == "win32"
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400

# Well-known folders refused as override roots (they and their ancestors). Environment based
# approximation; redirected known folders (KFM) are re-checked by the platform layer later.
_WINDOWS_PROFILE_SUBDIRS = (
    "Desktop",
    "Documents",
    "Downloads",
    "Pictures",
    "Music",
    "Videos",
    "OneDrive",
    "AppData",
)
_WINDOWS_FOLDER_ENVS = (
    "APPDATA",
    "LOCALAPPDATA",
    "PUBLIC",
    "SystemRoot",
    "windir",
    "ProgramFiles",
    "ProgramFiles(x86)",
    "ProgramData",
    "OneDrive",
)


@dataclass(frozen=True, slots=True)
class AppDirs:
    """Resolved owned directories."""

    data: Path
    cache: Path
    log: Path
    override_root: Path | None = None
    """The ``WHEREISMYGB_HOME`` root when an override is active (``data`` is its subfolder)."""


# --- path helpers (pure) -----------------------------------------------------------------------


def _norm(p: str) -> str:
    # String-level normalization on purpose: Path.resolve() would follow links.
    return os.path.normpath(os.path.abspath(p))  # noqa: PTH100


def _cmp_key(p: str) -> str:
    """Comparison form: normalized, without trailing separator, casefolded on Windows."""
    n = _norm(p)
    drive, rest = os.path.splitdrive(n)
    rest = rest.rstrip("\\/") or os.sep
    n = drive + rest
    return n.casefold() if _IS_WINDOWS else n


def _is_same_or_ancestor(a: str, b: str) -> bool:
    """Segment-wise: ``a`` equals ``b`` or is an ancestor of ``b`` (both comparison keys)."""
    if a == b:
        return True
    prefix = a if a.endswith(("\\", "/")) else a + os.sep
    return b.startswith(prefix)


def _is_drive_root(p: str) -> bool:
    n = _norm(p)
    drive, rest = os.path.splitdrive(n)
    return rest.strip("\\/") == ""


def _protected_folders(env: Mapping[str, str]) -> list[str]:
    folders: list[str] = []
    if _IS_WINDOWS:
        profile = env.get("USERPROFILE", "")
        if profile:
            folders.append(profile)
            folders.extend(os.path.join(profile, sub) for sub in _WINDOWS_PROFILE_SUBDIRS)  # noqa: PTH118
        folders.extend(env.get(name, "") for name in _WINDOWS_FOLDER_ENVS)
    else:
        home = env.get("HOME", "")
        if home:
            folders.append(home)
    return [f for f in folders if f and os.path.isabs(f)]  # noqa: PTH117


def _is_reparse_or_link(st: os.stat_result) -> bool:
    if stat.S_ISLNK(st.st_mode):
        return True
    return bool(getattr(st, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT)


def _refuse_protected(key: str, protected: list[str], shown: str) -> None:
    for folder in protected:
        if _is_same_or_ancestor(key, _cmp_key(folder)):
            raise UnsafeLocationError(
                f"{HOME_ENV} must not be {folder} or one of its parents: {shown}",
                code="protected_folder",
            )


def _resolve_windows(normalized: str) -> str:
    """8.3 names expanded and the longest existing prefix canonicalized (Windows only)."""
    from whereismygb.core import paths

    try:
        resolved = paths.canonical(paths.expand_long_name(normalized))
    except OSError as exc:
        raise UnsafeLocationError(
            f"{HOME_ENV} cannot be resolved: {normalized} ({exc.strerror or exc})",
            code="unresolvable",
        ) from exc
    if paths.is_unc(resolved):
        raise UnsafeLocationError(
            f"{HOME_ENV} must be a local path; it leads to {resolved}: {normalized}",
            code="unc",
        )
    return resolved


#: Environment variables naming OneDrive sync roots (string comparison only).
_SYNC_ROOT_ENVS = ("OneDrive", "OneDriveConsumer", "OneDriveCommercial")


def sync_root_warning(dirs: AppDirs, env: Mapping[str, str] | None = None) -> str | None:
    """Return a warning when the data directory lies inside a sync root (DESIGN §5.1).

    Compares strings only: the data directory (normalized, and on Windows also resolved as
    in :func:`validate_override_root`) against the OneDrive folders named by the
    environment. Sync folders are never opened or listed. Returns None when nothing matches.
    """
    env = os.environ if env is None else env
    data = os.fspath(dirs.data)
    candidates = [_cmp_key(data)]
    if _IS_WINDOWS:
        with contextlib.suppress(UnsafeLocationError):
            candidates.append(_cmp_key(_resolve_windows(_norm(data))))
    for name in _SYNC_ROOT_ENVS:
        root = env.get(name, "").strip()
        if not root or not os.path.isabs(root) or root.startswith(("\\\\", "//")):  # noqa: PTH117
            continue
        root_key = _cmp_key(root)
        if any(_is_same_or_ancestor(root_key, c) for c in candidates):
            return (
                f"the whereismygb data folder {data} is inside the sync folder {root}; the scan "
                "database will be uploaded. Set WHEREISMYGB_HOME to a local folder outside it."
            )
    return None


def validate_override_root(
    root: str | os.PathLike[str], env: Mapping[str, str] | None = None
) -> Path:
    """Validate a ``WHEREISMYGB_HOME`` value and return it normalized (no filesystem resolution).

    Refused (``UnsafeLocationError``, ``code`` in parentheses):

    * UNC and device paths: ``\\\\server\\share``, ``\\\\?\\...``, ``\\\\.\\...`` (``unc``);
    * relative or drive-relative paths (``not_absolute``);
    * drive roots / ``/`` (``drive_root``);
    * ``%USERPROFILE%`` (POSIX: ``$HOME``), well-known user/system folders and any of their
      ancestors (``protected_folder``);
    * an existing path that is not a directory, or is a symlink/junction/reparse point
      (``not_a_directory`` / ``reparse``).

    The string checks run first (refused input is never touched). On Windows the value is
    then resolved the way the files will actually be reached: 8.3 short names expanded
    (``paths.expand_long_name``) and the longest existing prefix canonicalized
    (``paths.canonical``: intermediate junctions/symlinks resolved, the final component not
    followed). The protected-folder check runs again on that form (so ``C:\\PROGRA~1``,
    ``C:\\Users\\USER~1`` or a junction into a known folder are refused), a canonical form
    that is UNC is refused (``unc``), and ``core.lock.check_local_location`` refuses mapped
    network drives (``remote``). A path no prefix of which can be opened is refused
    (``unresolvable``). The returned path is the normalized input, not the resolved form.
    """
    env = os.environ if env is None else env
    raw = os.fspath(root).strip()
    if _IS_WINDOWS and raw.startswith(("\\\\", "//")):
        raise UnsafeLocationError(f"{HOME_ENV} must be a local path, not UNC: {raw}", code="unc")
    drive = os.path.splitdrive(raw)[0] if _IS_WINDOWS else ""
    if not os.path.isabs(raw) or (_IS_WINDOWS and not drive):  # noqa: PTH117
        raise UnsafeLocationError(
            f"{HOME_ENV} must be an absolute path: {raw}", code="not_absolute"
        )
    normalized = _norm(raw)
    if _is_drive_root(normalized):
        raise UnsafeLocationError(
            f"{HOME_ENV} must not be a drive root: {normalized}", code="drive_root"
        )
    protected = _protected_folders(env)
    _refuse_protected(_cmp_key(normalized), protected, normalized)
    if _IS_WINDOWS:
        resolved = _resolve_windows(normalized)
        _refuse_protected(_cmp_key(resolved), protected, normalized)
        # Imported lazily: core.lock imports platform modules on demand.
        from whereismygb.core.lock import check_local_location

        check_local_location(Path(resolved))
    try:
        st = os.lstat(normalized)
    except FileNotFoundError:
        return Path(normalized)
    if _is_reparse_or_link(st):
        raise UnsafeLocationError(
            f"{HOME_ENV} must not be a link or reparse point: {normalized}", code="reparse"
        )
    if not stat.S_ISDIR(st.st_mode):
        raise UnsafeLocationError(
            f"{HOME_ENV} is not a directory: {normalized}", code="not_a_directory"
        )
    return Path(normalized)


def resolve_dirs(env: Mapping[str, str] | None = None) -> AppDirs:
    """Compute the owned directories without creating anything.

    ``WHEREISMYGB_HOME`` (non-blank) -> ``<root>/whereismygb-data``, ``.../cache``, ``.../logs``;
    otherwise platformdirs ``user_data_dir`` / ``user_cache_dir`` / ``user_log_dir`` for
    :data:`APP_NAME` (``"WhereIsMyGB"``) with ``appauthor=False``.

    Raises:
        UnsafeLocationError: if ``WHEREISMYGB_HOME`` is refused by :func:`validate_override_root`.
    """
    env = os.environ if env is None else env
    raw = env.get(HOME_ENV, "").strip()
    if raw:
        root = validate_override_root(raw, env)
        base = root / OWNED_SUBDIR
        return AppDirs(data=base, cache=base / "cache", log=base / "logs", override_root=root)
    pd = PlatformDirs(APP_NAME, appauthor=False)
    return AppDirs(
        data=Path(pd.user_data_dir),
        cache=Path(pd.user_cache_dir),
        log=Path(pd.user_log_dir),
    )


# --- markers -----------------------------------------------------------------------------------


def _read_marker(directory: Path) -> str | None:
    marker = directory / MARKER_NAME
    try:
        st = os.lstat(marker)
    except OSError:
        return None
    if _is_reparse_or_link(st) or not stat.S_ISREG(st.st_mode) or st.st_size > 4096:
        return None
    try:
        payload = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict) or payload.get("app") != APP_NAME:
        return None
    install_id = payload.get("install_id")
    return install_id if isinstance(install_id, str) and install_id else None


def is_owned(directory: Path) -> bool:
    """Return True if ``directory`` holds a valid ``.whereismygb-owned`` marker (regular file)."""
    return _read_marker(directory) is not None


def read_install_id(directory: Path) -> str | None:
    """Return the install id stored in ``directory``'s marker, or None."""
    return _read_marker(directory)


def _claim(directory: Path, install_id: str) -> None:
    """Create ``directory`` if needed and mark it as owned, refusing foreign directories."""
    try:
        st = os.lstat(directory)
    except FileNotFoundError:
        directory.mkdir(parents=True, exist_ok=True)
    else:
        if _is_reparse_or_link(st):
            raise UnsafeLocationError(
                f"refusing to use a link or reparse point: {directory}", code="reparse"
            )
        if not stat.S_ISDIR(st.st_mode):
            raise UnsafeLocationError(f"not a directory: {directory}", code="not_a_directory")
        if is_owned(directory):
            return
        if (directory / MARKER_NAME).exists() or any(directory.iterdir()):
            raise UnsafeLocationError(
                f"directory exists, is not empty and has no {MARKER_NAME} marker: {directory}",
                code="not_owned",
            )
    payload = json.dumps({"app": APP_NAME, "install_id": install_id})
    # "x" mode: never overwrite something that appeared concurrently.
    with (directory / MARKER_NAME).open("x", encoding="utf-8") as fh:
        fh.write(payload + "\n")


def claim_dir(directory: Path, install_id: str) -> Path:
    """Create ``directory`` if needed and mark it as owned (same rules as
    :func:`ensure_dirs`; used for further owned folders such as the model folder).

    Raises:
        UnsafeLocationError: the directory is foreign, a link/reparse point or not a
            directory.
        OSError: if creation fails.
    """
    _claim(directory, install_id)
    return directory


def ensure_dirs(dirs: AppDirs) -> AppDirs:
    """Create ``dirs.data``, ``dirs.cache`` and ``dirs.log`` (in that order) with markers.

    The install id is taken from an existing data marker or freshly generated, and shared by
    all three markers. Existing markers are left untouched.

    Raises:
        UnsafeLocationError: a directory exists but is foreign (non-empty, no marker), is a
            link/reparse point, or is not a directory.
        OSError: if creation fails.
    """
    install_id = read_install_id(dirs.data) or uuid.uuid4().hex
    for directory in (dirs.data, dirs.cache, dirs.log):
        _claim(directory, install_id)
    return dirs


def app_dirs(env: Mapping[str, str] | None = None) -> AppDirs:
    """``ensure_dirs(resolve_dirs(env))``."""
    return ensure_dirs(resolve_dirs(env))


def data_dir() -> Path:
    """Owned data directory (created on demand)."""
    return app_dirs().data


def cache_dir() -> Path:
    """Owned cache directory (created on demand)."""
    return app_dirs().cache


def log_dir() -> Path:
    """Owned log directory (created on demand)."""
    return app_dirs().log
