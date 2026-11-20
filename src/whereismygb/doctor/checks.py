r"""The checks of ``whereismygb doctor`` (DESIGN §10.1, the simple v0.1 version).

Every check is read-only and returns a status (OK / WARN / FAIL / INFO), a one-line
value and, when there is something to do, a one-line hint. ``whereismygb doctor`` exits 1 when
any check FAILs.

Sections and checks:

* **system**: OS build (WARN below Windows 10 22H2), Python / whereismygb version and whether
  this is a frozen executable, token elevation (WARN when elevated, with the ``runas``
  hint of DESIGN §7.4), ``LongPathsEnabled``, the VC++ runtime (INFO: not needed in v0.1)
  and the CPU instruction sets (INFO, for the v0.2 local engine);
* **recycle**: the ``NoRecycleFiles`` / ``RecycleBinSize`` policies, then one check per
  volume through the same ``trash.volume.VolumeGate`` the executor uses (``MaxCapacity``,
  ``NukeOnDelete``, current usage), and Storage Sense (retention days);
* **rules**: sync roots (names from the environment and the registry only; never
  opened), TEMP/TMP of ``HKCU\Environment`` against the process environment, template
  validation (resolved template roots and rules disabled for this run, from the same
  ``rules.context`` / ``rules.matchers`` code the judge uses), user rules in ``rules.d``;
* **data**: data/cache/log folders and their ownership marker, the data-folder lock,
  ``scan.db`` (size, schema version) and the last completed scan per root;
* **engine**: the local AI engine and models (not available in v0.1).

Machine safety (〔v0.1 구현 결정〕): the volume checks run only on the system drive, the
drives of the roots recorded in ``scan.db`` and drives named with ``--volume``; other
drive letters are never enumerated (a virtual cloud drive can report ``DRIVE_FIXED``).
A drive that is not ``DRIVE_FIXED`` gets only ``GetDriveTypeW``; nothing deeper. Sync
roots are reported as strings and never opened.

System access goes through :class:`DoctorProbes` (tests replace every field) and the
providers of ``rules.context`` (already replaced by the test suite).
"""

from __future__ import annotations

import contextlib
import enum
import ntpath
import os
import re
import sqlite3
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any

from whereismygb import __version__
from whereismygb.core.appdirs import (
    MARKER_NAME,
    AppDirs,
    is_owned,
    resolve_dirs,
    sync_root_warning,
)
from whereismygb.core.errors import LockBusyError, WhereIsMyGBError
from whereismygb.core.lock import LOCK_FILE_NAME, DataDirLock
from whereismygb.core.models import DriveType, ScanRow
from whereismygb.core.sizes import format_size
from whereismygb.locales import MESSAGES, tr
from whereismygb.platform import recycle, sysinfo, win_env
from whereismygb.platform.recycle import StorageSense
from whereismygb.platform.sysinfo import MIN_WINDOWS_BUILD, OsInfo
from whereismygb.rules import context
from whereismygb.rules.loader import RuleSet, load_rules
from whereismygb.rules.matchers import compile_rules
from whereismygb.scan.router import SYNC_ROOT_ENVS
from whereismygb.session.history import storage_sense_state
from whereismygb.session.plan import reason_text
from whereismygb.store import queries
from whereismygb.store.schema import SCAN_DB_FILES, SCAN_DB_NAME, SCHEMA_VERSION, open_scan_db
from whereismygb.trash.model import Reason
from whereismygb.trash.service import DEFAULT_MAX_SCAN_AGE_S
from whereismygb.trash.volume import BinState, VolumeGate, VolumeProbe

__all__ = [
    "STATUS_LABELS",
    "Check",
    "DoctorProbes",
    "DoctorReport",
    "Status",
    "doctor_json",
    "normalize_volume",
    "run_doctor",
    "volume_roots",
]


class Status(enum.StrEnum):
    OK = "ok"
    WARN = "warn"
    FAIL = "fail"
    INFO = "info"


STATUS_LABELS = {Status.OK: "OK", Status.WARN: "WARN", Status.FAIL: "FAIL", Status.INFO: "INFO"}
SECTIONS = ("system", "recycle", "rules", "data", "engine")

#: Recycle Bin usage at or above this share of the limit is a warning.
_BIN_NEARLY_FULL = 0.8
_DRIVE = re.compile(r"([A-Za-z]):?\\?")
#: Volume refusals that mean whereismygb cannot recycle on a fixed local drive at all.
_FAIL_REASONS = frozenset(
    {
        Reason.NO_RECYCLE_POLICY,
        Reason.NUKE_ON_DELETE,
        Reason.POLICY_UNKNOWN,
        Reason.CAPACITY_UNKNOWN,
        Reason.NO_VOLUME_GUID,
        Reason.VOLUME_UNKNOWN,
    }
)


@dataclass(frozen=True, slots=True)
class Check:
    id: str
    section: str
    status: Status
    title: str
    value: str
    hint: str = ""
    data: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class DoctorReport:
    checks: list[Check]

    @property
    def failed(self) -> bool:
        return any(c.status is Status.FAIL for c in self.checks)

    def counts(self) -> dict[str, int]:
        return {s.value: sum(1 for c in self.checks if c.status is s) for s in Status}


def _elevated() -> bool:
    return win_env.is_elevated()


def _long_paths() -> bool | None:
    return win_env.long_paths_enabled()


def _vc_runtime() -> str | None:
    return sysinfo.vc_runtime_version()


def _storage_sense() -> StorageSense:
    return recycle.storage_sense()


def _sync_roots() -> list[str]:
    return context.sync_roots_provider()


def _user_env(name: str) -> str | None:
    return context.user_env_provider(name)


@dataclass(frozen=True, slots=True)
class DoctorProbes:
    """System access of the checks (tests replace every field)."""

    platform: str = sys.platform
    os_info: Callable[[], OsInfo] = sysinfo.os_info
    frozen: Callable[[], bool] = sysinfo.is_frozen
    elevated: Callable[[], bool] = _elevated
    long_paths: Callable[[], bool | None] = _long_paths
    vc_runtime: Callable[[], str | None] = _vc_runtime
    cpu: Callable[[], dict[str, bool] | None] = sysinfo.cpu_features
    volume: VolumeProbe = field(default_factory=VolumeProbe)
    storage_sense: Callable[[], StorageSense] = _storage_sense
    sync_roots: Callable[[], list[str]] = _sync_roots
    user_env: Callable[[str], str | None] = _user_env

    @property
    def windows(self) -> bool:
        return self.platform == "win32"


def _check(
    cid: str,
    section: str,
    status: Status,
    lang: str,
    value: str,
    hint: str = "",
    /,
    **data: Any,
) -> Check:
    return Check(cid, section, status, tr(lang, f"doctor.{cid}"), value, hint, dict(data))


def _yes_no(lang: str, value: bool) -> str:
    return tr(lang, "yes" if value else "no")


# --- system -----------------------------------------------------------------------------------


def check_os(p: DoctorProbes, lang: str) -> Check:
    info = p.os_info()
    value = f"{info.system} {info.release} ({info.version}), {info.machine}"
    data = {"system": info.system, "release": info.release, "build": info.build}
    if not p.windows:
        return _check(
            "os", "system", Status.INFO, lang, value, tr(lang, "doctor_hint_tier2"), **data
        )
    if info.build is not None and info.build < MIN_WINDOWS_BUILD:
        hint = tr(lang, "doctor_hint_old_windows")
        return _check("os", "system", Status.WARN, lang, value, hint, **data)
    return _check("os", "system", Status.OK, lang, value, **data)


def check_python(p: DoctorProbes, lang: str) -> Check:
    frozen = p.frozen()
    kind = tr(lang, "doctor_frozen" if frozen else "doctor_not_frozen")
    py = sys.version.split()[0]
    value = f"Python {py}, whereismygb {__version__}, {kind}"
    return _check(
        "python",
        "system",
        Status.OK,
        lang,
        value,
        python=py,
        whereismygb=__version__,
        frozen=frozen,
    )


def check_elevation(p: DoctorProbes, lang: str) -> Check:
    if not p.windows:
        return _check("elevation", "system", Status.INFO, lang, tr(lang, "doctor_na"))
    try:
        elevated = p.elevated()
    except OSError as exc:
        hint = tr(lang, "doctor_hint_elevation_unknown")
        return _check(
            "elevation",
            "system",
            Status.WARN,
            lang,
            tr(lang, "doctor_unknown"),
            hint,
            error=str(exc),
        )
    if elevated:
        hint = tr(lang, "doctor_hint_elevated")
        return _check(
            "elevation",
            "system",
            Status.WARN,
            lang,
            tr(lang, "doctor_elevated"),
            hint,
            elevated=True,
        )
    return _check(
        "elevation", "system", Status.OK, lang, tr(lang, "doctor_not_elevated"), elevated=False
    )


def check_long_paths(p: DoctorProbes, lang: str) -> Check:
    if not p.windows:
        return _check("long_paths", "system", Status.INFO, lang, tr(lang, "doctor_na"))
    value = p.long_paths()
    if value is None:
        return _check(
            "long_paths", "system", Status.INFO, lang, tr(lang, "doctor_unknown"), enabled=None
        )
    if value:
        return _check("long_paths", "system", Status.OK, lang, tr(lang, "doctor_on"), enabled=True)
    hint = tr(lang, "doctor_hint_long_paths")
    return _check(
        "long_paths", "system", Status.INFO, lang, tr(lang, "doctor_off"), hint, enabled=False
    )


def check_vc_runtime(p: DoctorProbes, lang: str) -> Check:
    if not p.windows:
        return _check("vc_runtime", "system", Status.INFO, lang, tr(lang, "doctor_na"))
    version = p.vc_runtime()
    if version is None:
        hint = tr(lang, "doctor_hint_vc_runtime")
        return _check(
            "vc_runtime",
            "system",
            Status.INFO,
            lang,
            tr(lang, "doctor_not_found"),
            hint,
            version=None,
        )
    return _check("vc_runtime", "system", Status.OK, lang, version, version=version)


def check_cpu(p: DoctorProbes, lang: str) -> Check:
    feats = p.cpu()
    hint = tr(lang, "doctor_hint_cpu")
    if feats is None:
        return _check("cpu", "system", Status.INFO, lang, tr(lang, "doctor_na"), hint)
    value = ", ".join(
        f"{name.upper().replace('AVX512F', 'AVX-512F')} {_yes_no(lang, on)}"
        for name, on in feats.items()
    )
    return _check("cpu", "system", Status.INFO, lang, value, hint, **feats)


# --- recycle bin ------------------------------------------------------------------------------


def normalize_volume(text: str) -> str:
    r"""``"d"``, ``"D:"``, ``"d:\"`` -> ``"D:\"``.

    Raises:
        ValueError: not a drive letter.
    """
    m = _DRIVE.fullmatch(text.strip())
    if m is None:
        raise ValueError(f"not a drive letter: {text!r} (examples: C:, D:)")
    return f"{m[1].upper()}:\\"


def volume_roots(
    explicit: Sequence[str], scans: Sequence[ScanRow], env: Mapping[str, str]
) -> list[str]:
    """``--volume`` drives, else the system drive plus the drives of the scanned roots."""
    if explicit:
        return list(dict.fromkeys(normalize_volume(v) for v in explicit))
    roots: list[str] = []
    system = env.get("SystemDrive", "").strip() or "C:"
    for text in (system, *(s.root[:2] for s in scans)):
        try:
            roots.append(normalize_volume(text))
        except ValueError:
            continue
    return list(dict.fromkeys(roots))


def check_recycle_policy(p: DoctorProbes, lang: str) -> Check:
    try:
        no_recycle = p.volume.no_recycle_files()
        percent = p.volume.size_policy()
    except ValueError as exc:
        hint = tr(lang, "doctor_hint_policy_unknown")
        return _check(
            "recycle_policy",
            "recycle",
            Status.FAIL,
            lang,
            tr(lang, "doctor_unreadable"),
            hint,
            error=str(exc),
        )
    size = (
        tr(lang, "doctor_percent", n=percent) if percent is not None else tr(lang, "doctor_not_set")
    )
    value = tr(lang, "doctor_policy_value", no_recycle=_yes_no(lang, no_recycle), size=size)
    data = {"no_recycle_files": no_recycle, "recycle_bin_size_percent": percent}
    if no_recycle:
        hint = tr(lang, "doctor_hint_no_recycle")
        return _check("recycle_policy", "recycle", Status.FAIL, lang, value, hint, **data)
    return _check("recycle_policy", "recycle", Status.OK, lang, value, **data)


def _volume_hint(lang: str, reason: Reason) -> str:
    key = f"doctor_hint_bin.{reason.value}"
    return tr(lang, key) if key in MESSAGES["en"] else tr(lang, "doctor_hint_bin_refused")


def check_volume(p: DoctorProbes, root: str, lang: str) -> Check:
    cid = "recycle_volume"
    title = tr(lang, f"doctor.{cid}", root=root)
    kind = p.volume.drive_type(root)
    data: dict[str, Any] = {"root": root, "drive_type": kind.name}
    if kind is not DriveType.FIXED:
        value = tr(lang, "doctor_not_fixed", kind=kind.name)
        hint = tr(lang, "doctor_hint_not_fixed")
        return Check(cid, "recycle", Status.WARN, title, value, hint, data)
    st = VolumeGate(p.volume).state(root)
    guid = p.volume.volume_guid(root)
    if guid is not None:
        try:
            settings = p.volume.bin_settings(guid)
        except ValueError:
            settings = None
        if settings is not None:
            data["max_capacity_mb"] = settings.max_capacity_mb
            data["nuke_on_delete"] = settings.nuke_on_delete
    if not isinstance(st, BinState):
        reason, detail = st
        data["reason"] = reason.value
        status = Status.FAIL if reason in _FAIL_REASONS else Status.WARN
        value = reason_text(lang, reason.value, detail)
        return Check(cid, "recycle", status, title, value, _volume_hint(lang, reason), data)
    data["capacity_bytes"] = st.capacity
    data["used_bytes"] = st.used
    value = tr(lang, "doctor_bin_value", cap=format_size(st.capacity), used=format_size(st.used))
    if st.capacity and st.used >= _BIN_NEARLY_FULL * st.capacity:
        return Check(
            cid, "recycle", Status.WARN, title, value, tr(lang, "doctor_hint_bin_full"), data
        )
    return Check(cid, "recycle", Status.OK, title, value, "", data)


def check_storage_sense(p: DoctorProbes, lang: str) -> Check:
    try:
        ss = p.storage_sense()
    except OSError:
        ss = StorageSense(None, None)
    data = {"enabled": ss.enabled, "recycle_bin_days": ss.recycle_bin_days}
    value = storage_sense_state(ss, lang)
    days = ss.recoverable_days
    if days is not None:
        hint = tr(lang, "doctor_hint_storage_sense", days=days)
        return _check("storage_sense", "recycle", Status.WARN, lang, value, hint, **data)
    status = (
        Status.INFO
        if ss.enabled is None or (ss.enabled and ss.recycle_bin_days is None)
        else Status.OK
    )
    return _check("storage_sense", "recycle", status, lang, value, **data)


# --- rules ------------------------------------------------------------------------------------


def check_sync_roots(p: DoctorProbes, lang: str, env: Mapping[str, str]) -> Check:
    found: list[str] = []
    if p.windows:
        for name in SYNC_ROOT_ENVS:
            value = env.get(name, "").strip()
            if value and ntpath.isabs(value):
                found.append(value)
    with contextlib.suppress(OSError):
        found.extend(p.sync_roots())
    roots = list(dict.fromkeys(found))
    if not roots:
        return _check(
            "sync_roots", "rules", Status.OK, lang, tr(lang, "doctor_none_found"), roots=[]
        )
    value = tr(lang, "doctor_sync_value", n=len(roots), first=roots[0])
    hint = tr(lang, "doctor_hint_sync")
    return _check("sync_roots", "rules", Status.INFO, lang, value, hint, roots=roots)


def _same_path(a: str, b: str) -> bool:
    def norm(x: str) -> str:
        return ntpath.normcase(ntpath.normpath(x.strip())).rstrip("\\/")

    return norm(a) == norm(b)


def check_temp(p: DoctorProbes, lang: str, env: Mapping[str, str]) -> Check:
    if not p.windows:
        return _check("temp", "rules", Status.INFO, lang, tr(lang, "doctor_na"))
    values: dict[str, Any] = {}
    differ: list[str] = []
    for name in ("TEMP", "TMP"):
        user = p.user_env(name)
        proc = env.get(name, "")
        values[name] = {"user_environment": user, "process": proc or None}
        if user is not None and user.strip() and not _same_path(user, proc):
            differ.append(name)
    if all(v["user_environment"] is None for v in values.values()):
        hint = tr(lang, "doctor_hint_temp_unset")
        return _check(
            "temp", "rules", Status.WARN, lang, tr(lang, "doctor_not_set"), hint, **values
        )
    first = values["TEMP"]["user_environment"] or values["TMP"]["user_environment"] or ""
    if differ:
        value = tr(lang, "doctor_temp_differs", names="/".join(differ))
        hint = tr(lang, "doctor_hint_temp_differs")
        return _check("temp", "rules", Status.WARN, lang, value, hint, **values)
    return _check("temp", "rules", Status.OK, lang, str(first), **values)


def check_templates(
    lang: str, ruleset: RuleSet, dirs: AppDirs | None, env: Mapping[str, str]
) -> Check:
    ctx = context.gather_context(dirs=dirs, env=env)
    compiled, failures = compile_rules(ruleset.enabled, ctx)
    roots: dict[str, str] = {}
    for c in compiled:
        for rp in c.patterns:
            roots.setdefault(rp.pattern.template.text, rp.base_key)
    disabled = [
        {"rule_id": f.rule_id, "template": f.template, "code": f.code, "message": f.message}
        for f in failures
    ]
    data = {
        "reconciled": ctx.reconciled,
        "resolved_roots": dict(sorted(roots.items())),
        "disabled": disabled,
        "enabled_rules": len(ruleset.enabled),
        "usable_rules": len(compiled),
    }
    value = tr(lang, "doctor_templates_value", usable=len(compiled), enabled=len(ruleset.enabled))
    if not ctx.reconciled:
        hint = tr(lang, "doctor_hint_not_reconciled")
        return _check("templates", "rules", Status.WARN, lang, value, hint, **data)
    if failures:
        ids = ", ".join(sorted({f.rule_id for f in failures}))
        hint = tr(lang, "doctor_hint_templates", ids=ids)
        return _check("templates", "rules", Status.WARN, lang, value, hint, **data)
    return _check("templates", "rules", Status.OK, lang, value, **data)


def check_user_rules(lang: str, ruleset: RuleSet, dirs: AppDirs | None) -> Check:
    user_ids = sorted(r.id for r in ruleset.rules if not r.is_builtin)
    errors = [n.message for n in ruleset.notices]
    data = {"files": list(ruleset.user_files), "rule_ids": user_ids, "errors": errors}
    folder = str(dirs.data / "rules.d") if dirs is not None else "rules.d"
    if errors:
        value = tr(
            lang, "doctor_user_rules_value", files=len(ruleset.user_files), rules=len(user_ids)
        )
        hint = tr(lang, "doctor_hint_user_rules_errors", n=len(errors))
        return _check("user_rules", "rules", Status.WARN, lang, value, hint, **data)
    if not ruleset.user_files:
        hint = tr(lang, "doctor_hint_user_rules_none", folder=folder)
        return _check(
            "user_rules", "rules", Status.INFO, lang, tr(lang, "doctor_none"), hint, **data
        )
    value = tr(lang, "doctor_user_rules_value", files=len(ruleset.user_files), rules=len(user_ids))
    if user_ids:
        value += f": {', '.join(user_ids)}"
    return _check("user_rules", "rules", Status.OK, lang, value, **data)


# --- data -------------------------------------------------------------------------------------


def _dir_state(d: Path) -> str:
    """``missing``, ``owned``, ``empty`` (will be claimed), ``foreign`` or ``not_dir``."""
    if not d.exists():
        return "missing"
    if not d.is_dir():
        return "not_dir"
    if is_owned(d):
        return "owned"
    try:
        empty = not (d / MARKER_NAME).exists() and not any(d.iterdir())
    except OSError:
        return "foreign"
    return "empty" if empty else "foreign"


def check_data_dirs(
    lang: str, dirs: AppDirs | None, error: WhereIsMyGBError | None, env: Mapping[str, str]
) -> Check:
    if dirs is None:
        msg = error.message if error is not None else ""
        hint = tr(lang, "doctor_hint_home_refused")
        return _check("data_dirs", "data", Status.FAIL, lang, msg, hint)
    states = {
        name: _dir_state(path)
        for name, path in (("data", dirs.data), ("cache", dirs.cache), ("log", dirs.log))
    }
    data = {
        "data": str(dirs.data),
        "cache": str(dirs.cache),
        "log": str(dirs.log),
        "override": dirs.override_root is not None,
        "states": states,
    }
    value = str(dirs.data) + (" (WHEREISMYGB_HOME)" if dirs.override_root is not None else "")
    if any(s in ("foreign", "not_dir") for s in states.values()):
        hint = tr(lang, "doctor_hint_foreign", marker=MARKER_NAME)
        return _check("data_dirs", "data", Status.FAIL, lang, value, hint, **data)
    warning = sync_root_warning(dirs, env)
    if warning is not None:
        return _check("data_dirs", "data", Status.WARN, lang, value, warning, **data)
    if all(s == "missing" for s in states.values()):
        hint = tr(lang, "doctor_hint_not_created")
        return _check("data_dirs", "data", Status.INFO, lang, value, hint, **data)
    return _check("data_dirs", "data", Status.OK, lang, value, **data)


def check_lock(lang: str, dirs: AppDirs | None) -> Check:
    if dirs is None or not dirs.data.is_dir():
        return _check("lock", "data", Status.INFO, lang, tr(lang, "doctor_not_created"))
    if not (dirs.data / LOCK_FILE_NAME).exists():
        return _check("lock", "data", Status.OK, lang, tr(lang, "doctor_lock_free"), state="free")
    try:
        with DataDirLock(dirs.data):
            pass
    except LockBusyError:
        hint = tr(lang, "doctor_hint_lock_busy")
        return _check(
            "lock", "data", Status.WARN, lang, tr(lang, "doctor_lock_busy"), hint, state="busy"
        )
    except (WhereIsMyGBError, OSError) as exc:
        return _check(
            "lock", "data", Status.WARN, lang, tr(lang, "doctor_unknown"), str(exc), state="unknown"
        )
    return _check("lock", "data", Status.OK, lang, tr(lang, "doctor_lock_free"), state="free")


def _db_size(cache: Path) -> int:
    total = 0
    for name in SCAN_DB_FILES:
        try:
            total += (cache / name).lstat().st_size
        except OSError:
            continue
    return total


def check_scan_db(lang: str, dirs: AppDirs | None) -> tuple[Check, list[ScanRow]]:
    if dirs is None:
        return _check("scan_db", "data", Status.INFO, lang, tr(lang, "doctor_na")), []
    path = dirs.cache / SCAN_DB_NAME
    if not path.is_file():
        hint = tr(lang, "doctor_hint_no_scan")
        return _check(
            "scan_db", "data", Status.INFO, lang, tr(lang, "doctor_not_created"), hint
        ), []
    size = _db_size(dirs.cache)
    try:
        conn = open_scan_db(path, readonly=True)
    except WhereIsMyGBError as exc:
        hint = tr(lang, "doctor_hint_scan_db")
        value = tr(lang, "doctor_scan_db_bad", size=format_size(size), code=exc.code)
        return _check(
            "scan_db", "data", Status.WARN, lang, value, hint, size_bytes=size, error=exc.code
        ), []
    try:
        scans = queries.completed_scans(conn)
    except sqlite3.Error as exc:
        hint = tr(lang, "doctor_hint_scan_db")
        value = tr(lang, "doctor_scan_db_bad", size=format_size(size), code="unreadable")
        return _check(
            "scan_db", "data", Status.WARN, lang, value, hint, size_bytes=size, error=str(exc)
        ), []
    finally:
        conn.close()
    value = tr(
        lang, "doctor_scan_db_value", version=SCHEMA_VERSION, size=format_size(size), n=len(scans)
    )
    return (
        _check(
            "scan_db",
            "data",
            Status.OK,
            lang,
            value,
            size_bytes=size,
            schema_version=SCHEMA_VERSION,
            completed_scans=len(scans),
        ),
        scans,
    )


def check_scans(lang: str, scans: Sequence[ScanRow], now: float) -> Check:
    latest: dict[str, ScanRow] = {}
    for s in scans:  # newest first
        latest.setdefault(s.root_key, s)
    rows = [
        {
            "root": s.root,
            "scan": s.scan_uid[:6],
            "finished_at": s.finished_at,
            "entries": s.entries,
            "errors": s.errors,
        }
        for s in latest.values()
    ]
    if not rows:
        hint = tr(lang, "doctor_hint_no_scan")
        return _check("scans", "data", Status.INFO, lang, tr(lang, "doctor_none"), hint, roots=rows)
    parts = []
    for s in latest.values():
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(s.finished_at or s.started_at))
        parts.append(f"{s.root} ({when}, {s.scan_uid[:6]})")
    value = "; ".join(parts)
    newest = max(s.finished_at or s.started_at for s in latest.values())
    if now - newest > DEFAULT_MAX_SCAN_AGE_S:
        hint = tr(lang, "doctor_hint_scan_old")
        return _check("scans", "data", Status.INFO, lang, value, hint, roots=rows)
    return _check("scans", "data", Status.OK, lang, value, roots=rows)


def check_engine(lang: str) -> Check:
    return _check(
        "engine",
        "engine",
        Status.INFO,
        lang,
        tr(lang, "doctor_engine_value"),
        tr(lang, "doctor_hint_engine"),
    )


# --- run --------------------------------------------------------------------------------------


def _guarded(fn: Callable[[], Check], cid: str, section: str, lang: str) -> Check:
    """A check that raised is reported as WARN instead of stopping ``doctor``."""
    try:
        return fn()
    except Exception as exc:
        value = tr(lang, "doctor_check_failed", error=f"{type(exc).__name__}: {exc}")
        return Check(cid, section, Status.WARN, tr(lang, f"doctor.{cid}", root=""), value)


def run_doctor(
    probes: DoctorProbes | None = None,
    *,
    lang: str = "en",
    volumes: Sequence[str] = (),
    env: Mapping[str, str] | None = None,
    now: float | None = None,
) -> DoctorReport:
    """Run every check (see module docstring); never raises for a failing check.

    Raises:
        ValueError: a ``volumes`` entry is not a drive letter.
    """
    p = probes if probes is not None else DoctorProbes()
    env = os.environ if env is None else env
    now = time.time() if now is None else now
    explicit = [normalize_volume(v) for v in volumes]

    dirs: AppDirs | None
    dirs_error: WhereIsMyGBError | None = None
    try:
        dirs = resolve_dirs(env)
    except WhereIsMyGBError as exc:
        dirs, dirs_error = None, exc

    data_checks = [
        _guarded(lambda: check_data_dirs(lang, dirs, dirs_error, env), "data_dirs", "data", lang),
        _guarded(lambda: check_lock(lang, dirs), "lock", "data", lang),
    ]
    scans: list[ScanRow] = []
    try:
        db_check, scans = check_scan_db(lang, dirs)
    except Exception as exc:
        db_check = Check(
            "scan_db",
            "data",
            Status.WARN,
            tr(lang, "doctor.scan_db"),
            tr(lang, "doctor_check_failed", error=f"{type(exc).__name__}: {exc}"),
        )
    data_checks.append(db_check)
    data_checks.append(_guarded(lambda: check_scans(lang, scans, now), "scans", "data", lang))

    checks = [
        _guarded(lambda: check_os(p, lang), "os", "system", lang),
        _guarded(lambda: check_python(p, lang), "python", "system", lang),
        _guarded(lambda: check_elevation(p, lang), "elevation", "system", lang),
        _guarded(lambda: check_long_paths(p, lang), "long_paths", "system", lang),
        _guarded(lambda: check_vc_runtime(p, lang), "vc_runtime", "system", lang),
        _guarded(lambda: check_cpu(p, lang), "cpu", "system", lang),
    ]
    if p.windows:
        checks.append(
            _guarded(lambda: check_recycle_policy(p, lang), "recycle_policy", "recycle", lang)
        )
        for root in explicit or volume_roots((), scans, env):
            checks.append(
                _guarded(partial(check_volume, p, root, lang), "recycle_volume", "recycle", lang)
            )
    else:
        checks.append(
            _check(
                "recycle_policy",
                "recycle",
                Status.INFO,
                lang,
                tr(lang, "doctor_na"),
                tr(lang, "doctor_hint_tier2"),
            )
        )
    checks.append(_guarded(lambda: check_storage_sense(p, lang), "storage_sense", "recycle", lang))

    checks.append(_guarded(lambda: check_sync_roots(p, lang, env), "sync_roots", "rules", lang))
    checks.append(_guarded(lambda: check_temp(p, lang, env), "temp", "rules", lang))
    ruleset: RuleSet | None = None
    try:
        ruleset = load_rules(dirs.data if dirs is not None else None)
    except Exception as exc:
        checks.append(
            Check(
                "templates",
                "rules",
                Status.FAIL,
                tr(lang, "doctor.templates"),
                tr(lang, "doctor_check_failed", error=f"{type(exc).__name__}: {exc}"),
            )
        )
    if ruleset is not None:
        rs = ruleset
        checks.append(
            _guarded(lambda: check_templates(lang, rs, dirs, env), "templates", "rules", lang)
        )
        checks.append(
            _guarded(lambda: check_user_rules(lang, rs, dirs), "user_rules", "rules", lang)
        )
    checks.extend(data_checks)
    checks.append(check_engine(lang))
    return DoctorReport(checks)


def doctor_json(report: DoctorReport, *, lang: str) -> dict[str, Any]:
    """The ``doctor --json`` document."""
    return {
        "whereismygb": __version__,
        "lang": lang,
        "summary": report.counts(),
        "exit_code": 1 if report.failed else 0,
        "checks": [
            {
                "id": c.id,
                "section": c.section,
                "status": c.status.value,
                "label": STATUS_LABELS[c.status],
                "title": c.title,
                "value": c.value,
                "hint": c.hint or None,
                "data": c.data,
            }
            for c in report.checks
        ],
    }
