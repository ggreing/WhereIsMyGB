"""Scan helpers shared by ``stadv scan`` and the GUI (DESIGN §3.3, §4.1).

The scan itself is ``scan.service.run_scan`` (already UI-neutral: it takes the
data-folder lock, writes ``scan.db`` and judges). This module only holds the defaults
and the result classification both front ends use.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from storage_advisor.core.errors import ExitCode
from storage_advisor.scan.service import ScanOutcome

__all__ = ["default_scan_root", "exit_code_for"]


def default_scan_root() -> Path:
    """``%USERPROFILE%`` on Windows, ``Path.home()`` elsewhere (DESIGN §4.1)."""
    profile = os.environ.get("USERPROFILE", "").strip() if sys.platform == "win32" else ""
    return Path(profile) if profile else Path.home()


def exit_code_for(outcome: ScanOutcome) -> ExitCode:
    """``PARTIAL`` when some folders could not be listed (denied or partial), else ``OK``
    (DESIGN §3.3). Errors on single entries (e.g. a file deleted mid-scan) do not count."""
    stats = outcome.stats
    return ExitCode.PARTIAL if stats.denied_dirs or stats.partial_dirs else ExitCode.OK
