r"""What the GUI needs from the system, without Qt (DESIGN §10.5).

:class:`Backend` is the only seam between the Qt widgets and the rest of stadv. The real
implementation (:class:`SystemBackend`) only calls the UI-neutral services the CLI uses:

* scanning: ``scan.service.run_scan`` (data-folder lock, single writer), never with
  ``include_sync_roots``;
* results: ``session.plan.build_execution_plan`` (the plan of ``stadv report --plan``,
  with the ``stadv clean`` pool inside) plus the scan's findings;
* moving: ``session.clean.clean_session`` with ``CleanRequest(select=<checked handles>)``,
  which is exactly ``stadv clean --select <handles> --execute``: the same scan gate,
  identity re-checks, process and sync-root exclusions (``allow_sync_root`` is never
  set), capacity budget, elevation refusal and audit records. Changed items are skipped
  as under ``--yes`` (the GUI does not reconfirm them one by one);
* history and diagnostics: ``trash.history.load_history`` and ``doctor.checks``.

Folder suggestions are computed from known folders and environment strings only. A
candidate inside a cloud sync root (OneDrive environment variables, the OneDrive known
folder, sync roots registered with Windows) or on a drive that is not a local fixed disk
(``GetDriveTypeW``: a mapped network drive could hang) is dropped before anything is
stat'ed; the remaining ones are kept when ``os.path.isdir`` says they exist. Nothing is
listed. :func:`location_problem` applies the same string checks to a folder the user
picks (network, device and mapped network paths are refused with their own message).

Before a move, the executed items are checked against the ones the user confirmed (full
scan uid and path key of every handle); a scan that is gone is reported as such instead
of letting ``build_plan`` fall back to another scan.

Tests replace the whole backend with a fake; nothing here is imported by the CLI.
"""

from __future__ import annotations

import dataclasses
import ntpath
import os
import sqlite3
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from storage_advisor import __version__
from storage_advisor.core import paths
from storage_advisor.core.appdirs import resolve_dirs
from storage_advisor.core.errors import ExitCode, StadvError
from storage_advisor.core.models import DriveType, ProgressCallback, ScanRow, ScanStatus
from storage_advisor.doctor.checks import DoctorProbes, DoctorReport, run_doctor
from storage_advisor.platform import recycle, volume
from storage_advisor.platform.recycle import StorageSense
from storage_advisor.rules import context, keys
from storage_advisor.rules.loader import load_rules
from storage_advisor.rules.model import Rule
from storage_advisor.scan import router
from storage_advisor.scan.service import PhaseCallback, ScanOutcome, run_scan
from storage_advisor.session.clean import CleanSummary, clean_session, never_confirm
from storage_advisor.session.plan import ExecutionPlan, build_execution_plan, recoverable_days
from storage_advisor.session.scan import default_scan_root
from storage_advisor.store import queries
from storage_advisor.store.queries import FindingRow
from storage_advisor.store.schema import SCAN_DB_NAME, open_scan_db
from storage_advisor.trash.history import History, load_history
from storage_advisor.trash.model import Item, ItemResult, Reason
from storage_advisor.trash.service import (
    CleanRequest,
    CleanRuntime,
    Excluded,
    Plan,
    VolumePlan,
    capacity_plan,
)

__all__ = [
    "DOCUMENTS",
    "REPO_URL",
    "Backend",
    "CleanStatus",
    "ExecutionReport",
    "ResultsData",
    "SmokeBackend",
    "Suggestion",
    "SystemBackend",
    "document_location",
    "is_in_sync_root",
    "location_problem",
    "suggest_folders",
    "sync_root_keys",
]

REPO_URL = "https://github.com/ggreing/storage-advisor"


@dataclass(frozen=True, slots=True)
class Suggestion:
    """A folder offered on the home page."""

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
class ResultsData:
    """Everything the results page shows for one scan."""

    scan: ScanRow
    xplan: ExecutionPlan
    plan: Plan
    """The ``stadv clean`` pool of the scan (no filters, no selection)."""
    findings: list[FindingRow]
    rules: dict[str, Rule]
    partial: bool = False
    """Some folders of the scan could not be listed."""
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ExecutionReport:
    """What happened to a confirmed selection."""

    summary: CleanSummary
    not_included: list[Excluded] = field(default_factory=list)
    """Checked handles the plan could not use any more when the move started."""


class Backend(Protocol):
    """System access of the GUI (tests use a fake)."""

    lang: str

    def suggestions(self) -> list[Suggestion]: ...

    def check_location(self, path: str) -> str | None:
        """None when ``path`` may be scanned, else a ``gui.err.<code>`` code."""
        ...

    def latest_scan(self) -> ScanRow | None: ...

    def clean_status(self) -> CleanStatus: ...

    def scan(
        self,
        root: str,
        *,
        progress: ProgressCallback,
        cancel: threading.Event,
        on_phase: PhaseCallback,
    ) -> ScanOutcome: ...

    def load_results(self, scan_uid: str | None = None) -> ResultsData: ...

    def capacity(self, items: Sequence[Item]) -> list[VolumePlan]: ...

    def recoverable_days(self) -> int | None: ...

    def execute(
        self, items: Sequence[Item], on_result: Callable[[ItemResult], None]
    ) -> ExecutionReport:
        """Move the confirmed ``items`` (their handles are planned again under the lock)."""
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
    ) -> None:
        self.lang = lang
        self._runtime_factory = runtime_factory
        self._storage_sense = storage_sense
        self._probes_factory = probes_factory
        self._runtime: CleanRuntime | None = None

    @property
    def runtime(self) -> CleanRuntime:
        if self._runtime is None:
            self._runtime = self._runtime_factory()
        return self._runtime

    def suggestions(self) -> list[Suggestion]:
        return suggest_folders()

    def check_location(self, path: str) -> str | None:
        return location_problem(path)

    def latest_scan(self) -> ScanRow | None:
        try:
            conn = open_scan_db(resolve_dirs().cache / SCAN_DB_NAME, readonly=True)
        except Exception:  # no scan.db yet, or unusable: nothing to offer
            return None
        try:
            return queries.latest_scan(conn)
        except sqlite3.Error:
            return None
        finally:
            conn.close()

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

    def load_results(self, scan_uid: str | None = None) -> ResultsData:
        dirs = resolve_dirs()
        rules = load_rules(dirs.data).by_id
        conn = open_scan_db(dirs.cache / SCAN_DB_NAME, readonly=True)
        try:
            row = (
                queries.scan_by_uid(conn, scan_uid)
                if scan_uid is not None
                else queries.latest_scan(conn)
            )
            if row is None or row.status is not ScanStatus.COMPLETED:
                raise StadvError("no completed scan found; scan a folder first", code="no_scan")
            rt = self.runtime
            xplan = build_execution_plan(
                conn,
                scan=row,
                rules=rules,
                lang=self.lang,
                processes=rt.processes,
                volume_probe=lambda: rt.volume,
                storage_sense=self._storage_sense,
            )
            findings = queries.findings(conn, row.id)
        finally:
            conn.close()
        if xplan.clean_plan is None:  # pragma: no cover - always set by the builder
            raise StadvError("the execution plan has no pool", code="internal")
        return ResultsData(
            scan=xplan.scan, xplan=xplan, plan=xplan.clean_plan, findings=findings, rules=rules
        )

    def capacity(self, items: Sequence[Item]) -> list[VolumePlan]:
        return capacity_plan(items, self.runtime.volume)

    def recoverable_days(self) -> int | None:
        return recoverable_days(self._storage_sense)

    def execute(
        self, items: Sequence[Item], on_result: Callable[[ItemResult], None]
    ) -> ExecutionReport:
        """``stadv clean --select <handles> --execute`` for the confirmed ``items``.

        Raises:
            StadvError: ``scan_not_found`` when the confirmed scan is gone, or a refusal
                of ``CleanSession`` (lock busy, elevated, scan too old or not current).
        """
        confirmed = {i.handle: (i.scan_uid, i.target.path_key) for i in items}
        request = CleanRequest(select=tuple(confirmed))
        with clean_session(request, self.runtime) as session:
            _require_scan(session.db_path, {i.scan_uid for i in items})
            plan = session.open()
            not_included = [e for e in plan.excluded if e.handle in confirmed]
            run: list[Item] = []
            for it in session.items_for(plan.initial):
                uid, key = confirmed.get(it.handle, ("", ""))
                if it.scan_uid != uid:
                    not_included.append(
                        Excluded(
                            it.handle, it.path, Reason.SCAN_NOT_CURRENT, "not the confirmed scan"
                        )
                    )
                elif it.target.path_key != key:
                    not_included.append(
                        Excluded(it.handle, it.path, Reason.PATH_CHANGED, "not the confirmed item")
                    )
                else:
                    run.append(it)
            if not run:
                return ExecutionReport(CleanSummary((), floor=ExitCode.PARTIAL), not_included)
            summary = session.execute(run, confirm_changed=never_confirm, on_result=on_result)
        if not_included and summary.floor is ExitCode.OK:
            summary = dataclasses.replace(summary, floor=ExitCode.PARTIAL)
        return ExecutionReport(summary, not_included)

    def history(self, limit: int = 500) -> History:
        return load_history(resolve_dirs().data, limit=limit)

    def storage_sense(self) -> StorageSense | None:
        try:
            return self._storage_sense()
        except OSError:
            return None

    def diagnostics(self) -> DoctorReport:
        return run_doctor(self._probes_factory(), lang=self.lang)


class SmokeBackend(SystemBackend):
    """The real backend for ``stadv-gui --smoke`` (build check of the frozen exe), minus
    the parts that look at the disk on start-up: no folder suggestions (no ``isdir`` of
    the user's folders) and no previous scan (``scan.db`` is not opened)."""

    def suggestions(self) -> list[Suggestion]:
        return []

    def latest_scan(self) -> ScanRow | None:
        return None


def _require_scan(db_path: Path, uids: set[str]) -> None:
    """The confirmed items must come from one scan that still exists, so the plan is never
    built from another scan (``build_plan`` falls back to the latest one otherwise)."""
    if len(uids) != 1:
        raise StadvError("the selection must come from exactly one scan", code="scan_not_found")
    conn = open_scan_db(db_path, readonly=True)
    try:
        row = queries.scan_by_uid(conn, next(iter(uids)))
    finally:
        conn.close()
    if row is None:
        raise StadvError("the confirmed scan no longer exists; scan again", code="scan_not_found")
