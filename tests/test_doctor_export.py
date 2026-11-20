r"""``whereismygb doctor --export``: masking (no raw user name, profile path, SID or computer name
in the bundle), the scan summary without item names, destination checks and the CLI."""

from __future__ import annotations

import json
import os
import sys
import zipfile
from pathlib import Path

import pytest
from typer.testing import CliRunner

from fixtures.scandb import Spec, write_scan
from fixtures.trash import volume_probe
from whereismygb.cli import doctor_cmd
from whereismygb.cli.app import app
from whereismygb.core.appdirs import ensure_dirs, resolve_dirs
from whereismygb.core.errors import ExitCode, UnsafeLocationError
from whereismygb.doctor import export
from whereismygb.doctor.checks import DoctorProbes
from whereismygb.doctor.export import ExportUsageError, build_masker
from whereismygb.platform.recycle import StorageSense
from whereismygb.platform.sysinfo import OsInfo
from whereismygb.rules import context
from whereismygb.store.schema import SCAN_DB_NAME

runner = CliRunner()
WIN = sys.platform == "win32"
SID = "S-1-5-21-3441234567-1234567890-987654321-1001"


def test_masker_paths_words_sids() -> None:
    m = build_masker(profiles=[r"C:\Users\Kim"], users=["Kim"], hosts=["DESKTOP-ABC1"])
    assert (
        m.text(r"C:\Users\Kim\AppData\Local\WhereIsMyGB")
        == r"<USERPROFILE>\AppData\Local\WhereIsMyGB"
    )
    assert m.text("c:/users/kim/Downloads") == "<USERPROFILE>/Downloads"
    assert m.text(r"C:\Users\Kim") == "<USERPROFILE>"
    assert m.text(r"C:\Users\Kimberly\x") == r"C:\Users\Kimberly\x"  # another user
    assert m.text(r"C:\Users\KIM~1\x") == r"C:\Users\<USER>~1\x"
    assert m.text(f"C:\\$Recycle.Bin\\{SID}\\$R1") == "C:\\$Recycle.Bin\\<SID>\\$R1"
    assert m.text("kim@example.com on DESKTOP-ABC1") == "<USER>@example.com on <HOST>"
    assert m.text("kimchi, Kim's") == "kimchi, <USER>'s"
    assert m.text("<USER> <USERPROFILE> <SID>") == "<USER> <USERPROFILE> <SID>"
    data = m.data(
        {"C:\\Users\\Kim": ["kim", 1, None, ("Kim",)], "title": "Kim"}, frozenset({"title"})
    )
    assert data == {"<USERPROFILE>": ["<USER>", 1, None, ["<USER>"]], "title": "Kim"}


def test_masker_ignores_tiny_values() -> None:
    m = build_masker(profiles=["C:", ""], users=["a", ""], hosts=[""])
    assert m.text("a C: b") == "a C: b"


def test_masker_for_system(monkeypatch: pytest.MonkeyPatch) -> None:
    env = {"USERPROFILE": r"C:\Users\user", "USERNAME": "user", "COMPUTERNAME": "PC-01"}
    monkeypatch.setattr(context, "known_folders_provider", lambda: {"Profile": r"C:\Users\user"})
    monkeypatch.setattr(context, "canonical_provider", lambda p: r"D:\Profiles\user")
    m = export.masker_for_system(env)
    assert m.text(r"D:\Profiles\user\x") == r"<USERPROFILE>\x"
    assert m.text("user rules on PC-01") == "<USER> rules on <HOST>"
    assert m.text("user_rules UserSyncRoots C:\\Users\\Public") == (
        "user_rules UserSyncRoots C:\\Users\\Public"
    )

    def broken() -> dict[str, str]:
        raise OSError("shell")

    monkeypatch.setattr(context, "known_folders_provider", broken)
    assert export.masker_for_system(env).text(r"C:\Users\user") == "<USERPROFILE>"


def fake_probes() -> DoctorProbes:
    return DoctorProbes(
        platform="win32",
        os_info=lambda: OsInfo("Windows", "11", "10.0.26200", 26200, "AMD64"),
        frozen=lambda: False,
        elevated=lambda: False,
        long_paths=lambda: True,
        vc_runtime=lambda: None,
        cpu=lambda: None,
        volume=volume_probe(),
        storage_sense=lambda: StorageSense(True, 30),
        sync_roots=lambda: [f"C:\\Users\\{os.environ['USERNAME_FAKE']}\\OneDrive - Contoso"],
        user_env=lambda n: None,
    )


@pytest.mark.skipif(not WIN, reason="Windows paths")
def test_bundle_has_no_raw_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    profile = os.environ["USERPROFILE"]
    user = Path(profile).name
    monkeypatch.setenv("USERNAME", user)
    monkeypatch.setenv("USERNAME_FAKE", user)
    monkeypatch.setenv("COMPUTERNAME", "WORKSTATION-77")
    dirs = ensure_dirs(resolve_dirs())
    write_scan(
        dirs.cache / SCAN_DB_NAME,
        str(Path(profile, "proj")),
        [Spec(r"secret-project\__pycache__"), Spec(f"bin-{SID}")],
    )
    from whereismygb.doctor.checks import doctor_json, run_doctor

    doc = doctor_json(run_doctor(fake_probes(), lang="en"), lang="en")
    bundle = export.build_bundle(doc, dirs, export.masker_for_system())
    text = json.dumps(bundle, ensure_ascii=False)
    for raw in (profile, profile.replace("\\", "\\\\"), SID, "WORKSTATION-77"):
        assert raw.casefold() not in text.casefold()
    import re

    assert not re.search(rf"(?<![A-Za-z0-9<]){re.escape(user)}(?![A-Za-z0-9>])", text, re.I)
    assert "<USERPROFILE>" in text and "<USER>" in text
    assert "secret-project" not in text and "__pycache__" not in text  # no item names
    [summary] = bundle["scan_summary"]
    assert summary["root"] == "<USERPROFILE>\\proj"
    assert summary["findings"]["total"] == 2 and summary["totals"]["dirs"] >= 1
    titles = {c["title"] for c in bundle["doctor"]["checks"]}
    assert "User rules (rules.d)" in titles  # own text is not garbled


def test_scan_summary_without_database(tmp_path: Path) -> None:
    assert export.scan_summary(tmp_path / "scan.db") == []
    (tmp_path / "scan.db").write_bytes(b"not a database")
    assert export.scan_summary(tmp_path / "scan.db") == []
    m = build_masker()
    assert export.build_bundle({"x": 1}, None, m)["scan_summary"] == []


def test_write_bundle_json_and_zip(tmp_path: Path) -> None:
    bundle = {
        "format": "whereismygb-diagnostics",
        "doctor": {"checks": []},
        "scan_summary": [{"a": 1}],
    }
    export.write_bundle(tmp_path / "d.json", bundle)
    assert json.loads((tmp_path / "d.json").read_text(encoding="utf-8")) == bundle
    export.write_bundle(tmp_path / "d.zip", bundle)
    with zipfile.ZipFile(tmp_path / "d.zip") as zf:
        assert sorted(zf.namelist()) == ["doctor.json", "scan_summary.json"]
        doc = json.loads(zf.read("doctor.json"))
        assert doc == {"format": "whereismygb-diagnostics", "doctor": {"checks": []}}
        assert json.loads(zf.read("scan_summary.json")) == [{"a": 1}]


# --- destination ------------------------------------------------------------------------------


def test_export_target_ok_and_usage_errors(tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    assert export.check_export_target(str(out / "diag.json")) == out / "diag.json"
    assert export.check_export_target(str(out / "diag.ZIP")).name == "diag.ZIP"
    (out / "diag.json").write_text("{}")
    assert export.check_export_target(str(out / "diag.json")) == out / "diag.json"
    with pytest.raises(ExportUsageError) as info:
        export.check_export_target(str(out / "diag.txt"))
    assert info.value.exit_code is ExitCode.USAGE
    with pytest.raises(ExportUsageError, match="does not exist"):
        export.check_export_target(str(tmp_path / "missing" / "d.json"))
    (out / "folder.json").mkdir()
    with pytest.raises(UnsafeLocationError, match="not a regular file"):
        export.check_export_target(str(out / "folder.json"))


def test_export_target_refuses_protected_and_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile = Path(os.environ["USERPROFILE"])
    with pytest.raises(UnsafeLocationError) as info:
        export.check_export_target(str(profile / "d.json"))
    assert info.value.code == "protected_folder" and "--export folder" in info.value.message
    synced = tmp_path / "Sync"
    (synced / "inner").mkdir(parents=True)
    monkeypatch.setenv("OneDrive", str(synced))
    with pytest.raises(UnsafeLocationError) as info:
        export.check_export_target(str(synced / "inner" / "d.json"))
    assert info.value.code == "sync_root"
    monkeypatch.setenv("OneDrive", str(tmp_path / "elsewhere"))
    registered = tmp_path / "Box"
    (registered / "sub").mkdir(parents=True)
    monkeypatch.setattr(context, "sync_roots_provider", lambda: [str(registered)])
    with pytest.raises(UnsafeLocationError, match="sync folder"):
        export.check_export_target(str(registered / "sub" / "d.json"))

    def broken() -> list[str]:
        raise OSError("registry")

    monkeypatch.setattr(context, "sync_roots_provider", broken)
    marked = tmp_path / "Syncthing" / "deep"
    marked.mkdir(parents=True)
    monkeypatch.setattr(
        context, "entry_exists_provider", lambda p: p.endswith(".stfolder") and "Syncthing" in p
    )
    with pytest.raises(UnsafeLocationError, match="sync folder"):
        export.check_export_target(str(marked / "d.json"))
    with pytest.raises(UnsafeLocationError, match="sync folder"):
        export.check_export_target(str(tmp_path / "Syncthing" / "d.json"))


@pytest.mark.skipif(not WIN, reason="UNC and links are Windows paths here")
def test_export_target_refuses_unc_and_links(tmp_path: Path) -> None:
    with pytest.raises(UnsafeLocationError) as info:
        export.check_export_target(r"\\server\share\d.json")
    assert info.value.code == "unc"
    target = tmp_path / "real.json"
    target.write_text("{}")
    link = tmp_path / "link.json"
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("symlinks need developer mode")
    with pytest.raises(UnsafeLocationError, match="is a link"):
        export.check_export_target(str(link))


# --- CLI --------------------------------------------------------------------------------------


@pytest.fixture
def cli_probes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("USERNAME_FAKE", "someone")
    monkeypatch.setattr(doctor_cmd, "probes_factory", fake_probes)


def test_cli_export_json_and_zip(tmp_path: Path, cli_probes: None) -> None:
    target = tmp_path / "diag.json"
    result = runner.invoke(app, ["doctor", "--plain", "--lang", "en", "--export", str(target)])
    assert result.exit_code == 0, result.output
    assert "Diagnostics written to" in result.output
    bundle = json.loads(target.read_text(encoding="utf-8"))
    assert bundle["format"] == "whereismygb-diagnostics" and bundle["doctor"]["checks"]
    assert os.environ["USERPROFILE"].casefold() not in target.read_text("utf-8").casefold()
    zipped = tmp_path / "diag.zip"
    result = runner.invoke(app, ["doctor", "--json", "--export", str(zipped)])
    assert result.exit_code == 0, result.output
    json.loads(result.output)  # stdout stays pure JSON
    assert zipfile.is_zipfile(zipped)


def test_cli_export_refusals(tmp_path: Path, cli_probes: None) -> None:
    result = runner.invoke(app, ["doctor", "--export", str(tmp_path / "diag.txt")])
    assert result.exit_code == 2 and ".json or .zip" in result.output
    profile = os.environ["USERPROFILE"]
    result = runner.invoke(app, ["doctor", "--export", str(Path(profile, "d.json"))])
    assert result.exit_code == 3 and "--export folder" in result.output
    assert not Path(profile, "d.json").exists()


def test_cli_export_write_error(
    tmp_path: Path, cli_probes: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(target: Path, bundle: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(export, "write_bundle", fail)
    monkeypatch.setenv("WHEREISMYGB_HOME", "relative")  # resolve_dirs fails: bundle without scans
    result = runner.invoke(app, ["doctor", "--plain", "--export", str(tmp_path / "d.json")])
    assert result.exit_code == 1 and "disk full" in result.output
