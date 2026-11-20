r"""``whereismygb doctor --export PATH``: the masked diagnostics bundle (DESIGN §10.1).

The bundle holds the doctor JSON and a summary of every completed scan (root, time,
counts, sizes and per-risk finding totals; **no file or folder names** other than the
configured scan roots). ``PATH`` ending in ``.zip`` gives a zip with ``doctor.json`` and
``scan_summary.json``; any other name ending in ``.json`` gives one JSON file.

**Masking** (:class:`Masker`, applied to every string, keys included, before writing):

* SIDs (``S-1-5-21-...`` and other ``S-1-...`` forms) -> ``<SID>``;
* the profile folder (``USERPROFILE``, the ``Profile`` known folder, their canonical
  form) -> ``<USERPROFILE>``, case-insensitive, with ``\`` or ``/`` separators, only where
  the next character ends the path segment;
* the user name (``USERNAME`` and the last segment of the profile path) and the computer
  name (``COMPUTERNAME``) as whole words -> ``<USER>`` / ``<HOST>``.

**Destination** (:func:`check_export_target`): the folder must exist and pass the same
validation as a ``WHEREISMYGB_HOME`` root (``core.appdirs.validate_override_root``: no UNC or
network drive, no drive root, not the profile, a well-known folder or one of their
parents, no link), must not be inside a sync root (OneDrive environment variables,
registered sync roots, sync-client markers in its parents; compared as strings, never
opened) and the file itself, when it exists, must be a regular file.
"""

from __future__ import annotations

import io
import json
import os
import re
import stat
import time
import zipfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from whereismygb import __version__
from whereismygb.core import paths
from whereismygb.core.appdirs import (
    HOME_ENV,
    AppDirs,
    sync_root_warning,
    validate_override_root,
)
from whereismygb.core.errors import ExitCode, UnsafeLocationError, WhereIsMyGBError
from whereismygb.core.models import FindingSource
from whereismygb.rules import context, keys
from whereismygb.scan.router import sync_root_keys
from whereismygb.session.findings import risk_totals
from whereismygb.store import queries
from whereismygb.store.schema import SCAN_DB_NAME, open_scan_db

__all__ = [
    "OWN_TEXT_KEYS",
    "ExportUsageError",
    "Masker",
    "build_bundle",
    "build_masker",
    "check_export_target",
    "masker_for_system",
    "scan_summary",
    "write_bundle",
]

_SID = re.compile(r"\bS-1-\d+(?:-\d+){1,14}\b", re.IGNORECASE)
_SEGMENT_END = r"(?=$|[\\/\s\"'`,;:()\[\]{}<>|])"
# ``<`` / ``>`` keep the placeholders themselves (``<USER>``) from being masked again.
_WORD_EDGE_L = r"(?<![A-Za-z0-9_.$<-])"
_WORD_EDGE_R = r"(?![A-Za-z0-9_$>-])"
#: Keys whose values are whereismygb's own fixed text (check titles, labels, ids): not masked.
#: Masking them only garbles words like "User rules" when the user name is "user".
OWN_TEXT_KEYS = frozenset({"id", "section", "status", "label", "title", "format", "masked"})
_SUFFIXES = (".json", ".zip")


class ExportUsageError(WhereIsMyGBError):
    """``--export`` names a file whereismygb will not write (exit 2)."""

    exit_code = ExitCode.USAGE


@dataclass(frozen=True, slots=True)
class Masker:
    """Ordered ``(pattern, replacement)`` substitutions."""

    rules: tuple[tuple[re.Pattern[str], str], ...]

    def text(self, s: str) -> str:
        for pattern, repl in self.rules:
            s = pattern.sub(repl, s)
        return s

    def data(self, obj: Any, keep: frozenset[str] = frozenset()) -> Any:
        """``obj`` with every string (dict keys included) masked, except the values of the
        keys in ``keep``; other values as they are."""
        if isinstance(obj, str):
            return self.text(obj)
        if isinstance(obj, Mapping):
            return {
                self.data(k, keep): v if k in keep else self.data(v, keep) for k, v in obj.items()
            }
        if isinstance(obj, (list, tuple)):
            return [self.data(v, keep) for v in obj]
        return obj


def _path_pattern(path: str) -> re.Pattern[str] | None:
    text = path.strip().rstrip("\\/")
    if len(text) < 3:
        return None
    parts = re.split(r"[\\/]+", text)
    body = r"[\\/]+".join(re.escape(p) for p in parts)
    return re.compile(body + _SEGMENT_END, re.IGNORECASE)


def _word_pattern(word: str) -> re.Pattern[str] | None:
    word = word.strip()
    if len(word) < 2:
        return None
    return re.compile(_WORD_EDGE_L + re.escape(word) + _WORD_EDGE_R, re.IGNORECASE)


def build_masker(
    *,
    profiles: Iterable[str] = (),
    users: Iterable[str] = (),
    hosts: Iterable[str] = (),
) -> Masker:
    """A masker for these profile paths, user names and computer names (see module doc)."""
    rules: list[tuple[re.Pattern[str], str]] = [(_SID, "<SID>")]
    profile_list = sorted({p for p in profiles if p and p.strip()}, key=len, reverse=True)
    user_list = set(users)
    for prof in profile_list:
        pat = _path_pattern(prof)
        if pat is None:
            continue
        rules.append((pat, "<USERPROFILE>"))
        name = re.split(r"[\\/]+", prof.strip().rstrip("\\/"))[-1]
        if ":" not in name:
            user_list.add(name)
    for u in sorted({u for u in user_list if u}, key=len, reverse=True):
        pat = _word_pattern(u)
        if pat is not None:
            rules.append((pat, "<USER>"))
    for h in sorted({h for h in hosts if h}, key=len, reverse=True):
        pat = _word_pattern(h)
        if pat is not None:
            rules.append((pat, "<HOST>"))
    return Masker(tuple(rules))


def masker_for_system(env: Mapping[str, str] | None = None) -> Masker:
    """The masker for this user: profile from ``USERPROFILE`` and the ``Profile`` known
    folder (plus its canonical form), user from ``USERNAME``, host from ``COMPUTERNAME``."""
    env = os.environ if env is None else env
    profiles = [env.get("USERPROFILE", ""), env.get("HOME", "")]
    try:
        known = context.known_folders_provider().get("Profile")
    except OSError:
        known = None
    if known:
        profiles.append(known)
    for p in list(profiles):
        if p and not paths.is_unc(p):
            canon = context.canonical_provider(p)
            if canon:
                profiles.append(canon)
    return build_masker(
        profiles=profiles,
        users=[env.get("USERNAME", ""), env.get("USER", "")],
        hosts=[env.get("COMPUTERNAME", "")],
    )


# --- scan summary ---------------------------------------------------------------------------------


def scan_summary(db_path: Path) -> list[dict[str, Any]]:
    """Per completed scan: root, time, counts, sizes and finding totals (no item names)."""
    if not db_path.is_file():
        return []
    try:
        conn = open_scan_db(db_path, readonly=True)
    except WhereIsMyGBError:
        return []
    try:
        out: list[dict[str, Any]] = []
        for s in queries.completed_scans(conn):
            t = queries.scan_totals(conn, s.id)
            rows = queries.findings(conn, s.id)
            out.append(
                {
                    "scan": s.scan_uid[:6],
                    "root": s.root,
                    "started_at": s.started_at,
                    "finished_at": s.finished_at,
                    "strategy": s.strategy,
                    "media": s.media.value,
                    "fs_type": s.fs_type,
                    "entries": s.entries,
                    "errors": s.errors,
                    "totals": {
                        "dirs": t.dirs,
                        "files": t.files,
                        "logical_bytes": t.logical,
                        "alloc_bytes": t.alloc,
                        "cloud_only_bytes": t.cloud_logical,
                        "denied_or_partial_dirs": t.denied_dirs,
                        "links_skipped": t.reparse_skipped,
                        "excluded_dirs": t.excluded_dirs,
                    },
                    "findings": {
                        "total": len(rows),
                        "by_risk": risk_totals(rows),
                        "structural": sum(1 for f in rows if f.source == FindingSource.STRUCTURAL),
                        "protected": sum(1 for f in rows if f.source == FindingSource.PROTECTED),
                    },
                }
            )
        return out
    finally:
        conn.close()


def build_bundle(doctor: Mapping[str, Any], dirs: AppDirs | None, masker: Masker) -> dict[str, Any]:
    """The masked bundle: ``{"doctor": ..., "scan_summary": [...]}`` plus a header."""
    summary = scan_summary(dirs.cache / SCAN_DB_NAME) if dirs is not None else []
    bundle = {
        "format": "whereismygb-diagnostics",
        "format_version": 1,
        "whereismygb": __version__,
        "created_at": int(time.time()),
        "masked": ["<USERPROFILE>", "<USER>", "<SID>", "<HOST>"],
        "doctor": doctor,
        "scan_summary": summary,
    }
    masked: dict[str, Any] = masker.data(bundle, OWN_TEXT_KEYS)
    return masked


# --- destination ----------------------------------------------------------------------------------


def _sync_keys(env: Mapping[str, str]) -> list[str]:
    found = list(sync_root_keys(env))
    try:
        registered = context.sync_roots_provider()
    except OSError:
        registered = []
    for p in registered:
        k = keys.string_key(p)
        if k:
            found.append(k)
    return list(dict.fromkeys(found))


def check_export_target(path: str, env: Mapping[str, str] | None = None) -> Path:
    """Validate the ``--export`` destination (see module docstring) and return it.

    Raises:
        ExportUsageError: the name does not end in ``.json`` / ``.zip``, or its folder
            does not exist.
        UnsafeLocationError: the folder or the file is refused.
    """
    env = os.environ if env is None else env
    raw = path.strip()
    if not raw.casefold().endswith(_SUFFIXES):
        raise ExportUsageError(
            f"--export: the file name must end in .json or .zip: {raw}", code="bad_export_name"
        )
    if paths.is_unc(raw):
        raise UnsafeLocationError(f"--export must be a local path, not UNC: {raw}", code="unc")
    target = Path(os.path.abspath(raw))  # noqa: PTH100 - string work, no link resolution
    parent = target.parent
    try:
        validate_override_root(str(parent), env)
    except UnsafeLocationError as exc:
        raise UnsafeLocationError(
            exc.message.replace(HOME_ENV, "the --export folder"), code=exc.code
        ) from None
    if not parent.is_dir():
        raise ExportUsageError(f"--export: the folder {parent} does not exist", code="no_folder")
    pseudo = AppDirs(data=parent, cache=parent, log=parent)
    sync_keys = _sync_keys(env)
    parent_keys = [k for k in (keys.string_key(str(parent)),) if k]
    canon = context.canonical_provider(str(parent))
    if canon:
        ck = keys.string_key(canon)
        if ck:
            parent_keys.append(ck)
    in_sync = sync_root_warning(pseudo, env) is not None or any(
        paths.is_same_or_ancestor(s, k) for s in sync_keys for k in parent_keys
    )
    if not in_sync:
        in_sync = bool(context.ancestor_sync_roots(str(parent), sync_keys)) or any(
            context.entry_exists_provider(paths.join(str(parent), m))
            for m in context.SYNC_ANCESTOR_MARKERS
        )
    if in_sync:
        raise UnsafeLocationError(
            f"--export: {parent} is inside a cloud sync folder; the diagnostics would be "
            "uploaded. Choose a local folder outside it.",
            code="sync_root",
        )
    try:
        st = os.lstat(target)
    except FileNotFoundError:
        return target
    attrs = getattr(st, "st_file_attributes", 0)
    if stat.S_ISLNK(st.st_mode) or attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise UnsafeLocationError(f"--export: {target} is a link", code="reparse")
    if not stat.S_ISREG(st.st_mode):
        raise UnsafeLocationError(f"--export: {target} is not a regular file", code="not_a_file")
    return target


def write_bundle(target: Path, bundle: Mapping[str, Any]) -> None:
    """Write ``bundle`` as JSON, or as a zip with ``doctor.json`` + ``scan_summary.json``."""
    if target.suffix.casefold() == ".zip":
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            head = {k: v for k, v in bundle.items() if k not in ("doctor", "scan_summary")}
            zf.writestr(
                "doctor.json",
                json.dumps({**head, "doctor": bundle["doctor"]}, ensure_ascii=False, indent=2),
            )
            zf.writestr(
                "scan_summary.json",
                json.dumps(bundle["scan_summary"], ensure_ascii=False, indent=2),
            )
        target.write_bytes(buf.getvalue())
    else:
        target.write_text(json.dumps(bundle, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
