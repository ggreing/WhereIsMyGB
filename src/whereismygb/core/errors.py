"""Exception hierarchy and process exit codes (DESIGN §3.3).

Service layers raise these; the CLI maps ``exc.exit_code`` to the process exit status.
"""

from __future__ import annotations

import enum

__all__ = [
    "ExitCode",
    "LockBusyError",
    "PreflightError",
    "ScanDbUnavailableError",
    "ScanRefusedError",
    "WhereIsMyGBError",
    "UnsafeLocationError",
    "WriterError",
]


class ExitCode(enum.IntEnum):
    """Process exit codes: 0 ok, 1 error, 2 usage, 3 safety refusal, 4 partial."""

    OK = 0
    ERROR = 1
    USAGE = 2
    REFUSED = 3
    PARTIAL = 4


class WhereIsMyGBError(Exception):
    """Base class for expected, user-facing failures."""

    exit_code: ExitCode = ExitCode.ERROR

    def __init__(self, message: str, *, code: str = "error") -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        """Stable machine-readable reason (used for ``--json`` and i18n)."""


class UnsafeLocationError(WhereIsMyGBError):
    """A data/cache/log location (or override root) violates the self-owned dir contract."""

    exit_code = ExitCode.REFUSED


class ScanRefusedError(WhereIsMyGBError):
    """The router refuses to scan this root (e.g. ``code="remote"``)."""

    exit_code = ExitCode.REFUSED


class PreflightError(WhereIsMyGBError):
    """The root cannot be examined (missing, not a directory, unreadable)."""


class LockBusyError(WhereIsMyGBError):
    """Another whereismygb process holds the data-directory lock."""


class WriterError(WhereIsMyGBError):
    """The single writer thread failed (e.g. SQLITE_FULL); the scan is aborted."""


class ScanDbUnavailableError(WhereIsMyGBError):
    """scan.db is missing, has another schema version, or has no matching completed scan."""
