r"""Suite-wide guards: no test may reach the real profile, the real app folders or OneDrive.

* Session start: abort the run when pytest's base temp directory is inside a OneDrive
  folder or (on Windows) not on the C: volume. Every tree the tests build lives there.
* Every test: known folders, ``HKCU\Environment`` TEMP/TMP, registered sync roots and the
  UI language are fakes derived from the isolated profile (``fixtures.system``); nothing
  reads the real registry.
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


@pytest.fixture(autouse=True)
def _fake_system_values(monkeypatch: pytest.MonkeyPatch) -> None:
    r"""Known folders, ``HKCU\Environment``, registered sync roots and the UI language come
    from fakes derived from the isolated profile: tests never read the real registry and
    the rule engine never sees the real user's folders. Tests override the providers in
    ``storage_advisor.rules.context`` (or ``storage_advisor.locales``) when they need to."""
    import os

    from fixtures.system import fake_known_folders
    from storage_advisor import locales
    from storage_advisor.rules import context

    def known() -> dict[str, str]:
        profile = os.environ["USERPROFILE"]
        return fake_known_folders(profile)

    def user_env(name: str) -> str | None:
        if name in ("TEMP", "TMP"):
            return str(Path(os.environ["USERPROFILE"], "AppData", "Local", "Temp"))
        return None

    monkeypatch.setattr(context, "known_folders_provider", known)
    monkeypatch.setattr(context, "user_env_provider", user_env)
    monkeypatch.setattr(context, "sync_roots_provider", list)
    # No junctions in test trees: canonical form == configured form. No sync markers above
    # any scan root. Tests that need either replace these.
    monkeypatch.setattr(context, "canonical_provider", lambda p: p)
    monkeypatch.setattr(context, "entry_exists_provider", lambda p: False)
    monkeypatch.setattr(locales, "ui_language_provider", lambda: None)
    monkeypatch.delenv("STADV_LANG", raising=False)
    # Recycle Bin / Storage Sense registry values: nothing set unless a test says so.
    from storage_advisor.platform import recycle

    monkeypatch.setattr(recycle, "registry_reader", lambda hive, sub, name: None)
    # Drive enumeration: tests inject a fake DriveApi. Every real call behind
    # drives.system_api (whenever that api was built, however it was imported) and
    # GetLogicalDrives itself fail, so no test can list or probe the machine's drives
    # (ADR-0011). The volume/media functions used by scans of tmp_path stay real.
    from storage_advisor.platform import drives

    def no_real_drive_call(*_a: object) -> object:
        raise AssertionError("tests must pass a fake DriveApi to platform.drives")

    for name in (
        "_sys_logical_drives",
        "_sys_drive_type",
        "_sys_volume_info",
        "_sys_disk_free",
        "_sys_dos_device",
        "_sys_media",
    ):
        monkeypatch.setattr(drives, name, no_real_drive_call)
    if sys.platform == "win32":
        from storage_advisor.platform import _win32

        monkeypatch.setattr(_win32, "GetLogicalDrives", no_real_drive_call)
