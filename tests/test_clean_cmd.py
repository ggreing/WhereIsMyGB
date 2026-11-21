r"""``whereismygb clean`` and ``whereismygb history`` through CliRunner (DESIGN §7.3).

Each test scans a small tree under ``tmp_path`` for real, then runs ``clean`` with a fake
runtime: the volume/registry probes, process list and elevation are fakes, and the
"recycler" renames the target into a folder under ``tmp_path`` while reporting a
``$R`` path. Nothing reaches the real Recycle Bin.
"""

from __future__ import annotations

import dataclasses
import json
import os
import sys
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from fixtures.trash import volume_probe
from whereismygb.cli import clean_cmd, history_cmd
from whereismygb.cli.app import app
from whereismygb.core.appdirs import HOME_ENV, resolve_dirs
from whereismygb.core.lock import DataDirLock
from whereismygb.platform.recycle import StorageSense
from whereismygb.trash.audit import read_records
from whereismygb.trash.guard import FsProbe, path_lexists
from whereismygb.trash.service import CleanRuntime
from whereismygb.trash.shellop import ShellResult

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="clean is Windows-only")

runner = CliRunner()
FAKE_BIN = "C:\\$Recycle.Bin\\S-1-5-21-0-0-0-1000"
OLD = 1_600_000_000


class MovingRecycler:
    """Renames the target into ``bin_dir`` and reports a fake ``$R`` path for it."""

    def __init__(self, bin_dir: Path) -> None:
        self.bin_dir = bin_dir
        self.calls: list[str] = []
        self.moved: dict[str, Path] = {}

    def recycle(self, path: str) -> ShellResult:
        self.calls.append(path)
        n = len(self.calls)
        dest = self.bin_dir / f"$R{n:06d}"
        Path(path).rename(dest)
        r_path = f"{FAKE_BIN}\\$R{n:06d}"
        self.moved[r_path.casefold()] = dest
        return ShellResult(True, pre_calls=1, newly_created=r_path)

    @contextmanager
    def context(self) -> Iterator[MovingRecycler]:
        yield self

    def lexists(self, path: str) -> bool:
        return path.casefold() in self.moved or path_lexists(path)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    if not str(tmp_path).upper().startswith("C:"):
        pytest.skip("tmp_path is not on the C: volume")
    root = tmp_path / "home"
    root.mkdir()
    monkeypatch.setenv(HOME_ENV, str(root))
    return root


@pytest.fixture
def rec(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home: Path) -> MovingRecycler:
    bin_dir = tmp_path / "fake-bin"
    bin_dir.mkdir()
    recycler = MovingRecycler(bin_dir)
    monkeypatch.setattr(clean_cmd, "runtime_factory", lambda: make_runtime(recycler))
    monkeypatch.setattr(history_cmd, "storage_sense_provider", lambda: StorageSense(True, 30))
    monkeypatch.setattr(clean_cmd, "storage_sense_provider", lambda: StorageSense(None, None))
    return recycler


def make_runtime(recycler: MovingRecycler, **kw: Any) -> CleanRuntime:
    rt = CleanRuntime(
        fs=FsProbe(lexists=recycler.lexists),
        volume=volume_probe(),
        recycler=recycler.context,
        processes=Counter,
        elevated=lambda: False,
        platform="win32",
    )
    return dataclasses.replace(rt, **kw)


def _old(*paths: Path) -> None:
    for p in paths:
        os.utime(p, (OLD, OLD))


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    for name in ("a", "b"):
        pyc = root / name / "__pycache__"
        pyc.mkdir(parents=True)
        (pyc / f"whereismygb-m3-{name}.pyc").write_bytes(b"x" * 100)
        (root / name / "m.py").write_text("x = 1\n")
        _old(pyc / f"whereismygb-m3-{name}.pyc", pyc)
    return root


def scan(tree: Path) -> dict[str, str]:
    """Scan ``tree`` and return ``{parent folder name: handle}`` of the pycache findings."""
    result = runner.invoke(app, ["scan", str(tree), "--plain"])
    assert result.exit_code == 0, result.output
    report = runner.invoke(app, ["report", "--json", "--top", "1000"])
    data = json.loads(report.output)
    return {
        Path(i["path"]).parent.name: i["handle"]
        for i in data["findings"]["items"]
        if i["rule_ids"] == ["dev.pycache"]
    }


def clean(*args: str, input: str | None = None) -> Any:
    return runner.invoke(app, ["clean", "--plain", *args], input=input)


# --- preview -----------------------------------------------------------------------------------


def test_preview_moves_nothing(tree: Path, rec: MovingRecycler) -> None:
    handles = scan(tree)
    result = clean()
    assert result.exit_code == 0, result.output
    out = result.output
    assert "SAFE  g1" in out and "[dev.pycache]" in out
    assert handles["a"] in out and handles["b"] in out and "[x]" in out
    assert "Recycle Bin C:\\: limit 1.0 GB" in out
    assert "Selected: 2 items" in out and "--execute" in out
    assert rec.calls == [] and (tree / "a" / "__pycache__").exists()


def test_preview_korean_and_filters(tree: Path, rec: MovingRecycler) -> None:
    scan(tree)
    result = clean("--lang", "ko", "--risk", "review")
    assert result.exit_code == 0, result.output
    assert "이동할 수 있는" in result.output or "선택: 0" in result.output


def test_tier2_and_elevation(
    tree: Path, rec: MovingRecycler, monkeypatch: pytest.MonkeyPatch
) -> None:
    scan(tree)
    monkeypatch.setattr(clean_cmd, "runtime_factory", lambda: make_runtime(rec, platform="darwin"))
    result = clean()
    assert result.exit_code == 3 and "Windows only" in result.output
    monkeypatch.setattr(
        clean_cmd, "runtime_factory", lambda: make_runtime(rec, elevated=lambda: True)
    )
    handles = scan(tree)
    result = clean("--select", handles["a"], "--execute", "--yes")
    assert result.exit_code == 3 and "elevated" in result.output
    assert rec.calls == []


# --- non-interactive ---------------------------------------------------------------------------


def test_yes_needs_select(tree: Path, rec: MovingRecycler) -> None:
    scan(tree)
    result = clean("--execute", "--yes")
    assert result.exit_code == 2 and "--select" in result.output


def test_execute_yes_then_history(tree: Path, rec: MovingRecycler) -> None:
    handles = scan(tree)
    result = clean("--select", handles["a"], "--execute", "--yes")
    assert result.exit_code == 0, result.output
    assert "RECYCLED" in result.output and "Recycled 1 of 1" in result.output
    assert not (tree / "a" / "__pycache__").exists() and (tree / "b" / "__pycache__").exists()
    assert len(rec.calls) == 1
    recs = list(read_records(resolve_dirs().data))
    assert [r["event"] for r in recs] == ["before", "after"]
    assert recs[1]["outcome"] == "recycled" and recs[1]["recycle_name"] == "$R000001"
    hist = runner.invoke(app, ["history", "--plain"])
    assert hist.exit_code == 0, hist.output
    assert "RECYCLED" in hist.output and "$R000001" in hist.output
    assert "after 30 day(s)" in hist.output


def test_handle_from_an_old_scan_moves_nothing(tree: Path, rec: MovingRecycler) -> None:
    """report -> rescan -> old handle -> clean --yes: the old scan is gone, nothing moves."""
    old = scan(tree)
    new = scan(tree)
    assert old["a"] != new["a"]
    result = clean("--select", old["a"], "--execute", "--yes")
    assert result.exit_code == 4, result.output
    assert "scan not found" in result.output
    assert rec.calls == [] and (tree / "a" / "__pycache__").exists()


def test_limits(tree: Path, rec: MovingRecycler) -> None:
    handles = scan(tree)
    both = f"{handles['a']},{handles['b']}"
    result = clean("--select", both, "--execute", "--yes", "--max-items", "1")
    assert result.exit_code == 3 and "--max-items" in result.output
    result = clean("--select", both, "--execute", "--yes", "--max-bytes", "10")
    assert result.exit_code == 3
    result = clean("--max-bytes", "lots")
    assert result.exit_code == 2
    assert rec.calls == []


def test_changed_items_are_skipped_under_yes(tree: Path, rec: MovingRecycler) -> None:
    handles = scan(tree)
    (tree / "a" / "__pycache__" / "new.pyc").write_bytes(b"y")
    result = clean("--select", handles["a"], "--execute", "--yes")
    assert result.exit_code == 4, result.output
    assert "SKIPPED" in result.output and "changed since the scan" in result.output
    assert rec.calls == []


def test_refused_items_report_partial(tree: Path, rec: MovingRecycler) -> None:
    handles = scan(tree)
    real = tree / "a" / "__pycache__"
    real.rename(tree / "a" / "moved")
    real.mkdir()  # same path, new file ID
    _old(real)
    result = clean("--select", handles["a"], "--execute", "--yes")
    assert result.exit_code == 4, result.output
    out = " ".join(result.output.split())  # Rich wraps long temp paths at the console width
    assert "REFUSED" in out and "file ID differs" in out
    assert rec.calls == []


# --- interactive -------------------------------------------------------------------------------


def test_interactive_selection_and_confirm(tree: Path, rec: MovingRecycler) -> None:
    scan(tree)
    result = clean("--execute", input="?\nbogus\nnone\ng1.1\n\ny\n")
    assert result.exit_code == 0, result.output
    out = " ".join(result.output.split())
    assert "REVIEW items: --select <handle>" in out  # help
    assert "error: cannot read 'bogus'" in out
    assert "dev.pycache" in out and "Move 1 item" in out
    assert len(rec.calls) == 1


def test_interactive_cancel_and_eof(tree: Path, rec: MovingRecycler) -> None:
    scan(tree)
    result = clean("--execute", input="\nn\n")
    assert result.exit_code == 0 and "nothing was moved" in result.output
    result = clean("--execute", input="none\n\n")
    assert result.exit_code == 0 and "nothing was moved" in result.output
    result = clean("--execute", input="")
    assert result.exit_code == 0 and "nothing was moved" in result.output
    assert rec.calls == []


def test_interactive_large_batch_needs_yes(
    tree: Path, rec: MovingRecycler, monkeypatch: pytest.MonkeyPatch
) -> None:
    scan(tree)
    monkeypatch.setattr(clean_cmd, "BIG_BATCH_ITEMS", 1)
    result = clean("--execute", input="\ny\n")
    assert result.exit_code == 0 and "Type yes" in result.output and rec.calls == []
    result = clean("--execute", input="\nyes\n")
    assert result.exit_code == 0, result.output
    assert len(rec.calls) == 2


def test_interactive_reconfirms_changed_items(tree: Path, rec: MovingRecycler) -> None:
    scan(tree)
    (tree / "a" / "__pycache__" / "new.pyc").write_bytes(b"y")
    result = clean("--execute", input="none\ng1.1\n\ny\ny\n")
    assert result.exit_code == 0, result.output
    assert "changed since the scan" in result.output and len(rec.calls) == 1


# --- failures ----------------------------------------------------------------------------------


def test_no_scan_and_lock(tree: Path, rec: MovingRecycler) -> None:
    result = clean()
    assert result.exit_code == 1 and "whereismygb scan" in result.output
    scan(tree)
    with DataDirLock(resolve_dirs().data):
        result = clean()
    assert result.exit_code == 1 and "another whereismygb process" in result.output


def test_history_empty_and_storage_sense_text(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(history_cmd, "storage_sense_provider", lambda: StorageSense(None, None))
    result = runner.invoke(app, ["history", "--plain", "--lang", "ko"])
    assert result.exit_code == 0 and "기록된 정리 작업이 없습니다" in result.output
    assert "알 수 없음" in result.output
    text = history_cmd.storage_sense_text
    assert "off" in text(StorageSense(False, 14), "en")
    assert "never" in text(StorageSense(True, 0), "en")
    assert "unknown" in text(StorageSense(True, None), "en")
    assert runner.invoke(app, ["history", "--lang", "xx"]).exit_code == 2


def test_parse_size() -> None:
    p = clean_cmd.parse_size
    assert p("500") == 500 and p("2K") == 2048 and p("1.5GB") == int(1.5 * 1024**3)
    assert p("300MiB") == 300 * 1024**2 and p(" 1t ") == 1024**4
    with pytest.raises(ValueError, match="not a size"):
        p("ten")


def test_temp_file_target(home: Path, rec: MovingRecycler) -> None:
    """A ``target: contents`` rule (``windows.user_temp``) yields single-file items: the
    file is lock-probed and re-checked for its age before it moves."""
    temp = Path(os.environ["USERPROFILE"], "AppData", "Local", "Temp")
    temp.mkdir(parents=True, exist_ok=True)
    f = temp / "whereismygb-m3-old.tmp"
    f.write_bytes(b"old")
    _old(f)
    young = temp / "whereismygb-m3-young.tmp"
    young.write_bytes(b"new")
    result = runner.invoke(app, ["scan", str(temp), "--plain"])
    assert result.exit_code == 0, result.output
    report = json.loads(runner.invoke(app, ["report", "--json", "--top", "1000"]).output)
    items = {Path(i["path"]).name: i for i in report["findings"]["items"]}
    assert "whereismygb-m3-young.tmp" not in items  # younger than 48 h: no finding at all
    handle = items["whereismygb-m3-old.tmp"]["handle"]
    assert items["whereismygb-m3-old.tmp"]["target_kind"] == "file"
    result = clean("--select", handle, "--execute", "--yes")
    assert result.exit_code == 0, result.output
    assert rec.calls == [str(f)] and not f.exists() and young.exists()


# --- M3 review --------------------------------------------------------------------------------


def test_storage_sense_warning_everywhere(
    tree: Path, rec: MovingRecycler, monkeypatch: pytest.MonkeyPatch
) -> None:
    handles = scan(tree)
    monkeypatch.setattr(clean_cmd, "storage_sense_provider", lambda: StorageSense(True, 1))
    note = "items stay recoverable for about 1 day(s)"
    preview = " ".join(clean().output.split())
    assert f"can move now; {note}" in preview
    interactive = " ".join(clean("--execute", input="\nn\n").output.split())
    assert interactive.count(note) >= 2  # capacity line and confirmation
    yes = " ".join(clean("--select", handles["a"], "--execute", "--yes").output.split())
    assert yes.count(note) >= 2
    monkeypatch.setattr(clean_cmd, "storage_sense_provider", lambda: StorageSense(True, 0))
    assert "recoverable" not in clean().output

    def unreadable() -> StorageSense:
        raise OSError("registry")

    monkeypatch.setattr(clean_cmd, "storage_sense_provider", unreadable)
    assert clean().exit_code == 0


def test_bad_exclude_is_a_usage_error(tree: Path, rec: MovingRecycler) -> None:
    scan(tree)
    result = clean("--exclude", "nonsense,ffffff:1")
    assert result.exit_code == 2 and "nonsense" in result.output and "ffffff:1" in result.output


def test_ctrl_c_during_the_shell_call(tree: Path, rec: MovingRecycler) -> None:
    handles = scan(tree)

    def interrupted(path: str) -> ShellResult:
        MovingRecycler.recycle(rec, path)
        raise KeyboardInterrupt

    rec.recycle = interrupted  # type: ignore[method-assign]
    result = clean("--select", handles["a"], "--execute", "--yes")
    out = " ".join(result.output.split())
    assert result.exit_code == 1 and "INTERRUPTED" in out and "check the Recycle Bin" in out
    assert "whereismygb history" in out
    recs = list(read_records(resolve_dirs().data))
    assert [r["event"] for r in recs] == ["before", "after"] and recs[1]["outcome"] == "interrupted"
    with DataDirLock(resolve_dirs().data):  # the lock was released
        pass
    hist = runner.invoke(app, ["history", "--plain"])
    assert "INTERRUPTED" in hist.output


def test_timeout_exit_code(tree: Path, rec: MovingRecycler) -> None:
    from whereismygb.trash.shellop import RecycleTimeoutError

    handles = scan(tree)

    def hang(path: str) -> ShellResult:
        raise RecycleTimeoutError("no result after 600 s")

    rec.recycle = hang  # type: ignore[method-assign]
    result = clean("--select", f"{handles['a']},{handles['b']}", "--execute", "--yes")
    out = " ".join(result.output.split())
    assert result.exit_code == 1 and "TIMEOUT" in out and "batch stopped" in out


def test_history_shows_orphans_and_skipped_lines(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(history_cmd, "storage_sense_provider", lambda: StorageSense(None, None))
    data = resolve_dirs().data
    data.mkdir(parents=True)
    before = {"event": "before", "batch": "b", "seq": 1, "time": 100, "size": 5, "path": r"C:\x"}
    (data / "audit.jsonl").write_text(json.dumps(before) + "\nnot json\n", encoding="utf-8")
    result = runner.invoke(app, ["history", "--plain"])
    out = " ".join(result.output.split())
    assert result.exit_code == 0 and "INTERRUPTED" in out and "check the Recycle Bin" in out
    assert "1 malformed audit lines skipped" in out
