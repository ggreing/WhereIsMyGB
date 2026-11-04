"""CLI failure paths: Ctrl+C, partial scans, I/O errors, unresolvable paths, unsafe text.

Trees, scan.db and the data dirs live under ``tmp_path`` (``STADV_HOME`` from conftest).
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

import pytest
from rich.console import Console
from typer.testing import CliRunner

from storage_advisor.cli import scan_cmd
from storage_advisor.cli._text import clean
from storage_advisor.cli.app import app
from storage_advisor.core import paths
from storage_advisor.core.appdirs import resolve_dirs
from storage_advisor.core.errors import WriterError
from storage_advisor.core.models import ScanStatus
from storage_advisor.scan import scanner as scanner_mod
from storage_advisor.scan import service
from storage_advisor.scan.scanner import ScandirScanner
from storage_advisor.scan.service import run_scan
from storage_advisor.store import queries
from storage_advisor.store.schema import SCAN_DB_NAME, open_scan_db

runner = CliRunner()


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    root = tmp_path / "data"
    (root / "a" / "b").mkdir(parents=True)
    (root / "a" / "b" / "big.bin").write_bytes(b"x" * 20_000)
    (root / "locked").mkdir()
    (root / "locked" / "secret.txt").write_bytes(b"s" * 10)
    (root / "c.dat").write_bytes(b"x" * 5000)
    return root


def _db() -> sqlite3.Connection:
    return open_scan_db(resolve_dirs().cache / SCAN_DB_NAME, readonly=True)


def _statuses() -> list[str]:
    conn = _db()
    try:
        return [str(r[0]) for r in conn.execute("SELECT status FROM scan ORDER BY id")]
    finally:
        conn.close()


# --- Ctrl+C ---------------------------------------------------------------------------------------


def test_ctrl_c_keeps_the_previous_scan(tree: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    first = runner.invoke(app, ["scan", str(tree), "--json"])
    assert first.exit_code == 0, first.output
    first_uid = json.loads(first.output)["scan"]["uid"]

    def interrupted(self: ScandirScanner, *_a: Any, **_k: Any) -> Any:
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr(ScandirScanner, "scan", interrupted)
        result = runner.invoke(app, ["scan", str(tree), "--plain"])
    assert result.exit_code == 1
    assert "interrupted" in result.output
    assert _statuses() == [ScanStatus.COMPLETED.value, ScanStatus.ABORTED.value]
    conn = _db()
    try:
        latest = queries.latest_scan(conn)
    finally:
        conn.close()
    assert latest is not None and latest.scan_uid == first_uid

    # The next scan's startup cleanup removes the aborted row (retention the old scan).
    again = runner.invoke(app, ["scan", str(tree), "--json"])
    assert again.exit_code == 0, again.output
    assert _statuses() == [ScanStatus.COMPLETED.value]


# --- exit 4 ---------------------------------------------------------------------------------------


def test_denied_folder_exits_4_end_to_end(tree: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = os.scandir

    def deny_locked(path: str) -> Any:
        if os.path.basename(path.rstrip("\\/")) == "locked":  # noqa: PTH119
            raise PermissionError(13, "Access is denied", path)
        return real(path)

    monkeypatch.setattr(os, "scandir", deny_locked)
    as_json = runner.invoke(app, ["scan", str(tree), "--json"])
    assert as_json.exit_code == 4, as_json.output
    doc = json.loads(as_json.output)
    assert doc["exit_code"] == 4
    assert doc["stats"]["denied_dirs"] == 1

    plain = runner.invoke(app, ["scan", str(tree), "--plain"])
    assert plain.exit_code == 4
    assert "Some folders could not be listed" in plain.output


def test_entry_errors_alone_exit_0(tree: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real_scandir = os.scandir

    class _Entry:
        def __init__(self, e: os.DirEntry[str]) -> None:
            self._e, self.name, self.path = e, e.name, e.path

        def stat(self, *, follow_symlinks: bool = True) -> os.stat_result:
            if self.name == "c.dat":
                raise FileNotFoundError(2, "deleted mid-scan", self.path)
            return self._e.stat(follow_symlinks=follow_symlinks)

    class _It:
        def __init__(self, path: str) -> None:
            self._it = real_scandir(path)

        def __enter__(self) -> _It:
            return self

        def __exit__(self, *exc: object) -> None:
            self._it.close()

        def __iter__(self) -> Any:
            return (_Entry(e) for e in self._it)

    monkeypatch.setattr(os, "scandir", _It)
    result = runner.invoke(app, ["scan", str(tree), "--json"])
    assert result.exit_code == 0, result.output
    doc = json.loads(result.output)
    assert doc["stats"]["errors"] == 1
    assert doc["exit_code"] == 0


# --- unexpected errors ----------------------------------------------------------------------------


@pytest.mark.parametrize("exc", [OSError(5, "Access is denied"), sqlite3.DatabaseError("bad")])
def test_unexpected_scan_errors_are_reported_not_raised(
    tree: Path, monkeypatch: pytest.MonkeyPatch, exc: Exception
) -> None:
    def boom(*_a: Any, **_k: Any) -> Any:
        raise exc

    monkeypatch.setattr(scan_cmd, "run_scan", boom)
    result = runner.invoke(app, ["scan", str(tree), "--json"])
    assert result.exit_code == 1
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert json.loads(result.output)["error"]["code"] == "io_error"


def test_purge_database_error_becomes_writer_error(
    tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*_a: Any, **_k: Any) -> Any:
        err = sqlite3.OperationalError("database or disk is full")
        err.sqlite_errorcode = 13
        raise err

    monkeypatch.setattr(service, "purge_stale", full)
    with pytest.raises(WriterError) as info:
        run_scan(tree, workers=1)
    assert info.value.code == "disk_full"


def test_workers_above_the_ceiling_is_a_usage_error(tree: Path) -> None:
    result = runner.invoke(app, ["scan", str(tree), "--workers", "500"])
    assert result.exit_code == 2


# --- live progress ----------------------------------------------------------------------------


def test_live_progress_mode_runs(tree: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Console, "is_terminal", property(lambda _self: True))
    seen: list[object] = []
    real = scan_cmd._progress_text

    def spy(p: Any) -> Any:
        seen.append(p)
        return real(p)

    monkeypatch.setattr(scan_cmd, "_progress_text", spy)
    monkeypatch.setattr(scanner_mod, "PROGRESS_INTERVAL_S", 0.0)
    result = runner.invoke(app, ["scan", str(tree)])
    assert result.exit_code == 0, result.output
    assert seen, "the live callback was never driven"


# --- report ---------------------------------------------------------------------------------------


def test_report_unresolvable_path_is_a_clean_error(
    tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert runner.invoke(app, ["scan", str(tree), "--json"]).exit_code == 0

    def unresolvable(_p: object) -> str:
        raise OSError(3, "The system cannot find the path specified")

    monkeypatch.setattr(paths, "path_key", unresolvable)
    for args in (["report", "Q:\\nowhere", "--json"], ["report", "Q:\\nowhere"]):
        result = runner.invoke(app, args)
        assert result.exit_code == 1, result.output
        assert result.exception is None or isinstance(result.exception, SystemExit)
    doc = json.loads(runner.invoke(app, ["report", "Q:\\nowhere", "--json"]).output)
    assert doc["error"]["code"] == "bad_path"


def test_report_path_with_scan_prefix_starts_at_path(tree: Path) -> None:
    scan = json.loads(runner.invoke(app, ["scan", str(tree), "--json"]).output)
    uid = scan["scan"]["uid"][:8]
    sub = paths.join(paths.canonical(tree), "a")
    result = runner.invoke(app, ["report", sub, "--scan", uid, "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["base"]["path"] == sub
    missing = runner.invoke(app, ["report", str(tree / "nope"), "--scan", uid, "--json"])
    assert missing.exit_code == 1
    assert json.loads(missing.output)["error"]["code"] == "dir_not_found"


# --- terminal-safe text -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("a\x1b[31mb", "a?[31mb"),
        ("a\u009b31mb", "a?31mb"),  # C1 single-character CSI
        ("invoice\u202efdp.exe", "invoice?fdp.exe"),  # RIGHT-TO-LEFT OVERRIDE
        ("x\u2066y\u2069", "x?y?"),
        ("tab\there", "tab?here"),
        ("[bold]x[/bold]", "[bold]x[/bold]"),  # markup stays literal (rendered via Text)
        ("한글 ok", "한글 ok"),
    ],
)
def test_clean_replaces_unsafe_characters(raw: str, expected: str) -> None:
    assert clean(raw) == expected


def test_report_renders_hostile_names_literally(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "hostile"
    root.mkdir()
    names = ["[red]alert[on blue].bin", "inv\u202eexe.pdf", "csi\u009b31m.txt"]
    for i, name in enumerate(names):
        try:
            (root / name).write_bytes(b"h" * (1000 * (i + 1)))
        except OSError as exc:
            pytest.skip(f"cannot create {name!r} here: {exc}")
    assert runner.invoke(app, ["scan", str(root), "--json"]).exit_code == 0
    result = runner.invoke(app, ["report", "--plain"])
    assert result.exit_code == 0, result.output
    out = result.output
    assert "[red]alert[on blue].bin" in out
    assert "inv?exe.pdf" in out and "\u202e" not in out
    assert "csi?31m.txt" in out and "\u009b" not in out
    assert "\x1b" not in out


@pytest.mark.skipif(sys.platform != "win32", reason="UNC paths are a Windows notion")
def test_unc_arguments_are_refused_without_touching_them(
    tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert runner.invoke(app, ["scan", str(tree), "--json"]).exit_code == 0
    unc = r"\\server.invalid\share\x"
    touched: list[str] = []
    real_stat = os.stat

    def guard(p: Any, *a: Any, **kw: Any) -> os.stat_result:
        if "server.invalid" in str(p):
            touched.append(str(p))
            raise AssertionError(f"stat on a network path: {p}")
        return real_stat(p, *a, **kw)

    monkeypatch.setattr(os, "stat", guard)
    scan = runner.invoke(app, ["scan", unc, "--json"])
    assert scan.exit_code == 3, scan.output
    assert json.loads(scan.output)["error"]["code"] == "remote"
    report = runner.invoke(app, ["report", unc, "--json"])
    assert report.exit_code == 1, report.output
    assert json.loads(report.output)["error"]["code"] == "remote"
    assert touched == []
