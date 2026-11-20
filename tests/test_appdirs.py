"""Tests for the self-owned directory contract (DESIGN §9.2). Everything stays in tmp_path."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from whereismygb.core import appdirs
from whereismygb.core.appdirs import (
    HOME_ENV,
    MARKER_NAME,
    OWNED_SUBDIR,
    AppDirs,
    app_dirs,
    ensure_dirs,
    is_owned,
    read_install_id,
    resolve_dirs,
    validate_override_root,
)
from whereismygb.core.errors import ExitCode, UnsafeLocationError

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows path semantics")
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX path semantics")


def _env(tmp_path: Path, **extra: str) -> dict[str, str]:
    """An isolated environment whose profile lives inside tmp_path."""
    profile = tmp_path / "profile"
    env = {"USERPROFILE": str(profile), "HOME": str(profile)}
    env.update(extra)
    return env


def _code(exc: pytest.ExceptionInfo[UnsafeLocationError]) -> str:
    return exc.value.code


# --- resolve_dirs ------------------------------------------------------------------------------


def test_default_dirs_use_platformdirs_without_creating(tmp_path: Path) -> None:
    dirs = resolve_dirs(_env(tmp_path))
    assert dirs.override_root is None
    for p in (dirs.data, dirs.cache, dirs.log):
        assert p.is_absolute()
        assert "WhereIsMyGB" in p.parts
    if sys.platform == "win32":
        # appauthor=False: no "<author>\<app>" nesting, Local (not Roaming) AppData.
        assert dirs.data.name == "WhereIsMyGB"
        assert dirs.data.parent.name == "Local"
        assert dirs.data.parent.name.casefold() == "local"


def test_blank_override_is_ignored(tmp_path: Path) -> None:
    assert resolve_dirs(_env(tmp_path, **{HOME_ENV: "   "})).override_root is None


def test_override_layout(tmp_path: Path) -> None:
    root = tmp_path / "home"
    dirs = resolve_dirs(_env(tmp_path, **{HOME_ENV: str(root)}))
    assert dirs.override_root == root
    assert dirs.data == root / OWNED_SUBDIR
    assert dirs.cache == root / OWNED_SUBDIR / "cache"
    assert dirs.log == root / OWNED_SUBDIR / "logs"
    assert not root.exists()  # resolve_dirs never creates anything


# --- validate_override_root --------------------------------------------------------------------


def test_override_relative_is_refused(tmp_path: Path) -> None:
    with pytest.raises(UnsafeLocationError) as exc:
        validate_override_root("relative/dir", _env(tmp_path))
    assert _code(exc) == "not_absolute"
    assert exc.value.exit_code is ExitCode.REFUSED


@windows_only
@pytest.mark.parametrize("raw", ["C:\\", "c:/", "D:\\.", "C:\\Windows\\.."])
def test_override_drive_root_is_refused(tmp_path: Path, raw: str) -> None:
    with pytest.raises(UnsafeLocationError) as exc:
        validate_override_root(raw, _env(tmp_path))
    assert _code(exc) == "drive_root"


@windows_only
@pytest.mark.parametrize("raw", ["C:", "\\whereismygb", "C:whereismygb"])
def test_override_drive_relative_is_refused(tmp_path: Path, raw: str) -> None:
    with pytest.raises(UnsafeLocationError) as exc:
        validate_override_root(raw, _env(tmp_path))
    assert _code(exc) == "not_absolute"


@windows_only
@pytest.mark.parametrize(
    "raw",
    ["\\\\server\\share\\whereismygb", "//server/share/whereismygb", "\\\\?\\C:\\x", "\\\\.\\C:\\x",
     "\\\\?\\UNC\\server\\share"],
)  # fmt: skip
def test_override_unc_and_device_paths_are_refused(tmp_path: Path, raw: str) -> None:
    with pytest.raises(UnsafeLocationError) as exc:
        validate_override_root(raw, _env(tmp_path))
    assert _code(exc) == "unc"


@posix_only
def test_override_posix_root_is_refused(tmp_path: Path) -> None:
    with pytest.raises(UnsafeLocationError) as exc:
        validate_override_root("/", _env(tmp_path))
    assert _code(exc) == "drive_root"


def test_override_profile_and_ancestors_are_refused(tmp_path: Path) -> None:
    env = _env(tmp_path)
    profile = Path(env["USERPROFILE"])
    for raw in (profile, tmp_path, Path(str(profile) + os.sep)):
        with pytest.raises(UnsafeLocationError) as exc:
            validate_override_root(raw, env)
        assert _code(exc) == "protected_folder"


@windows_only
def test_override_profile_comparison_is_case_insensitive(tmp_path: Path) -> None:
    env = _env(tmp_path)
    with pytest.raises(UnsafeLocationError):
        validate_override_root(env["USERPROFILE"].upper(), env)


@windows_only
@pytest.mark.parametrize("sub", ["Desktop", "Documents", "Downloads", "AppData"])
def test_override_known_folders_are_refused(tmp_path: Path, sub: str) -> None:
    env = _env(tmp_path)
    with pytest.raises(UnsafeLocationError) as exc:
        validate_override_root(Path(env["USERPROFILE"]) / sub, env)
    assert _code(exc) == "protected_folder"


@windows_only
def test_override_env_known_folder_is_refused(tmp_path: Path) -> None:
    pf = tmp_path / "Program Files"
    env = _env(tmp_path, ProgramFiles=str(pf))
    with pytest.raises(UnsafeLocationError):
        validate_override_root(pf, env)


def test_override_inside_profile_subfolder_is_allowed(tmp_path: Path) -> None:
    env = _env(tmp_path)
    target = Path(env["USERPROFILE"]) / "Documents" / "tools"
    assert validate_override_root(target, env) == target


def test_override_segment_prefix_is_not_an_ancestor(tmp_path: Path) -> None:
    env = _env(tmp_path)
    sibling = tmp_path / "profile2"  # shares a string prefix with "profile"
    assert validate_override_root(sibling, env) == sibling


def test_override_existing_file_is_refused(tmp_path: Path) -> None:
    f = tmp_path / "afile"
    f.write_text("x", encoding="utf-8")
    with pytest.raises(UnsafeLocationError) as exc:
        validate_override_root(f, _env(tmp_path))
    assert _code(exc) == "not_a_directory"


def test_override_symlink_is_refused(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("creating symlinks is not permitted here")
    with pytest.raises(UnsafeLocationError) as exc:
        validate_override_root(link, _env(tmp_path))
    assert _code(exc) == "reparse"


@windows_only
def test_override_junction_is_refused(tmp_path: Path) -> None:
    import _winapi

    real = tmp_path / "real"
    real.mkdir()
    junction = tmp_path / "junction"
    _winapi.CreateJunction(str(real), str(junction))
    with pytest.raises(UnsafeLocationError) as exc:
        validate_override_root(junction, _env(tmp_path))
    assert _code(exc) == "reparse"


# --- ensure_dirs / markers ---------------------------------------------------------------------


def _override_dirs(tmp_path: Path) -> AppDirs:
    return resolve_dirs(_env(tmp_path, **{HOME_ENV: str(tmp_path / "home")}))


def test_ensure_dirs_creates_marked_dirs(tmp_path: Path) -> None:
    dirs = ensure_dirs(_override_dirs(tmp_path))
    ids = set()
    for d in (dirs.data, dirs.cache, dirs.log):
        assert d.is_dir()
        assert is_owned(d)
        payload = json.loads((d / MARKER_NAME).read_text(encoding="utf-8"))
        assert payload["app"] == "WhereIsMyGB"
        ids.add(payload["install_id"])
    assert len(ids) == 1
    # Only the owned subfolder is created under the override root.
    assert [p.name for p in (tmp_path / "home").iterdir()] == [OWNED_SUBDIR]


def test_ensure_dirs_is_idempotent_and_keeps_install_id(tmp_path: Path) -> None:
    dirs = ensure_dirs(_override_dirs(tmp_path))
    first = read_install_id(dirs.data)
    (dirs.cache / "scan.db").write_bytes(b"")
    ensure_dirs(dirs)
    assert read_install_id(dirs.data) == first
    assert read_install_id(dirs.cache) == first


def test_app_dirs_with_env(tmp_path: Path) -> None:
    dirs = app_dirs(_env(tmp_path, **{HOME_ENV: str(tmp_path / "home")}))
    assert is_owned(dirs.data)


def test_foreign_nonempty_dir_is_not_adopted(tmp_path: Path) -> None:
    dirs = _override_dirs(tmp_path)
    dirs.data.mkdir(parents=True)
    (dirs.data / "someone_elses.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(UnsafeLocationError) as exc:
        ensure_dirs(dirs)
    assert _code(exc) == "not_owned"
    assert not (dirs.data / MARKER_NAME).exists()
    assert (dirs.data / "someone_elses.txt").read_text(encoding="utf-8") == "keep"


def test_empty_existing_dir_is_adopted(tmp_path: Path) -> None:
    dirs = _override_dirs(tmp_path)
    dirs.data.mkdir(parents=True)
    ensure_dirs(dirs)
    assert is_owned(dirs.data)


@pytest.mark.parametrize(
    "content",
    ['{"app": "other", "install_id": "x"}', "not json", '{"app": "whereismygb"}', "[]"],
)
def test_invalid_marker_is_not_ownership(tmp_path: Path, content: str) -> None:
    d = tmp_path / "d"
    d.mkdir()
    (d / MARKER_NAME).write_text(content, encoding="utf-8")
    assert not is_owned(d)
    dirs = AppDirs(data=d, cache=d / "cache", log=d / "logs")
    with pytest.raises(UnsafeLocationError):
        ensure_dirs(dirs)
    assert (d / MARKER_NAME).read_text(encoding="utf-8") == content  # never overwritten


def test_marker_directory_is_not_ownership(tmp_path: Path) -> None:
    d = tmp_path / "d"
    (d / MARKER_NAME).mkdir(parents=True)
    assert not is_owned(d)


def test_owned_dir_that_is_a_file_is_refused(tmp_path: Path) -> None:
    dirs = _override_dirs(tmp_path)
    dirs.data.parent.mkdir(parents=True)
    dirs.data.write_text("x", encoding="utf-8")
    with pytest.raises(UnsafeLocationError) as exc:
        ensure_dirs(dirs)
    assert _code(exc) == "not_a_directory"


def test_owned_dir_symlink_is_refused(tmp_path: Path) -> None:
    dirs = _override_dirs(tmp_path)
    real = tmp_path / "real"
    real.mkdir()
    dirs.data.parent.mkdir(parents=True)
    try:
        dirs.data.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("creating symlinks is not permitted here")
    with pytest.raises(UnsafeLocationError) as exc:
        ensure_dirs(dirs)
    assert _code(exc) == "reparse"
    assert not any(real.iterdir())


def test_convenience_accessors_honor_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(HOME_ENV, str(tmp_path / "home"))
    assert appdirs.data_dir() == tmp_path / "home" / OWNED_SUBDIR
    assert appdirs.cache_dir() == tmp_path / "home" / OWNED_SUBDIR / "cache"
    assert appdirs.log_dir() == tmp_path / "home" / OWNED_SUBDIR / "logs"


# --- resolved-form checks (review finding: string-only checks were bypassable) ------------------


@windows_only
def test_override_8dot3_alias_of_profile_is_refused(tmp_path: Path) -> None:
    from whereismygb.platform import _win32 as w

    profile = tmp_path / "a long profile name"
    profile.mkdir()
    short = w.short_path_name(str(profile))
    if short.casefold() == str(profile).casefold():
        pytest.skip("8.3 short names are disabled on this volume")
    env = {"USERPROFILE": str(profile), "HOME": str(profile)}
    with pytest.raises(UnsafeLocationError) as exc:
        validate_override_root(short, env)
    assert _code(exc) == "protected_folder"
    with pytest.raises(UnsafeLocationError) as exc:
        validate_override_root(Path(short) / "Documents", env)
    assert _code(exc) == "protected_folder"


@windows_only
def test_override_through_a_junction_into_a_known_folder_is_refused(tmp_path: Path) -> None:
    import _winapi

    env = _env(tmp_path)
    profile = Path(env["USERPROFILE"])
    (profile / "Documents").mkdir(parents=True)
    junction = tmp_path / "shortcut"
    _winapi.CreateJunction(str(profile), str(junction))
    try:
        # String-wise this is an unrelated folder; resolved it is %USERPROFILE%\Documents.
        with pytest.raises(UnsafeLocationError) as exc:
            validate_override_root(junction / "Documents", env)
        assert _code(exc) == "protected_folder"
        # Below a known folder is fine, also when reached through the junction.
        allowed = junction / "Documents" / "tools"
        assert validate_override_root(allowed, env) == allowed
    finally:
        junction.rmdir()  # removes the junction itself, never the target


@windows_only
def test_override_that_resolves_to_unc_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from whereismygb.core import paths

    monkeypatch.setattr(paths, "canonical", lambda _p: "\\\\server.invalid\\share\\whereismygb")
    with pytest.raises(UnsafeLocationError) as exc:
        validate_override_root(tmp_path / "via-link", _env(tmp_path))
    assert _code(exc) == "unc"


@windows_only
def test_check_local_location_uses_the_resolved_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from whereismygb.core import lock, paths

    monkeypatch.setattr(paths, "canonical", lambda _p: "\\\\server.invalid\\share\\cache")
    with pytest.raises(UnsafeLocationError) as exc:
        lock.check_local_location(tmp_path / "cache")
    assert _code(exc) == "unc"


@windows_only
def test_sync_root_warning(tmp_path: Path) -> None:
    from whereismygb.core.appdirs import sync_root_warning

    onedrive = tmp_path / "profile" / "OneDrive"
    inside = AppDirs(data=onedrive / "tools" / "whereismygb-data", cache=tmp_path, log=tmp_path)
    outside = AppDirs(data=tmp_path / "local" / "whereismygb-data", cache=tmp_path, log=tmp_path)
    env = {"OneDrive": str(onedrive), "OneDriveCommercial": "", "OneDriveConsumer": "rel"}
    message = sync_root_warning(inside, env)
    assert message is not None and str(onedrive) in message
    assert sync_root_warning(outside, env) is None
    assert sync_root_warning(inside, {}) is None
