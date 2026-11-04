"""``scan.router`` routing and default excludes (DESIGN §4.1, §4.2). Pure or tmp_path only."""

from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path

import pytest

from storage_advisor.core import paths
from storage_advisor.core.appdirs import HOME_ENV, OWNED_SUBDIR
from storage_advisor.core.errors import ExitCode, ScanRefusedError
from storage_advisor.core.models import DriveType, FsType, Media, Preflight, ScanStrategy
from storage_advisor.scan import router
from storage_advisor.scan.router import (
    DEFAULT_EXCLUDE_NAMES,
    MAX_WORKERS,
    SEQUENTIAL_MEDIA_MAX_WORKERS,
    default_exclude_keys,
    parallel_workers,
    plan,
)


def make_preflight(root: str, media: Media = Media.SSD, *, remote: bool = False) -> Preflight:
    return Preflight(
        root_input=root,
        root=root,
        root_key=paths.key_from_canonical(root),
        volume_root=None,
        volume_guid=None,
        fs_type=FsType.NTFS,
        fs_name="NTFS",
        drive_type=DriveType.REMOTE if remote else DriveType.FIXED,
        media=media,
        cluster_size=4096,
        volume_serial=None,
        free_bytes=0,
        total_bytes=0,
        is_remote=remote,
        is_subst=False,
        elevated=False,
    )


@pytest.fixture
def pre(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Preflight:
    # No real exclude probing in routing tests: profile/appdirs keys come from tmp_path env.
    monkeypatch.setattr(router, "default_exclude_keys", lambda *_a, **_k: ())
    return make_preflight(paths.canonical(tmp_path))


@pytest.mark.parametrize(("cpus", "expected"), [(1, 4), (4, 4), (6, 6), (8, 8), (32, 8)])
def test_parallel_workers_bounds(cpus: int, expected: int) -> None:
    assert parallel_workers(cpus) == expected


def test_ssd_is_parallel(pre: Preflight) -> None:
    p = plan(pre)
    assert p.strategy is ScanStrategy.SCANDIR_PARALLEL
    assert p.workers == parallel_workers()
    assert 4 <= p.workers <= 8
    assert p.exclude_names == DEFAULT_EXCLUDE_NAMES
    assert "SSD" in p.reason


@pytest.mark.parametrize("media", [Media.HDD, Media.UNKNOWN])
def test_hdd_and_unknown_are_sequential(pre: Preflight, media: Media) -> None:
    p = plan(replace(pre, media=media))
    assert p.strategy is ScanStrategy.SCANDIR_SEQUENTIAL
    assert p.workers == 1


def test_worker_override(pre: Preflight) -> None:
    assert plan(pre, workers=1).strategy is ScanStrategy.SCANDIR_SEQUENTIAL
    ssd = plan(pre, workers=3)
    assert ssd.strategy is ScanStrategy.SCANDIR_PARALLEL and ssd.workers == 3
    assert "capped" not in ssd.reason
    with pytest.raises(ValueError, match="workers"):
        plan(pre, workers=0)


def test_worker_override_is_clamped(pre: Preflight) -> None:
    huge = plan(pre, workers=500)
    assert huge.workers == MAX_WORKERS
    assert "capped" in huge.reason and "500" in huge.reason


@pytest.mark.parametrize("media", [Media.HDD, Media.UNKNOWN])
def test_worker_override_on_sequential_media_is_capped(pre: Preflight, media: Media) -> None:
    two = plan(replace(pre, media=media), workers=2)
    assert two.workers == 2 and two.strategy is ScanStrategy.SCANDIR_PARALLEL
    capped = plan(replace(pre, media=media), workers=8)
    assert capped.workers == SEQUENTIAL_MEDIA_MAX_WORKERS
    assert "capped" in capped.reason
    assert plan(replace(pre, media=media), workers=1).workers == 1


def test_sync_root_is_refused_unless_opted_in(pre: Preflight) -> None:
    sync_pre = replace(pre, root_sync=True)
    with pytest.raises(ScanRefusedError) as ei:
        plan(sync_pre)
    assert ei.value.code == "sync_root"
    assert ei.value.exit_code is ExitCode.REFUSED
    opted = plan(sync_pre, include_sync_roots=True)
    assert opted.descend_sync_dirs
    assert not plan(pre).descend_sync_dirs


@pytest.mark.skipif(sys.platform != "win32", reason="OneDrive environment variables")
def test_root_inside_onedrive_env_is_refused(tmp_path: Path) -> None:
    onedrive = paths.join(paths.canonical(tmp_path), "OneDrive")
    env = {"OneDrive": onedrive, "USERPROFILE": str(tmp_path / "nobody"), HOME_ENV: str(tmp_path)}
    inside = make_preflight(paths.join(onedrive, "Documents"))
    with pytest.raises(ScanRefusedError) as ei:
        plan(inside, env=env)
    assert ei.value.code == "sync_root"
    assert plan(inside, env=env, include_sync_roots=True).descend_sync_dirs


@pytest.mark.skipif(sys.platform != "win32", reason="OneDrive environment variables")
def test_onedrive_env_roots_are_excluded_without_touching_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile = paths.canonical(tmp_path)
    onedrive = paths.join(profile, "OneDrive")
    env = {
        "OneDrive": onedrive + "\\",
        "OneDriveCommercial": paths.join(profile, "OneDrive - Work"),
        "OneDriveConsumer": "relative\\ignored",
        "USERPROFILE": str(tmp_path / "nobody"),
        HOME_ENV: str(tmp_path),
    }
    touched: list[str] = []
    real_canonical = paths.canonical

    def spy(p: object) -> str:
        touched.append(str(p))
        return real_canonical(p)  # type: ignore[arg-type]

    monkeypatch.setattr(paths, "canonical", spy)
    keys = router.sync_root_keys(env)
    assert keys == (
        paths.key_from_canonical(onedrive),
        paths.key_from_canonical(paths.join(profile, "OneDrive - Work")),
    )
    assert touched == [], "sync roots are compared as strings, never opened"
    excl = default_exclude_keys(make_preflight(profile), env)
    assert set(keys) <= set(excl)
    opted = default_exclude_keys(make_preflight(profile), env, include_sync_roots=True)
    assert not set(keys) & set(opted)


@pytest.mark.parametrize(("media", "remote"), [(Media.REMOTE, False), (Media.SSD, True)])
def test_remote_is_refused(pre: Preflight, media: Media, remote: bool) -> None:
    with pytest.raises(ScanRefusedError) as ei:
        plan(replace(pre, media=media, is_remote=remote))
    assert ei.value.code == "remote"
    assert ei.value.exit_code is ExitCode.REFUSED


def test_exclude_keys_only_strictly_inside_root(pre: Preflight) -> None:
    root = pre.root
    inside = paths.key_from_canonical(paths.join(root, "inside"))
    sibling = paths.key_from_canonical(root + "2")
    parent = paths.key_from_canonical(str(Path(root).parent))
    p = plan(pre, extra_excludes=(inside, inside, sibling, parent, pre.root_key))
    assert p.exclude_keys == (inside,)


def test_default_excludes_other_profiles(tmp_path: Path) -> None:
    users = tmp_path / "Users"
    for name in ("me", "other", "Public", "Default", "All Users"):
        (users / name).mkdir(parents=True)
    (users / "desktop.ini").write_bytes(b"")
    env = {
        "USERPROFILE": str(users / "me"),
        "HOME": str(users / "me"),
        HOME_ENV: str(tmp_path / "h"),
    }

    canon_users = paths.canonical(users)
    keys = default_exclude_keys(make_preflight(canon_users), env)
    other = paths.key_from_canonical(paths.join(canon_users, "other"))
    assert other in keys
    for kept in ("me", "Public", "Default", "All Users", "desktop.ini"):
        assert paths.key_from_canonical(paths.join(canon_users, kept)) not in keys

    # A root inside the current profile cannot reach other profiles: nothing is listed.
    inner = paths.canonical(users / "me")
    assert other not in default_exclude_keys(make_preflight(inner), env)


def test_default_excludes_own_dirs(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    env = {HOME_ENV: str(home), "USERPROFILE": str(tmp_path / "nobody"), "HOME": str(tmp_path)}
    pre = make_preflight(paths.canonical(tmp_path))
    keys = default_exclude_keys(pre, env)
    own = paths.path_key(home / OWNED_SUBDIR)
    assert own in keys


@pytest.mark.skipif(sys.platform != "win32", reason="Windows namespaces")
def test_default_excludes_windows_namespaces(tmp_path: Path) -> None:
    env = {"USERPROFILE": str(tmp_path / "nobody"), HOME_ENV: str(tmp_path)}
    keys = default_exclude_keys(make_preflight(paths.canonical(tmp_path)), env)
    assert "\\\\wsl$" in keys
    assert "\\\\wsl.localhost" in keys
    assert any("globalroot" in k for k in keys)
