r"""``stadv doctor`` checks (DESIGN §10.1): every check with fakes for its OK / WARN / FAIL /
INFO paths, ``run_doctor`` as a whole and the CLI. Nothing reads the real registry, token
or Recycle Bin: the probes are fakes and the conftest replaces the registry readers."""

from __future__ import annotations

import dataclasses
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from fixtures.doctor import TEMP
from fixtures.doctor import fake_probes as probes
from fixtures.scandb import Spec, write_scan
from fixtures.trash import volume_probe
from storage_advisor.cli import doctor_cmd
from storage_advisor.cli.app import app
from storage_advisor.core.appdirs import MARKER_NAME, ensure_dirs, resolve_dirs
from storage_advisor.core.lock import LOCK_FILE_NAME, DataDirLock
from storage_advisor.core.models import DriveType, FsType, VolumeInfo
from storage_advisor.doctor import checks
from storage_advisor.doctor.checks import DoctorProbes, Status, run_doctor
from storage_advisor.platform import recycle, sysinfo
from storage_advisor.platform.recycle import BinSettings, StorageSense
from storage_advisor.platform.sysinfo import OsInfo
from storage_advisor.rules import context
from storage_advisor.rules.loader import USER_RULES_DIR, RuleSet, load_rules
from storage_advisor.store.schema import SCAN_DB_NAME, SCHEMA_VERSION

runner = CliRunner()
WIN = sys.platform == "win32"

USER_RULE = """\
schema_version: 1
rules:
  - id: mine.renders
    name: {en: "Render cache"}
    category: app
    platforms: [windows, macos, linux]
    risk: likely_safe
    target: dir
    match: {kind: project_artifact, dir_name: render_cache}
    action: trash
    added_in: "0.1.0"
    verified_on: ["my PC"]
"""


def by_id(report: checks.DoctorReport) -> dict[str, checks.Check]:
    return {c.id: c for c in report.checks}


# --- system -----------------------------------------------------------------------------------


def test_os_check() -> None:
    assert checks.check_os(probes(), "en").status is Status.OK
    old = probes(os_info=lambda: OsInfo("Windows", "10", "10.0.17763", 17763, "AMD64"))
    c = checks.check_os(old, "en")
    assert c.status is Status.WARN and "22H2" in c.hint
    c = checks.check_os(probes(platform="linux"), "en")
    assert c.status is Status.INFO and "Windows only" in c.hint


def test_python_check() -> None:
    c = checks.check_python(probes(), "en")
    assert c.status is Status.OK and "not frozen" in c.value and c.data["frozen"] is False
    c = checks.check_python(probes(frozen=lambda: True), "ko")
    assert "frozen" in c.value and c.title == "런타임"


def test_elevation_check() -> None:
    assert checks.check_elevation(probes(), "en").status is Status.OK
    c = checks.check_elevation(probes(elevated=lambda: True), "en")
    assert c.status is Status.WARN and "runas /trustlevel:0x20000" in c.hint

    def boom() -> bool:
        raise OSError("token")

    c = checks.check_elevation(probes(elevated=boom), "en")
    assert c.status is Status.WARN and c.value == "unknown" and "refuses" in c.hint
    assert checks.check_elevation(probes(platform="darwin"), "en").status is Status.INFO


def test_long_paths_check() -> None:
    assert checks.check_long_paths(probes(), "en").status is Status.OK
    c = checks.check_long_paths(probes(long_paths=lambda: False), "en")
    assert c.status is Status.INFO and c.value == "off" and c.hint
    c = checks.check_long_paths(probes(long_paths=lambda: None), "en")
    assert c.status is Status.INFO and c.value == "unknown"
    assert checks.check_long_paths(probes(platform="linux"), "en").status is Status.INFO


def test_vc_runtime_and_cpu_checks() -> None:
    c = checks.check_vc_runtime(probes(), "en")
    assert c.status is Status.OK and c.value == "v14.40.33810.00"
    c = checks.check_vc_runtime(probes(vc_runtime=lambda: None), "en")
    assert c.status is Status.INFO and "v0.2" in c.hint
    assert checks.check_vc_runtime(probes(platform="linux"), "en").status is Status.INFO
    c = checks.check_cpu(probes(), "en")
    assert c.status is Status.INFO and c.value == "AVX yes, AVX2 yes, AVX-512F no"
    assert c.data == {"avx": True, "avx2": True, "avx512f": False}
    c = checks.check_cpu(probes(cpu=lambda: None), "en")
    assert c.status is Status.INFO and "not applicable" in c.value


def test_sysinfo_vc_runtime_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    values: dict[tuple[str, str, str], object] = {}
    monkeypatch.setattr(recycle, "registry_reader", lambda h, s, n: values.get((h, s, n)))
    x64 = r"SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes\x64"
    wow = r"SOFTWARE\WOW6432Node\Microsoft\VisualStudio\14.0\VC\Runtimes\x64"
    assert sysinfo.vc_runtime_version("AMD64") is None
    values[("HKLM", wow, "Installed")] = 1
    assert sysinfo.vc_runtime_version("AMD64") == "installed"
    values[("HKLM", wow, "Version")] = " v14.1 "
    assert sysinfo.vc_runtime_version("AMD64") == "v14.1"
    values[("HKLM", x64, "Installed")] = True  # a bool is not a DWORD 1
    values[("HKLM", x64, "Version")] = "v99"
    assert sysinfo.vc_runtime_version("AMD64") == "v14.1"
    values[("HKLM", x64, "Installed")] = 1
    assert sysinfo.vc_runtime_version("AMD64") == "v99"
    assert sysinfo.vc_runtime_version("sparc") is None


def test_sysinfo_probes(monkeypatch: pytest.MonkeyPatch) -> None:
    info = sysinfo.os_info()
    assert info.system and info.machine
    if WIN:
        assert info.system == "Windows" and info.build is not None
        feats = sysinfo.cpu_features()
        assert feats is not None and set(feats) == {"avx", "avx2", "avx512f"}
    else:
        assert info.build is None and sysinfo.cpu_features() is None
    assert sysinfo.is_frozen() is False
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert sysinfo.is_frozen() is True


# --- recycle bin ------------------------------------------------------------------------------


def test_recycle_policy_check() -> None:
    c = checks.check_recycle_policy(probes(), "en")
    assert c.status is Status.OK and c.value == "NoRecycleFiles no, RecycleBinSize not set"
    c = checks.check_recycle_policy(probes(volume=volume_probe(policy=10)), "en")
    assert c.status is Status.OK and "10%" in c.value
    c = checks.check_recycle_policy(probes(volume=volume_probe(no_recycle=True)), "en")
    assert c.status is Status.FAIL and "refuses everything" in c.hint

    def bad() -> bool:
        raise ValueError("REG_SZ")

    vp = dataclasses.replace(volume_probe(), no_recycle_files=bad)
    c = checks.check_recycle_policy(probes(volume=vp), "en")
    assert c.status is Status.FAIL and c.value == "unreadable"


def test_volume_check_ok_and_nearly_full() -> None:
    c = checks.check_volume(probes(), "C:\\", "en")
    assert c.status is Status.OK and c.title == "Recycle Bin C:\\"
    assert c.value == "limit 1.0 GB, 1.0 KB in use"
    assert c.data["max_capacity_mb"] == 1024 and c.data["nuke_on_delete"] is False
    full = probes(volume=volume_probe(used=900 * 1024 * 1024))
    c = checks.check_volume(full, "C:\\", "en")
    assert c.status is Status.WARN and "nearly full" in c.hint


def test_volume_check_refusals() -> None:
    c = checks.check_volume(probes(volume=volume_probe(nuke=True)), "C:\\", "en")
    assert c.status is Status.FAIL and c.data["reason"] == "nuke_on_delete"
    assert "Custom size" in c.hint
    c = checks.check_volume(probes(volume=volume_probe(capacity_mb=None)), "C:\\", "en")
    assert c.status is Status.FAIL and "Recycle Bin properties" in c.hint
    fat = dataclasses.replace(
        volume_probe(), volume_info=lambda r: VolumeInfo("FAT32", FsType.FAT32, 1, 4096)
    )
    c = checks.check_volume(probes(volume=fat), "C:\\", "en")
    assert c.status is Status.WARN and "NTFS and ReFS" in c.hint

    def bad_settings(guid: str) -> BinSettings:
        raise ValueError("REG_SZ")

    vp = dataclasses.replace(volume_probe(), bin_settings=bad_settings)
    c = checks.check_volume(probes(volume=vp), "C:\\", "en")
    assert c.status is Status.FAIL and c.data["reason"] == "policy_unknown"
    assert "max_capacity_mb" not in c.data and "refuses items" in c.hint
    no_guid = dataclasses.replace(volume_probe(), volume_guid=lambda r: None)
    c = checks.check_volume(probes(volume=no_guid), "C:\\", "en")
    assert c.status is Status.FAIL and c.data["reason"] == "no_volume_guid"


def test_volume_check_not_fixed_goes_no_deeper() -> None:
    def forbidden(*_a: object) -> object:
        raise AssertionError("a non-fixed drive must not be probed further")

    vp = dataclasses.replace(
        volume_probe(),
        drive_type=lambda r: DriveType.REMOVABLE,
        volume_path_name=forbidden,
        volume_guid=forbidden,
        bin_usage=forbidden,
        bin_settings=forbidden,
    )
    c = checks.check_volume(probes(volume=vp), "E:\\", "en")
    assert c.status is Status.WARN and "REMOVABLE" in c.value


def test_storage_sense_check() -> None:
    c = checks.check_storage_sense(probes(storage_sense=lambda: StorageSense(True, 30)), "en")
    assert c.status is Status.WARN and "30 day(s)" in c.hint and "after 30" in c.value
    c = checks.check_storage_sense(probes(), "en")
    assert c.status is Status.OK and c.value == "off"
    c = checks.check_storage_sense(probes(storage_sense=lambda: StorageSense(True, 0)), "en")
    assert c.status is Status.OK and "never" in c.value
    c = checks.check_storage_sense(probes(storage_sense=lambda: StorageSense(True, None)), "en")
    assert c.status is Status.INFO
    c = checks.check_storage_sense(probes(storage_sense=lambda: StorageSense(None, None)), "en")
    assert c.status is Status.INFO and c.value == "unknown"

    def boom() -> StorageSense:
        raise OSError("registry")

    assert checks.check_storage_sense(probes(storage_sense=boom), "en").status is Status.INFO


def test_volume_roots_and_normalize() -> None:
    assert checks.normalize_volume("d") == "D:\\"
    assert checks.normalize_volume(" e:\\ ") == "E:\\"
    with pytest.raises(ValueError, match="drive letter"):
        checks.normalize_volume("C:\\Users")
    row = write_scan_row(r"D:\data")
    assert checks.volume_roots((), [row], {"SystemDrive": "C:"}) == ["C:\\", "D:\\"]
    assert checks.volume_roots((), [], {}) == ["C:\\"]
    assert checks.volume_roots(("f:",), [row], {}) == ["F:\\"]
    weird = dataclasses.replace(row, root="/home/x")
    assert checks.volume_roots((), [weird], {"SystemDrive": "C:"}) == ["C:\\"]


def write_scan_row(root: str) -> Any:
    from storage_advisor.core.models import Media, ScanRow, ScanStatus

    return ScanRow(1, "abcdef01", root, root.casefold(), 1, 2, ScanStatus.COMPLETED, "s", Media.SSD,
                   "NTFS", 1, 4096, 10, 0)  # fmt: skip


# --- rules ------------------------------------------------------------------------------------


def test_sync_roots_check() -> None:
    c = checks.check_sync_roots(probes(), "en", {})
    assert c.status is Status.OK and c.data["roots"] == []
    env = {"OneDrive": r"C:\Users\alice\OneDrive", "OneDriveCommercial": "relative"}
    reg = probes(sync_roots=lambda: [r"C:\Users\alice\OneDrive", r"C:\Sync\Box"])
    c = checks.check_sync_roots(reg, "en", env)
    assert c.status is Status.INFO
    assert c.data["roots"] == [r"C:\Users\alice\OneDrive", r"C:\Sync\Box"]
    assert "2 found" in c.value and "--allow-sync-root" in c.hint

    def boom() -> list[str]:
        raise OSError("registry")

    c = checks.check_sync_roots(probes(platform="linux", sync_roots=boom), "en", env)
    assert c.status is Status.OK  # the OneDrive variables are Windows-only


def test_temp_check() -> None:
    c = checks.check_temp(probes(), "en", {"TEMP": TEMP.lower(), "TMP": TEMP + "\\"})
    assert c.status is Status.OK and c.value == TEMP
    c = checks.check_temp(probes(), "en", {"TEMP": r"C:\Other", "TMP": TEMP})
    assert c.status is Status.WARN and "TEMP differs" in c.value
    c = checks.check_temp(probes(user_env=lambda n: None), "en", {"TEMP": TEMP})
    assert c.status is Status.WARN and c.value == "not set"
    assert checks.check_temp(probes(platform="linux"), "en", {}).status is Status.INFO


@pytest.mark.skipif(not WIN, reason="Windows templates")
def test_templates_check(monkeypatch: pytest.MonkeyPatch) -> None:
    rs = load_rules(None)
    c = checks.check_templates("en", rs, resolve_dirs(), os.environ)
    assert c.status is Status.OK, c.hint
    assert c.data["usable_rules"] == c.data["enabled_rules"] and c.data["reconciled"]
    assert "${KNOWN:LocalAppData}" in c.data["resolved_roots"]
    monkeypatch.setattr(context, "user_env_provider", lambda n: "C:\\")
    c = checks.check_templates("en", rs, resolve_dirs(), os.environ)
    assert c.status is Status.WARN and "windows.user_temp" in c.hint
    assert any(d["rule_id"] == "windows.user_temp" for d in c.data["disabled"])
    monkeypatch.setattr(context, "canonical_provider", lambda p: None)
    c = checks.check_templates("en", rs, None, os.environ)
    assert c.status is Status.WARN and "fail closed" in c.hint


def test_user_rules_check(tmp_path: Path) -> None:
    dirs = resolve_dirs()
    rs = load_rules(tmp_path)
    c = checks.check_user_rules("en", rs, dirs)
    assert c.status is Status.INFO and "rules.d" in c.hint
    folder = tmp_path / USER_RULES_DIR
    folder.mkdir()
    (folder / "good.yaml").write_text(USER_RULE, encoding="utf-8")
    c = checks.check_user_rules("en", load_rules(tmp_path), dirs)
    assert c.status is Status.OK and c.value == "1 file(s), 1 rule(s): mine.renders"
    (folder / "bad.yaml").write_text("not: [valid", encoding="utf-8")
    c = checks.check_user_rules("en", load_rules(tmp_path), None)
    assert c.status is Status.WARN and c.data["errors"] and "1 problem" in c.hint


# --- data -------------------------------------------------------------------------------------


def test_data_dirs_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = dict(os.environ)
    dirs = resolve_dirs(env)
    c = checks.check_data_dirs("en", dirs, None, env)
    assert c.status is Status.INFO and c.data["states"]["data"] == "missing"
    ensure_dirs(dirs)
    c = checks.check_data_dirs("en", dirs, None, env)
    assert c.status is Status.OK and "(STADV_HOME)" in c.value
    synced = {**env, "OneDrive": str(dirs.override_root)}
    c = checks.check_data_dirs("en", dirs, None, synced)
    assert c.status is Status.WARN and "sync folder" in c.hint
    (dirs.log / MARKER_NAME).unlink()
    (dirs.log / "foreign.txt").write_text("x")
    c = checks.check_data_dirs("en", dirs, None, env)
    assert c.status is Status.FAIL and c.data["states"]["log"] == "foreign"
    (dirs.log / "foreign.txt").unlink()
    c = checks.check_data_dirs("en", dirs, None, env)
    assert c.status is Status.OK and c.data["states"]["log"] == "empty"
    from storage_advisor.core.errors import UnsafeLocationError

    err = UnsafeLocationError("STADV_HOME must be an absolute path: x", code="not_absolute")
    c = checks.check_data_dirs("en", None, err, env)
    assert c.status is Status.FAIL and "absolute" in c.value


def test_lock_check() -> None:
    dirs = resolve_dirs()
    assert checks.check_lock("en", dirs).status is Status.INFO
    assert checks.check_lock("en", None).status is Status.INFO
    ensure_dirs(dirs)
    c = checks.check_lock("en", dirs)
    assert c.status is Status.OK and c.data["state"] == "free"
    assert not (dirs.data / LOCK_FILE_NAME).exists()  # doctor creates nothing
    with DataDirLock(dirs.data):
        c = checks.check_lock("en", dirs)
        assert c.status is Status.WARN and c.data["state"] == "busy"
    c = checks.check_lock("en", dirs)
    assert c.status is Status.OK and c.data["state"] == "free"


@pytest.mark.skipif(not WIN, reason="Windows paths")
def test_scan_db_and_scans_checks() -> None:
    dirs = resolve_dirs()
    c, scans = checks.check_scan_db("en", dirs)
    assert c.status is Status.INFO and scans == []
    assert checks.check_scan_db("en", None)[0].status is Status.INFO
    c = checks.check_scans("en", [], now=0)
    assert c.status is Status.INFO
    ensure_dirs(dirs)
    row = write_scan(dirs.cache / SCAN_DB_NAME, r"C:\Users\alice\proj", [Spec("a")])
    c, scans = checks.check_scan_db("en", dirs)
    assert c.status is Status.OK and f"schema v{SCHEMA_VERSION}" in c.value and len(scans) == 1
    assert c.data["size_bytes"] > 0
    now = float(row.finished_at or 0)
    c = checks.check_scans("en", scans, now=now + 60)
    assert c.status is Status.OK and row.scan_uid[:6] in c.value
    assert c.data["roots"][0]["root"] == r"C:\Users\alice\proj"
    c = checks.check_scans("en", scans, now=now + 2 * 86_400)
    assert c.status is Status.INFO and "24 hours" in c.hint


def test_scan_db_version_mismatch() -> None:
    dirs = ensure_dirs(resolve_dirs())
    conn = sqlite3.connect(dirs.cache / SCAN_DB_NAME)
    conn.execute("PRAGMA user_version = 1")
    conn.execute("CREATE TABLE t (x)")
    conn.commit()
    conn.close()
    c, scans = checks.check_scan_db("en", dirs)
    assert c.status is Status.WARN and "version" in c.value and scans == []


def test_engine_check() -> None:
    c = checks.check_engine("ko")
    assert c.status is Status.INFO and c.value == "v0.1에서는 제공하지 않음"


# --- run_doctor -------------------------------------------------------------------------------


def test_run_doctor_all_sections() -> None:
    report = run_doctor(probes(), lang="en", env={**os.environ, "SystemDrive": "C:"})
    ids = [c.id for c in report.checks]
    assert ids[:6] == ["os", "python", "elevation", "long_paths", "vc_runtime", "cpu"]
    assert ids.count("recycle_volume") == 1 and "storage_sense" in ids
    assert {"sync_roots", "temp", "templates", "user_rules"} <= set(ids)
    assert ids[-5:] == ["data_dirs", "lock", "scan_db", "scans", "engine"]
    assert not report.failed and report.counts()["fail"] == 0
    doc = checks.doctor_json(report, lang="en")
    assert doc["exit_code"] == 0 and doc["checks"][0]["label"] == "OK"
    json.dumps(doc)


@pytest.mark.skipif(not WIN, reason="Windows paths")
def test_run_doctor_volumes_and_failures() -> None:
    dirs = ensure_dirs(resolve_dirs())
    write_scan(dirs.cache / SCAN_DB_NAME, r"D:\data", [Spec("a")])
    seen: list[str] = []

    def drive_type(root: str) -> DriveType:
        seen.append(root)
        return DriveType.FIXED

    vp = dataclasses.replace(
        volume_probe(nuke=True), drive_type=drive_type, volume_path_name=lambda p: p[:3]
    )
    env = {**os.environ, "SystemDrive": "C:"}  # keeps the test STADV_HOME
    report = run_doctor(probes(volume=vp), lang="en", env=env)
    vols = [c for c in report.checks if c.id == "recycle_volume"]
    assert [c.title for c in vols] == ["Recycle Bin C:\\", "Recycle Bin D:\\"]
    assert report.failed and doctor_json_exit(report) == 1
    seen.clear()
    report = run_doctor(probes(volume=vp), lang="en", volumes=["e:"], env=env)
    assert set(seen) == {"E:\\"}  # only the drive asked for
    with pytest.raises(ValueError, match="drive letter"):
        run_doctor(probes(), volumes=["nope"])


def doctor_json_exit(report: checks.DoctorReport) -> int:
    return int(checks.doctor_json(report, lang="en")["exit_code"])


def test_run_doctor_non_windows_and_guarded_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    report = run_doctor(probes(platform="linux"), lang="en", env=dict(os.environ))
    c = by_id(report)
    assert c["recycle_policy"].status is Status.INFO and "recycle_volume" not in c

    def broken() -> OsInfo:
        raise RuntimeError("probe exploded")

    report = run_doctor(probes(os_info=broken), lang="en")
    os_check = by_id(report)["os"]
    assert os_check.status is Status.WARN and "probe exploded" in os_check.value

    def bad_rules(_data: object) -> RuleSet:
        raise RuntimeError("catalog broken")

    monkeypatch.setattr(checks, "load_rules", bad_rules)
    report = run_doctor(probes(), lang="en")
    assert by_id(report)["templates"].status is Status.FAIL and report.failed
    assert "user_rules" not in by_id(report)


def test_run_doctor_refused_home() -> None:
    report = run_doctor(probes(), lang="en", env={"STADV_HOME": "relative\\path"})
    c = by_id(report)
    assert c["data_dirs"].status is Status.FAIL and c["lock"].status is Status.INFO
    assert c["scan_db"].status is Status.INFO and report.failed


def test_run_doctor_scan_db_check_crash(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(lang: str, dirs: object) -> tuple[checks.Check, list[Any]]:
        raise RuntimeError("db exploded")

    monkeypatch.setattr(checks, "check_scan_db", boom)
    c = by_id(run_doctor(probes(), lang="en"))["scan_db"]
    assert c.status is Status.WARN and "db exploded" in c.value


def test_default_probes_are_late_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    from storage_advisor.platform import win_env

    p = DoctorProbes()
    monkeypatch.setattr(win_env, "is_elevated", lambda: True)
    monkeypatch.setattr(win_env, "long_paths_enabled", lambda: False)
    monkeypatch.setattr(sysinfo, "vc_runtime_version", lambda: "v1")
    monkeypatch.setattr(recycle, "storage_sense", lambda: StorageSense(True, 3))
    monkeypatch.setattr(context, "sync_roots_provider", lambda: ["X"])
    assert p.elevated() is True and p.long_paths() is False and p.vc_runtime() == "v1"
    assert p.storage_sense().recycle_bin_days == 3 and p.sync_roots() == ["X"]
    assert p.user_env("TEMP") is not None and p.windows is (sys.platform == "win32")


# --- CLI --------------------------------------------------------------------------------------


@pytest.fixture
def fake_probes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor_cmd, "probes_factory", probes)


def test_cli_doctor_plain_and_json(fake_probes: None) -> None:
    result = runner.invoke(app, ["doctor", "--plain", "--lang", "en"])
    assert result.exit_code == 0, result.output
    for text in ("System", "Recycle Bin C:\\", "Rule templates", "Engine and models", "0 FAIL"):
        assert text in result.output
    assert "OK    Elevation (admin): not elevated" in result.output
    result = runner.invoke(app, ["doctor", "--json"])
    assert result.exit_code == 0, result.output
    doc = json.loads(result.output)
    assert doc["exit_code"] == 0 and any(c["id"] == "engine" for c in doc["checks"])
    result = runner.invoke(app, ["doctor", "--plain", "--lang", "ko"])
    assert result.exit_code == 0 and "시스템" in result.output and "휴지통" in result.output


def test_cli_doctor_fail_exit_code(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        doctor_cmd, "probes_factory", lambda: probes(volume=volume_probe(no_recycle=True))
    )
    result = runner.invoke(app, ["doctor", "--plain", "--lang", "en"])
    assert result.exit_code == 1 and "FAIL  Recycle Bin policies" in result.output


def test_cli_doctor_bad_volume(fake_probes: None) -> None:
    result = runner.invoke(app, ["doctor", "--volume", "C:\\Users"])
    assert result.exit_code == 2
