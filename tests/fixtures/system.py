"""Fake system values for the rule engine (no test reads the real registry or known folders)."""

from __future__ import annotations

from pathlib import Path

from storage_advisor.rules import keys
from storage_advisor.rules.context import JudgeContext
from storage_advisor.rules.templates import TemplateContext

__all__ = ["NOW_NS", "fake_known_folders", "make_ctx"]

#: A fixed reference time for age/idle conditions (2026-11-04 00:00 UTC).
NOW_NS = 1_793_750_400 * 1_000_000_000


def fake_known_folders(profile: str) -> dict[str, str]:
    """Known folders of a fake profile (system folders keep their usual C: locations)."""

    def under(*parts: str) -> str:
        return str(Path(profile, *parts))

    return {
        "Profile": profile,
        "UserProfiles": str(Path(profile).parent),
        "Desktop": under("Desktop"),
        "Documents": under("Documents"),
        "Downloads": under("Downloads"),
        "Music": under("Music"),
        "Pictures": under("Pictures"),
        "Videos": under("Videos"),
        "RoamingAppData": under("AppData", "Roaming"),
        "LocalAppData": under("AppData", "Local"),
        "LocalAppDataLow": under("AppData", "LocalLow"),
        "UserProgramFiles": under("AppData", "Local", "Programs"),
        "ProgramFiles": r"C:\Program Files",
        "ProgramFilesX86": r"C:\Program Files (x86)",
        "ProgramData": r"C:\ProgramData",
        "Windows": r"C:\Windows",
        "Public": r"C:\Users\Public",
    }


def make_ctx(
    profile: str = r"C:\Users\alice",
    *,
    temp: str | None = "default",
    env: dict[str, str] | None = None,
    sync: tuple[str, ...] = (),
    tool: tuple[str, ...] = (),
    now_ns: int = NOW_NS,
    drive_fixed: bool = True,
    scan_root: str | None = None,
) -> JudgeContext:
    """A judge context for ``profile``. ``temp="default"`` -> ``<profile>\\AppData\\Local\\Temp``;
    None -> TEMP not set in ``HKCU\\Environment``."""
    user_env: dict[str, str] = {}
    if temp == "default":
        user_env["TEMP"] = str(Path(profile, "AppData", "Local", "Temp"))
    elif temp is not None:
        user_env["TEMP"] = temp
    tctx = TemplateContext(
        known=fake_known_folders(profile),
        user_env=user_env,
        env=env or {},
        sync_root_keys=tuple(k for k in (keys.string_key(s) for s in sync) if k),
        tool_dir_keys=tuple(k for k in (keys.string_key(t) for t in tool) if k),
    )
    profile_key = keys.string_key(profile)
    return JudgeContext(
        templates=tctx,
        profile_key=profile_key,
        profiles_dir_key=keys.parent_key(profile_key) if profile_key else None,
        now_ns=now_ns,
        drive_fixed=drive_fixed,
        scan_root_key=keys.string_key(scan_root) if scan_root else None,
    )
