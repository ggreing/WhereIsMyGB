"""Per-data-directory exclusive process lock (DESIGN §5.1). Owner: store agent.

Windows: ``msvcrt.locking(fd, LK_NBLCK, 1)`` on byte 0 of ``<data_dir>/whereismygb.lock``;
POSIX: ``fcntl.flock(fd, LOCK_EX | LOCK_NB)``. The lock file is created if missing and
never deleted (it is a known self-owned file name). The data dir must be local: UNC and
device paths and DRIVE_REMOTE drives (``platform.volume.drive_type``) are refused with
``UnsafeLocationError`` (SQLite WAL does not work on network file systems).

The lock is held per open file handle, so a second :class:`DataDirLock` on the same
directory fails even inside the same process.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import TracebackType
from typing import Self

from whereismygb.core.errors import LockBusyError, UnsafeLocationError
from whereismygb.core.models import DriveType

__all__ = ["LOCK_FILE_NAME", "DataDirLock", "check_local_location"]

LOCK_FILE_NAME = "whereismygb.lock"

_IS_WINDOWS = sys.platform == "win32"


def check_local_location(path: Path) -> None:
    r"""Refuse locations where the data/cache files must not live (DESIGN §5.1, ADR-0005).

    Refused with ``UnsafeLocationError``:

    * ``code="unc"``: UNC and device paths (``\\server\share``, ``//server/share``,
      ``\\?\...``, ``\\.\...``). Device paths are refused too: the owned directories are
      always plain drive-letter paths.
    * ``code="remote"``: Windows drive letters whose ``GetDriveTypeW`` is DRIVE_REMOTE
      (mapped network drives).

    The raw string is checked first (no file system access for refused input). Then, on
    Windows, the path is canonicalized (``core.paths.canonical``: longest existing prefix,
    intermediate junctions and symlinks resolved, final component not followed) and the
    canonical form is checked again, so a junction or symlink in the middle of the path
    cannot lead to a share or a network drive.
    """
    raw = os.fspath(path)
    _check_local_string(raw, raw)
    if not _IS_WINDOWS:
        return
    from whereismygb.core import paths

    try:
        canon = paths.canonical(raw)
    except OSError:
        return  # nothing of it exists yet: the raw checks are all there is
    _check_local_string(canon, raw)


def _check_local_string(candidate: str, shown: str) -> None:
    if _IS_WINDOWS and candidate.startswith(("\\\\", "//")):
        raise UnsafeLocationError(
            f"whereismygb data must be on a local drive, not a UNC/device path: {shown}", code="unc"
        )
    if not _IS_WINDOWS:
        return
    drive = os.path.splitdrive(candidate)[0]
    if len(drive) == 2 and drive[1] == ":":
        # Imported lazily: platform modules depend on core, not the other way round.
        from whereismygb.platform.volume import drive_type

        if drive_type(drive + "\\") == DriveType.REMOTE:
            raise UnsafeLocationError(
                f"whereismygb data must be on a local drive, not a network drive: {shown}",
                code="remote",
            )


class DataDirLock:
    """Non-blocking exclusive lock; use as ``with DataDirLock(dirs.data): ...``.

    Raises (from ``__enter__``):
        LockBusyError: another process (or another handle) holds the lock.
        UnsafeLocationError: ``data_dir`` is UNC or on a remote drive.
        OSError: the lock file cannot be created or opened.
    """

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self.path = data_dir / LOCK_FILE_NAME
        self._fd: int | None = None

    @property
    def held(self) -> bool:
        """True while this object holds the lock."""
        return self._fd is not None

    def __enter__(self) -> Self:
        if self._fd is not None:
            raise RuntimeError("DataDirLock is not re-entrant")
        check_local_location(self.data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOINHERIT", 0)
        fd = os.open(self.path, flags, 0o600)
        try:
            _lock(fd)
        except OSError as exc:
            os.close(fd)
            raise LockBusyError(
                f"another whereismygb process is using {self.data_dir} (lock file {self.path})",
                code="lock_busy",
            ) from exc
        except BaseException:
            os.close(fd)
            raise
        self._fd = fd
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.release()

    def release(self) -> None:
        """Release the lock and close the handle. Idempotent."""
        fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            _unlock(fd)
        except OSError:
            pass  # closing the handle releases the lock anyway
        finally:
            os.close(fd)


if sys.platform == "win32":
    import msvcrt

    def _lock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

    def _unlock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _lock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)
