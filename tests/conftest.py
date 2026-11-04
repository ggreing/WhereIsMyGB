"""Suite-wide guards: no test may reach the real profile, the real app folders or OneDrive.

* Session start: abort the run when pytest's base temp directory is inside a OneDrive
  folder or (on Windows) not on the C: volume. Every tree the tests build lives there.
* Every test: ``STADV_HOME``, ``USERPROFILE``, ``HOME`` and ``LOCALAPPDATA`` point at a
  fresh folder of their own, and the OneDrive variables at a folder that does not exist.
  ``default_scan_root()``, ``resolve_dirs()`` and the sync-root keys therefore never name a
  real location. Tests that need other values override them with ``monkeypatch``.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_ONEDRIVE_ENVS = ("OneDrive", "OneDriveConsumer", "OneDriveCommercial")


def _unsafe_reason(base: Path) -> str | None:
    text = str(base)
    if "onedrive" in text.casefold():
        return f"pytest's temp directory {text} is inside a OneDrive folder"
    if sys.platform == "win32" and text[:2].casefold() != "c:":
        return f"pytest's temp directory {text} is not on the C: volume"
    return None


@pytest.fixture(scope="session", autouse=True)
def _safe_basetemp(tmp_path_factory: pytest.TempPathFactory) -> None:
    reason = _unsafe_reason(tmp_path_factory.getbasetemp())
    if reason is not None:
        pytest.exit(f"refusing to run the suite: {reason}", returncode=3)


@pytest.fixture(autouse=True)
def _isolated_env(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = tmp_path_factory.mktemp("env")
    profile = base / "profile"
    profile.mkdir()
    local = profile / "AppData" / "Local"
    local.mkdir(parents=True)
    monkeypatch.setenv("STADV_HOME", str(base / "stadv-home"))
    monkeypatch.setenv("USERPROFILE", str(profile))
    monkeypatch.setenv("HOME", str(profile))
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    for name in _ONEDRIVE_ENVS:
        monkeypatch.setenv(name, str(profile / "OneDrive"))
