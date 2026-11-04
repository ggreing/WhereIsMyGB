"""Pre-flight checks for a scan root (DESIGN §4.1). Owner: scanner agent."""

from __future__ import annotations

import os
import sys

from storage_advisor.core import paths
from storage_advisor.core.attrs import (
    EntryKind,
    classify_entry,
    is_directory,
    is_reparse,
    posix_attrs,
)
from storage_advisor.core.errors import PreflightError, ScanRefusedError
from storage_advisor.core.models import DriveType, FsType, Media, Notice, Preflight
from storage_advisor.core.paths import StrPath
from storage_advisor.platform import fileid, media, volume, win_env

__all__ = ["FALLBACK_CLUSTER_SIZE", "run_preflight"]

_IS_WINDOWS = sys.platform == "win32"

#: Cluster size assumed when the volume cannot be queried (the NTFS default).
FALLBACK_CLUSTER_SIZE = 4096

# Namespaces refused before any file system call (compared casefolded, ``\`` separators).
_DEVICE_NAMESPACE_PREFIXES = ("\\\\.\\", "\\\\?\\globalroot")


def _lstat_attrs(path: str) -> tuple[int, int]:
    """``(attrs, reparse_tag)`` of ``path`` without following a final reparse point and
    without opening it when it is a cloud entry.

    Windows: ``platform.fileid.entry_stat``, which reads the entry from its parent's
    directory listing (``FindFirstFileExW``); only drive roots and entries whose parent
    cannot be listed fall back to ``GetFileAttributesW`` (+ ``os.stat`` for plain entries).
    ``os.stat(follow_symlinks=False)`` is not used for cloud-tagged roots because Windows
    only stops at name-surrogate reparse points and would open a Cloud Files entry through
    the cloud filter. POSIX: ``os.lstat``.

    Raises:
        OSError: if the path cannot be examined (``FileNotFoundError`` if it is missing).
    """
    st = fileid.entry_stat(path)
    if _IS_WINDOWS:
        return st.st_file_attributes, st.st_reparse_tag
    return posix_attrs(st.st_mode, os.path.basename(path.rstrip("/")))  # noqa: PTH119


def _input_drive(root_input: str) -> str | None:
    """Return ``"X:"`` if the user's input starts with a drive letter, else None."""
    if len(root_input) >= 2 and root_input[1] == ":" and root_input[0].isalpha():
        return root_input[:2]
    return None


def _refuse_remote_or_device(root_input: str, abs_input: str) -> None:
    r"""Refuse network and device roots before any file system call touches them.

    Windows only (pure string checks plus one ``GetDriveTypeW`` on the bare drive root,
    which does not open the share): UNC input (``\\server\share``, ``\\?\UNC\``,
    ``\\.\UNC\``, ``\\wsl$``), other ``\\.\`` and ``\\?\GLOBALROOT`` device namespaces, and
    drive letters whose type is DRIVE_REMOTE (mapped network drives). A root that only
    reaches the network through a link is caught after canonicalization.

    Raises:
        ScanRefusedError: ``code="remote"`` or ``code="device_path"``.
    """
    if not _IS_WINDOWS:
        return
    folded = root_input.replace("/", "\\").casefold()
    if paths.is_unc(root_input) or paths.is_unc(abs_input):
        raise ScanRefusedError(
            f"refusing to scan a network location: {root_input} (remote scans are not supported)",
            code="remote",
        )
    if folded.startswith(_DEVICE_NAMESPACE_PREFIXES):
        raise ScanRefusedError(
            f"refusing to scan a device path: {root_input}; pass a folder path such as C:\\...",
            code="device_path",
        )
    drive = _input_drive(abs_input)
    if drive is not None and volume.drive_type(drive + "\\") is DriveType.REMOTE:
        raise ScanRefusedError(
            f"refusing to scan a network drive: {root_input} (remote scans are not supported)",
            code="remote",
        )


def _with_sep(path: str) -> str:
    """Append a trailing separator (``GetDriveTypeW`` wants a root path ending in one)."""
    return path if path.endswith(("\\", "/")) else path + os.sep


def run_preflight(root: StrPath) -> Preflight:
    """Collect facts about ``root``; make no routing decisions (that is ``router.plan``).

    Steps: ``paths.canonical`` -> ``paths.key_from_canonical`` -> ``volume.volume_path_name``
    -> ``volume_guid_for_root`` -> ``volume_info`` -> ``drive_type`` -> ``is_subst_drive``
    (on the *input* drive letter) -> ``media.detect_media`` -> ``volume.disk_free`` ->
    ``win_env.is_elevated`` (OSError -> None). Individual probe failures become ``Notice``
    warnings and fallback values (UNKNOWN media, cluster_size 4096 with a warning, etc.);
    only the conditions below raise. Never opens file contents, and never opens the root
    itself when it is a cloud entry (its attributes come from the parent listing).

    Network and device roots are refused before any file system call (only a
    ``GetDriveTypeW`` on the bare drive root is made), so a share is never contacted.

    Raises:
        ScanRefusedError: ``code="remote"`` for UNC input or a mapped network drive,
            ``code="device_path"`` for ``\\\\.\\`` / ``\\\\?\\GLOBALROOT`` input.
        PreflightError: ``code="not_found"`` if the root does not exist,
            ``code="not_a_directory"`` if it is not a directory,
            ``code="root_is_reparse"`` if the canonical root itself is a reparse point other
            than a Cloud Files tag (the user is told to pass the link target instead),
            ``code="bad_name"`` if the root path is not valid Unicode (lone surrogate),
            ``code="unreadable"`` if the root exists but its metadata cannot be read.
    """
    root_input = os.fspath(root)
    warnings: list[Notice] = []

    abs_input = os.path.abspath(root_input)  # noqa: PTH100 - string level, no link following
    _refuse_remote_or_device(root_input, abs_input)
    if not paths.is_storable(abs_input):
        raise PreflightError(
            f"the path is not valid Unicode: {paths.display_name(abs_input)}", code="bad_name"
        )

    # Existence first: canonical() tolerates missing tails by design. The extended form
    # keeps roots longer than MAX_PATH working without the LongPathsEnabled policy.
    try:
        _lstat_attrs(paths.to_extended(abs_input))
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise PreflightError(f"path does not exist: {root_input}", code="not_found") from exc
    except OSError as exc:
        raise PreflightError(
            f"cannot examine {root_input}: {exc.strerror or exc}", code="unreadable"
        ) from exc

    try:
        canon = paths.canonical(root_input)
    except OSError as exc:
        raise PreflightError(
            f"cannot resolve {root_input}: {exc.strerror or exc}", code="unreadable"
        ) from exc
    if paths.is_unc(canon):
        # Reached the network through a link (or a mapped drive the type probe missed).
        raise ScanRefusedError(
            f"refusing to scan a network location: {canon} (remote scans are not supported)",
            code="remote",
        )
    root_key = paths.key_from_canonical(canon)

    try:
        attrs, tag = _lstat_attrs(paths.to_extended(canon))
    except FileNotFoundError as exc:
        raise PreflightError(f"path does not exist: {canon}", code="not_found") from exc
    except OSError as exc:
        raise PreflightError(
            f"cannot examine {canon}: {exc.strerror or exc}", code="unreadable"
        ) from exc

    dir_flag = is_directory(attrs)
    kind = classify_entry(attrs, tag, dir_flag)
    if kind in (EntryKind.LINK_DIR, EntryKind.LINK_FILE, EntryKind.NON_LINK_REPARSE_FILE):
        raise PreflightError(
            f"the scan root is a link or reparse point ({canon}); pass the folder it points "
            "to instead",
            code="root_is_reparse",
        )
    if not dir_flag:
        raise PreflightError(f"not a directory: {canon}", code="not_a_directory")
    if kind is EntryKind.CLOUD_DIR:
        warnings.append(
            Notice(
                "root_cloud_placeholder",
                "the scan root is a cloud-only placeholder folder; it will not be listed",
            )
        )
    elif is_reparse(attrs):
        warnings.append(
            Notice("root_cloud_tagged", "the scan root is a cloud sync folder (contents local)")
        )
    root_sync = kind is EntryKind.SYNC_DIR

    # Volume probes. Each failure is a warning plus a fallback value.
    volume_root: str | None
    try:
        volume_root = volume.volume_path_name(canon)
    except OSError as exc:
        volume_root = None
        warnings.append(Notice("volume_path_failed", f"volume lookup failed: {exc}"))

    volume_guid = volume.volume_guid_for_root(volume_root) if volume_root else None
    probe_root = volume_root or canon

    fs_name = "unknown"
    fs_type = FsType.UNKNOWN
    cluster_size = FALLBACK_CLUSTER_SIZE
    volume_serial: int | None = None
    try:
        info = volume.volume_info(probe_root)
    except OSError as exc:
        warnings.append(
            Notice(
                "volume_info_failed",
                f"file system query failed ({exc}); assuming {FALLBACK_CLUSTER_SIZE}-byte clusters",
            )
        )
    else:
        fs_name = info.fs_name
        fs_type = info.fs_type
        volume_serial = info.serial
        if info.cluster_size > 0:
            cluster_size = info.cluster_size
        else:
            warnings.append(
                Notice(
                    "cluster_size_unknown",
                    f"cluster size unknown; assuming {FALLBACK_CLUSTER_SIZE} bytes",
                )
            )

    dtype = volume.drive_type(_with_sep(probe_root))

    drive = _input_drive(root_input)
    is_subst = bool(drive) and volume.is_subst_drive(drive or "")
    if is_subst:
        warnings.append(
            Notice("subst_drive", f"{drive} is a SUBST drive; scanning the real path {canon}")
        )

    is_remote = paths.is_unc(canon) or paths.is_unc(root_input) or dtype is DriveType.REMOTE
    detected = media.detect_media(volume_root or canon)
    if is_remote:
        detected = Media.REMOTE
    elif detected is Media.UNKNOWN:
        warnings.append(Notice("media_unknown", "storage medium unknown; scanning sequentially"))

    free_bytes = total_bytes = 0
    try:
        free_bytes, total_bytes = volume.disk_free(volume_root or canon)
    except OSError as exc:
        warnings.append(Notice("disk_free_failed", f"free space query failed: {exc}"))

    elevated: bool | None
    try:
        elevated = win_env.is_elevated()
    except OSError:
        elevated = None
        warnings.append(Notice("elevation_unknown", "could not determine token elevation"))

    return Preflight(
        root_input=root_input,
        root=canon,
        root_key=root_key,
        volume_root=volume_root,
        volume_guid=volume_guid,
        fs_type=fs_type,
        fs_name=fs_name,
        drive_type=dtype,
        media=detected,
        cluster_size=cluster_size,
        volume_serial=volume_serial,
        free_bytes=free_bytes,
        total_bytes=total_bytes,
        is_remote=is_remote,
        is_subst=is_subst,
        elevated=elevated,
        warnings=tuple(warnings),
        root_sync=root_sync,
    )
