"""``whereismygb report`` (size view) on synthetic scan.db contents.

Everything stays in tmp_path.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from whereismygb.cli import report_cmd
from whereismygb.cli.app import app
from whereismygb.core import paths
from whereismygb.core.appdirs import HOME_ENV, resolve_dirs
from whereismygb.core.models import (
    DirFlags,
    DirRecord,
    DriveType,
    FileFlags,
    FileRecord,
    FsType,
    Media,
    Preflight,
    ScanPlan,
    ScanRow,
    ScanStats,
    ScanStrategy,
)
from whereismygb.store.schema import SCAN_DB_NAME
from whereismygb.store.writer import Writer

runner = CliRunner()


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "home"
    root.mkdir()
    monkeypatch.setenv(HOME_ENV, str(root))
    return root


@pytest.fixture
def scan_root(tmp_path: Path) -> str:
    root = tmp_path / "scanned"
    (root / "big").mkdir(parents=True)
    (root / "small").mkdir()
    return paths.canonical(root)


def _write_scan(root: str) -> ScanRow:
    pre = Preflight(
        root_input=root,
        root=root,
        root_key=paths.key_from_canonical(root),
        volume_root=None,
        volume_guid=None,
        fs_type=FsType.NTFS,
        fs_name="NTFS",
        drive_type=DriveType.FIXED,
        media=Media.SSD,
        cluster_size=4096,
        volume_serial=1,
        free_bytes=0,
        total_bytes=0,
        is_remote=False,
        is_subst=False,
        elevated=False,
    )
    plan = ScanPlan(strategy=ScanStrategy.SCANDIR_SEQUENTIAL, workers=1)
    with Writer(resolve_dirs().cache / SCAN_DB_NAME) as w:
        ctx = w.start(pre, plan)
        base = ctx.dir_id_base

        def d(did: int, parent: int | None, path: str, flags: int = 0) -> DirRecord:
            return DirRecord(
                did, ctx.scan_id, parent, path, paths.key_from_canonical(path), 16, 1, flags
            )

        big, small = paths.join(root, "big"), paths.join(root, "small")
        w.put_dirs(
            [
                d(base, None, root, int(DirFlags.SCAN_ROOT)),
                d(base + 1, base, big),
                d(base + 2, base, small, int(DirFlags.DENIED)),
            ]
        )
        w.put_files(
            [
                FileRecord(base + 1, "movie.mkv", "mkv", 10_000_000, 10_002_432, 5, 5, 32, 0),
                FileRecord(base + 1, "evil\x1b[31m.txt", "txt", 600, 4096, 6, 6, 32, 0),
                FileRecord(
                    base + 2, "remote.docx", "docx", 7_000, 0, 7, 7, 32, int(FileFlags.CLOUD)
                ),
                FileRecord(base, "top.bin", "bin", 2048, 4096, 8, 8, 32, 0),
            ]
        )
        stats = ScanStats(3, 4, 0, 0, 7000, 2, 1, 0, 0, 0.1)
        return w.finish_scan(stats)


def test_no_database_exits_1_with_hint(home: Path) -> None:
    result = runner.invoke(app, ["report"])
    assert result.exit_code == 1
    assert "whereismygb scan" in " ".join(result.output.split())  # Rich wraps long paths
    assert not (home / "whereismygb-data").exists()  # report never creates the owned dirs


def test_no_database_json(home: Path) -> None:
    result = runner.invoke(app, ["report", "--json"])
    assert result.exit_code == 1
    err = json.loads(result.output)["error"]
    assert err["code"] == "missing"


def test_report_latest_scan_text(home: Path, scan_root: str) -> None:
    row = _write_scan(scan_root)
    result = runner.invoke(app, ["report", "--plain"])
    assert result.exit_code == 0, result.output
    out = result.output
    assert row.scan_uid[:6] in out
    assert "movie.mkv" in out
    assert "9.5 MB" in out  # 10_002_432 bytes allocated
    assert "local 0" in out
    assert "denied" in out  # flag shown as a text label
    assert "\x1b" not in out  # control characters from names are neutralised
    assert "evil?[31m.txt" in out
    assert out.index("big") < out.index("small")  # larger folder first


def test_report_json(home: Path, scan_root: str) -> None:
    row = _write_scan(scan_root)
    result = runner.invoke(app, ["report", "--json", "--top", "1"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["scan"]["uid"] == row.scan_uid
    assert data["scan"]["status"] == "completed"
    assert data["totals"]["files"] == 4
    assert data["totals"]["cloud_only_bytes"] == 7000
    assert data["totals"]["denied_or_partial_dirs"] == 1
    assert data["base"]["flags"] == ["root", "has-cloud"]
    assert [c["path"] for c in data["children"]] == [paths.join(scan_root, "big")]
    assert len(data["files"]) == 1
    assert data["files"][0]["path"] == paths.join(paths.join(scan_root, "big"), "movie.mkv")


def test_report_by_scan_prefix(home: Path, scan_root: str) -> None:
    row = _write_scan(scan_root)
    ok = runner.invoke(app, ["report", "--json", "--scan", row.scan_uid[:8]])
    assert ok.exit_code == 0, ok.output
    assert json.loads(ok.output)["scan"]["uid"] == row.scan_uid
    other = "0" * 6 if not row.scan_uid.startswith("000000") else "f" * 6
    missing = runner.invoke(app, ["report", "--json", "--scan", other])
    assert missing.exit_code == 1
    assert json.loads(missing.output)["error"]["code"] == "scan_not_found"
    short = runner.invoke(app, ["report", "--scan", "abc"])
    assert short.exit_code == 1


def test_report_path_inside_scanned_root(home: Path, scan_root: str) -> None:
    _write_scan(scan_root)
    big = paths.join(scan_root, "big")
    result = runner.invoke(app, ["report", big, "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["base"]["path"] == big
    assert data["children"] == []
    assert {f["path"].rsplit("\\", 1)[-1].rsplit("/", 1)[-1] for f in data["files"]} == {
        "movie.mkv",
        "evil\x1b[31m.txt",
    }


def test_report_path_equal_to_root(home: Path, scan_root: str) -> None:
    _write_scan(scan_root)
    result = runner.invoke(app, ["report", scan_root, "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["base"]["path"] == scan_root


def test_report_path_not_covered(home: Path, scan_root: str, tmp_path: Path) -> None:
    _write_scan(scan_root)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    result = runner.invoke(app, ["report", str(elsewhere), "--json"])
    assert result.exit_code == 1
    assert json.loads(result.output)["error"]["code"] == "no_scan"


def test_flag_labels() -> None:
    assert report_cmd.dir_flag_labels(int(DirFlags.CLOUD | DirFlags.EXCLUDED)) == [
        "cloud",
        "excluded",
    ]
    assert report_cmd.file_flag_labels(int(FileFlags.HARDLINKED | FileFlags.REPARSE)) == [
        "link",
        "hardlinked",
    ]
    assert report_cmd.dir_flag_labels(0) == []


def test_report_json_view_sections(home: Path, scan_root: str) -> None:
    _write_scan(scan_root)
    result = runner.invoke(app, ["report", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert [d["path"] for d in data["largest_dirs"]] == [
        paths.join(scan_root, "big"),
        paths.join(scan_root, "small"),
    ]
    assert data["not_scanned"]["total"] == 1
    assert data["not_scanned"]["dirs"] == [
        {"path": paths.join(scan_root, "small"), "flags": ["has-cloud", "denied"]}
    ]
    assert data["footprint"]["scan_db_bytes"] > 0


def test_report_text_lists_not_scanned(home: Path, scan_root: str) -> None:
    _write_scan(scan_root)
    result = runner.invoke(app, ["report", "--plain"])
    assert result.exit_code == 0, result.output
    assert "Not scanned" in result.output
    assert "whereismygb data" in result.output
