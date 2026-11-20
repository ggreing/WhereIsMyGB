r"""What the GUI needs from the system, without Qt (DESIGN §10.5).

:class:`Backend` is the only seam between the Qt widgets and the rest of whereismygb. The real
implementation (:class:`SystemBackend`) only calls the UI-neutral services the CLI uses:

* drives: ``session.drives.drive_choices`` (blocks for up to its probe timeout, so the
  window calls it on a task thread; tests and the screenshot tool inject a fake
  ``DriveApi``);
* scanning: ``scan.service.run_scan`` (data-folder lock, single writer), never with
  ``include_sync_roots``, one drive or folder at a time;
* results: ``session.space.load_space`` over the scans just made (holds no lock) and
  ``session.space.load_inside`` for the drill-down;
* moving: ``session.clean.clean_session`` and ``CleanSession.run_confirmed`` with the
  checked items (``SpaceItem.confirmed()``): each scan is planned again under the lock
  against exactly the confirmed scan and items, with the same scan gate, identity
  re-checks, process and sync-root exclusions (``allow_sync_root`` is never set),
  capacity budget, elevation refusal and audit records as ``whereismygb clean``. Changed items
  are skipped as under ``--yes`` (the GUI does not reconfirm them one by one);
* history and diagnostics: ``trash.history.load_history`` and ``doctor.checks``.

Folder suggestions (the "scan a folder" menu) are computed from known folders and
environment strings only. A candidate inside a cloud sync root (OneDrive environment
variables, the OneDrive known folder, sync roots registered with Windows) or on a drive
that is not a local fixed disk (``GetDriveTypeW``: a mapped network drive could hang) is
dropped before anything is stat'ed; the remaining ones are kept when ``os.path.isdir``
says they exist. Nothing is listed. :func:`location_problem` applies the same string
checks to a folder the user picks (network, device and mapped network paths are refused
with their own message).

Tests replace the whole backend with a fake; nothing here is imported by the CLI.
"""

from __future__ import annotations

import ntpath
import os
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from whereismygb import __version__
from whereismygb.core import paths
from whereismygb.core.appdirs import resolve_dirs
from whereismygb.core.models import DriveType, ProgressCallback
from whereismygb.doctor.checks import DoctorProbes, DoctorReport, run_doctor
from whereismygb.platform import recycle, volume
from whereismygb.platform.drives import DriveApi
from whereismygb.platform.recycle import StorageSense
from whereismygb.rules import context, keys
from whereismygb.rules.loader import load_rules
from whereismygb.scan import router
from whereismygb.scan.service import PhaseCallback, ScanOutcome, run_scan
from whereismygb.session.clean import Confirmed, MultiSummary, clean_session
from whereismygb.session.drives import DriveChoice, drive_choices
from whereismygb.session.plan import recoverable_days
from whereismygb.session.scan import default_scan_root
from whereismygb.session.space import Inside, SpaceView, load_inside, load_space
from whereismygb.store.schema import SCAN_DB_NAME
from whereismygb.trash.history import History, load_history
from whereismygb.trash.model import Item, ItemResult
from whereismygb.trash.service import (
    CleanRequest,
    CleanRuntime,
    Excluded,
    VolumePlan,
    capacity_plan,
)

if TYPE_CHECKING:
    from whereismygb.gui.aiservice import AIService

__all__ = [
    "DOCUMENTS",
    "REPO_URL",
    "Backend",
    "CleanStatus",
    "MoveReport",
    "SmokeBackend",
    "SpaceData",
    "Suggestion",
    "SystemBackend",
    "document_location",
    "is_in_sync_root",
    "location_problem",
    "suggest_folders",
    "sync_root_keys",
]

REPO_URL = "https://github.com/ggreing/WhereIsMyGB"


@dataclass(frozen=True, slots=True)
class Suggestion:
    """A folder offered in the "scan a folder" menu."""

    key: str
    """``downloads``, ``dev``, ``repos``, ``projects`` or ``profile`` (message key suffix)."""
    path: str


@dataclass(frozen=True, slots=True)
class CleanStatus:
    """Whether this process may move anything at all (the executor refuses otherwise)."""

    platform_ok: bool
    """Windows (``clean`` is Windows-only, ADR-0004)."""
    elevated: bool
    """The token is elevated or cannot be queried (fail closed, DESIGN §7.4)."""

    @property
    def can_clean(self) -> bool:
        return self.platform_ok and not self.elevated


@dataclass(frozen=True, slots=True)
class SpaceData:
    """Everything the results page shows: the space view of one or more scans."""

    view: SpaceView
    warnings: tuple[str, ...] = ()
    """Localized scan warnings (pre-flight notices, the data folder in a sync folder)."""


@dataclass(frozen=True, slots=True)
class MoveReport:
    """What happened to a confirmed selection (possibly spanning several scans)."""

    summary: MultiSummary
    """Everything that ran and every confirmed item that did not (``excluded``). When
    ``error`` is set this is ``CleanSession.last_run``: the results up to the error."""
    error: Exception | None = None
    """Why the run stopped early (refused session, executor failure), or None."""


class Backend(Protocol):
    """System access of the GUI (tests use a fake)."""

    lang: str

    def drives(self) -> list[DriveChoice]:
        """The fixed drives with their texts and last scans. Blocks for up to the probe
        timeout: call it on a task thread."""
        ...

    def suggestions(self) -> list[Suggestion]: ...

    def check_location(self, path: str) -> str | None:
        """None when ``path`` may be scanned, else a ``gui.err.<code>`` code."""
        ...

    def clean_status(self) -> CleanStatus: ...

    def scan(
        self,
        root: str,
        *,
        progress: ProgressCallback,
        cancel: threading.Event,
        on_phase: PhaseCallback,
    ) -> ScanOutcome: ...

    def load_space(self, scan_uids: Sequence[str]) -> SpaceData: ...

    def inside(self, scan_uid: str, path: str, view: SpaceView | None) -> Inside | None: ...

    def capacity(self, items: Sequence[Item]) -> list[VolumePlan]: ...

    def recoverable_days(self) -> int | None: ...

    def execute(
        self,
        confirmed: Sequence[Confirmed],
        on_result: Callable[[ItemResult], None],
        on_excluded: Callable[[Excluded], None],
    ) -> MoveReport:
        """Move the confirmed items (each scan is planned again under the lock)."""
        ...

    def history(self, limit: int = 500) -> History: ...

    def storage_sense(self) -> StorageSense | None: ...

    def diagnostics(self) -> DoctorReport: ...


# --- folder suggestions -----------------------------------------------------------------------


def _known_folders() -> dict[str, str]:
    try:
        return dict(context.known_folders_provider())
    except OSError:
        return {}


def sync_root_keys(
    env: Mapping[str, str] | None = None, known: Mapping[str, str] | None = None
) -> tuple[str, ...]:
    """String keys of the OneDrive folders named by the environment, the OneDrive known
    folder and the sync roots registered with Windows (``SHGetKnownFolderPath`` without
    verification and registry reads only; nothing is opened)."""
    env = os.environ if env is None else env
    known = _known_folders() if known is None else known
    found = list(router.sync_root_keys(env))
    try:
        registered = list(context.sync_roots_provider())
    except OSError:
        registered = []
    onedrive = known.get("OneDrive")
    if onedrive:
        registered.append(onedrive)
    for p in registered:
        k = keys.string_key(p)
        if k:
            found.append(k)
    return tuple(dict.fromkeys(found))


def _is_network(path: str) -> bool:
    """UNC, device or any other path starting with two separators (never touched)."""
    return paths.is_unc(path) or path.replace("/", "\\").startswith("\\\\")


def _drive_root(path: str) -> str | None:
    drive = ntpath.splitdrive(path)[0]
    return drive + "\\" if len(drive) == 2 and drive[1] == ":" else None


def is_in_sync_root(path: str, sync_keys: Sequence[str]) -> bool:
    """``path`` is a sync root or inside one (string comparison only). Paths that cannot
    be keyed (relative, network) count as inside: never offer or stat them."""
    if _is_network(path):
        return True
    key = keys.string_key(path)
    if key is None:
        return True
    return any(paths.is_same_or_ancestor(k, key) for k in sync_keys)


def _local_disk(path: str, drive_type: Callable[[str], DriveType]) -> bool:
    """``path`` is on a local fixed disk (Windows: ``GetDriveTypeW`` of its drive letter,
    which never contacts a network share; elsewhere: not a network mount)."""
    if sys.platform == "win32":
        root = _drive_root(path)
        return root is not None and drive_type(root) is DriveType.FIXED
    else:  # an explicit else keeps mypy's per-platform reachability check happy
        return drive_type(path) is not DriveType.REMOTE


def location_problem(
    path: str,
    *,
    sync_keys: Sequence[str] | None = None,
    drive_type: Callable[[str], DriveType] = volume.drive_type,
) -> str | None:
    """Why the GUI refuses to scan ``path`` (a ``gui.err.<code>`` code), or None.

    ``remote`` for network, device and mapped network paths (checked first, without
    touching them), ``sync_root`` for cloud sync folders. Anything else (a missing folder,
    a refused volume) is left to the scan's own pre-flight.
    """
    if _is_network(path):
        return "remote"
    root = _drive_root(path) if sys.platform == "win32" else None
    if root is not None and drive_type(root) is DriveType.REMOTE:
        return "remote"
    if is_in_sync_root(path, sync_root_keys() if sync_keys is None else sync_keys):
        return "sync_root"
    return None


def _candidates(env: Mapping[str, str], known: Mapping[str, str]) -> list[Suggestion]:
    profile = str(default_scan_root())
    out: list[Suggestion] = []
    downloads = known.get("Downloads")
    if downloads:
        out.append(Suggestion("downloads", downloads))
    if sys.platform == "win32":
        drive = env.get("SystemDrive", "C:").strip() or "C:"
        out.append(Suggestion("dev", f"{drive}\\dev"))
        out.append(Suggestion("repos", os.path.join(profile, "source", "repos")))  # noqa: PTH118
    out.append(Suggestion("dev", os.path.join(profile, "dev")))  # noqa: PTH118
    out.append(Suggestion("projects", os.path.join(profile, "projects")))  # noqa: PTH118
    out.append(Suggestion("profile", profile))
    return out


def suggest_folders(
    env: Mapping[str, str] | None = None,
    *,
    known: Mapping[str, str] | None = None,
    sync_keys: Sequence[str] | None = None,
    isdir: Callable[[str], bool] = os.path.isdir,
    drive_type: Callable[[str], DriveType] = volume.drive_type,
) -> list[Suggestion]:
    """The home page suggestions that exist, are on a local fixed disk and are not in a
    sync root (see module docstring)."""
    env = os.environ if env is None else env
    known = _known_folders() if known is None else known
    skeys = sync_root_keys(env, known) if sync_keys is None else sync_keys
    out: list[Suggestion] = []
    seen: set[str] = set()
    for s in _candidates(env, known):
        key = keys.string_key(s.path)
        if key is None or key in seen or is_in_sync_root(s.path, skeys):
            continue
        seen.add(key)
        if not _local_disk(s.path, drive_type):
            continue
        try:
            exists = isdir(s.path)
        except OSError:
            exists = False
        if exists:
            out.append(s)
    return out


# --- bundled documents ------------------------------------------------------------------------

#: ``name -> (path in the repository, candidate paths inside the installed app)``.
DOCUMENTS: dict[str, tuple[str, tuple[str, ...]]] = {
    "notices": ("THIRD_PARTY_NOTICES.md", ("THIRD_PARTY_NOTICES.md",)),
    "lgpl": ("packaging/licenses/LGPL-3.0.txt", ("licenses/LGPL-3.0.txt", "LGPL-3.0.txt")),
    "license": ("LICENSE", ("LICENSE", "LICENSE.txt")),
}


def _app_roots() -> list[Path]:
    exe_dir = Path(sys.executable).resolve().parent
    roots = [exe_dir, exe_dir / "_internal"]
    meipass = getattr(sys, "_MEIPASS", None)
    if isinstance(meipass, str):
        roots.append(Path(meipass))
    return roots


def document_location(
    name: str,
    *,
    frozen: bool | None = None,
    roots: Sequence[Path] | None = None,
    version: str = __version__,
) -> str:
    """The local file of the bundled document ``name`` in a frozen (installed) app, else
    its URL in the repository at this version's tag (never ``main``)."""
    repo_path, bundled = DOCUMENTS[name]
    frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    if frozen:
        for root in _app_roots() if roots is None else roots:
            for rel in bundled:
                candidate = Path(root) / rel
                if candidate.is_file():
                    return str(candidate)
    return f"{REPO_URL}/blob/v{version}/{repo_path}"


# --- the real backend -------------------------------------------------------------------------


def _storage_sense() -> StorageSense:
    return recycle.storage_sense()


class SystemBackend:
    """The real :class:`Backend` (see module docstring)."""

    def __init__(
        self,
        lang: str,
        *,
        runtime_factory: Callable[[], CleanRuntime] = CleanRuntime,
        storage_sense: Callable[[], StorageSense] = _storage_sense,
        probes_factory: Callable[[], DoctorProbes] = DoctorProbes,
        drive_api: DriveApi | None = None,
    ) -> None:
        self.lang = lang
        self._runtime_factory = runtime_factory
        self._storage_sense = storage_sense
        self._probes_factory = probes_factory
        self._drive_api = drive_api
        self._runtime: CleanRuntime | None = None

    @property
    def runtime(self) -> CleanRuntime:
        if self._runtime is None:
            self._runtime = self._runtime_factory()
        return self._runtime

    @staticmethod
    def _db_path() -> Path:
        return resolve_dirs().cache / SCAN_DB_NAME

    def drives(self) -> list[DriveChoice]:
        return drive_choices(self.lang, api=self._drive_api, db_path=self._db_path())

    def suggestions(self) -> list[Suggestion]:
        return suggest_folders()

    def check_location(self, path: str) -> str | None:
        return location_problem(path)

    def clean_status(self) -> CleanStatus:
        rt = self.runtime
        if rt.platform != "win32":
            return CleanStatus(platform_ok=False, elevated=False)
        try:
            elevated = rt.elevated()
        except Exception:  # cannot tell: fail closed (DESIGN §7.4)
            elevated = True
        return CleanStatus(platform_ok=True, elevated=elevated)

    def scan(
        self,
        root: str,
        *,
        progress: ProgressCallback,
        cancel: threading.Event,
        on_phase: PhaseCallback,
    ) -> ScanOutcome:
        # Never include_sync_roots: the GUI has no opt-in for cloud folders (ADR-0009).
        return run_scan(root, progress_cb=progress, cancel=cancel, on_phase=on_phase)

    def load_space(self, scan_uids: Sequence[str]) -> SpaceData:
        rules = load_rules(resolve_dirs().data).by_id
        view = load_space(
            self._db_path(),
            scan_uids,
            rules=rules,
            lang=self.lang,
            processes=self.runtime.processes,
        )
        return SpaceData(view)

    def inside(self, scan_uid: str, path: str, view: SpaceView | None) -> Inside | None:
        return load_inside(self._db_path(), scan_uid, path, view=view)

    def capacity(self, items: Sequence[Item]) -> list[VolumePlan]:
        return capacity_plan(items, self.runtime.volume)

    def recoverable_days(self) -> int | None:
        return recoverable_days(self._storage_sense)

    def execute(
        self,
        confirmed: Sequence[Confirmed],
        on_result: Callable[[ItemResult], None],
        on_excluded: Callable[[Excluded], None],
    ) -> MoveReport:
        """``whereismygb clean --select <handles> --execute`` for exactly the ``confirmed``
        items, scan by scan (``CleanSession.run_confirmed``; changed items are skipped).

        An exception of the run (a refused session: elevated, not Windows; the executor
        failing to start) comes back with the results so far (``last_run``).

        Raises:
            LockBusyError: another whereismygb process holds the data-folder lock (nothing ran).
        """
        with clean_session(CleanRequest(), self.runtime) as session:
            try:
                summary = session.run_confirmed(
                    confirmed, on_result=on_result, on_excluded=on_excluded
                )
            except Exception as exc:
                return MoveReport(session.last_run or MultiSummary(()), exc)
        return MoveReport(summary)

    def history(self, limit: int = 500) -> History:
        return load_history(resolve_dirs().data, limit=limit)

    def storage_sense(self) -> StorageSense | None:
        try:
            return self._storage_sense()
        except OSError:
            return None

    def diagnostics(self) -> DoctorReport:
        return run_doctor(self._probes_factory(), lang=self.lang)

    def ai_service(self) -> AIService:
        """The AI labeller of the settings and results pages (``gui.aiservice``): the data
        folder's settings, the Credential Manager, the bundled engine."""
        from whereismygb.gui.aiservice import SystemAIService

        return SystemAIService()


class SmokeBackend(SystemBackend):
    """The real backend for ``whereismygb-gui --smoke`` (build check of the frozen exe), minus
    the parts that look at the machine on start-up: no drive list (no drive is probed)
    and no folder suggestions (no ``isdir`` of the user's folders). Nothing is scanned."""

    def drives(self) -> list[DriveChoice]:
        return []

    def suggestions(self) -> list[Suggestion]:
        return []

    def ai_service(self) -> AIService:
        """AI settings in memory only: the smoke check reads and writes nothing."""
        from whereismygb.gui.aiservice import NullAIService

        return NullAIService()
