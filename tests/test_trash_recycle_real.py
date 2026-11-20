r"""REAL Recycle Bin integration tests (DESIGN §7.1, §7.5). Skipped unless
``WHEREISMYGB_TEST_RECYCLE=1``.

Rules these tests follow:

* Only dummy files and folders created here, under pytest's ``tmp_path`` on C:, are ever
  handed to IFileOperation. Their names carry a fresh ``whereismygb-m3-dummy-<uuid>`` sentinel
  and the files hold that uuid.
* The registry is not read: ``platform.recycle.registry_reader`` is replaced (a large
  ``MaxCapacity``, no NukeOnDelete, no policies). Volume APIs, the elevation check and
  ``SHQueryRecycleBinW`` are the real, read-only ones.
* After a real recycle a test removes ITS OWN ``$R``/``$I`` pair permanently, and only
  when the ``$R`` path is the ``psiNewlyCreated`` path recorded for that very item in
  ``audit.jsonl``, it sits directly in ``C:\$Recycle.Bin\<own SID>\``, its ``$I`` names
  the dummy's original path, and its content is exactly the sentinel. If any check fails
  the item stays in the Recycle Bin (the test then fails and says so).

Run: ``WHEREISMYGB_TEST_RECYCLE=1 pytest -p no:cacheprovider tests/test_trash_recycle_real.py``.
"""

from __future__ import annotations

import json
import os
import shutil
import struct
import sys
import uuid
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from whereismygb.cli.app import app
from whereismygb.core import paths
from whereismygb.core.appdirs import HOME_ENV, resolve_dirs
from whereismygb.platform import recycle, win_env
from whereismygb.platform.recycle import BITBUCKET_KEY, HKCU
from whereismygb.trash import shellop
from whereismygb.trash.audit import read_records
from whereismygb.trash.shellop import E_ABORT, ShellRecycler

pytestmark = [
    pytest.mark.skipif(sys.platform != "win32", reason="Windows Recycle Bin"),
    pytest.mark.skipif(
        os.environ.get("WHEREISMYGB_TEST_RECYCLE") != "1", reason="set WHEREISMYGB_TEST_RECYCLE=1"
    ),
]

runner = CliRunner()
OLD = 1_600_000_000


# --- fixtures ----------------------------------------------------------------------------------


@pytest.fixture
def sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    if not str(tmp_path).upper().startswith("C:\\") or "onedrive" in str(tmp_path).casefold():
        pytest.skip("tmp_path must be on C: and outside OneDrive")
    if win_env.is_elevated():
        pytest.skip("clean refuses elevated tokens")
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv(HOME_ENV, str(home))

    def fake_registry(hive: str, sub: str, name: str) -> object | None:
        if hive == HKCU and sub.startswith(BITBUCKET_KEY + "\\"):
            return {"MaxCapacity": 50_000, "NukeOnDelete": 0}.get(name)
        return None

    monkeypatch.setattr(recycle, "registry_reader", fake_registry)
    root = Path(paths.canonical(tmp_path)) / "sandbox"
    root.mkdir()
    return root


def _old(*items: Path) -> None:
    for p in items:
        os.utime(paths.to_extended(str(p)), (OLD, OLD))


def _sentinel() -> tuple[str, bytes]:
    token = uuid.uuid4().hex
    return f"whereismygb-m3-dummy-{token}", token.encode()


def _scan(root: Path) -> dict[str, dict[str, Any]]:
    result = runner.invoke(app, ["scan", str(root), "--plain"])
    assert result.exit_code == 0, result.output
    report = runner.invoke(app, ["report", "--json", "--top", "1000"])
    data = json.loads(report.output)
    return {i["path"]: i for i in data["findings"]["items"]}


def _clean(handle: str) -> Any:
    return runner.invoke(app, ["clean", "--plain", "--select", handle, "--execute", "--yes"])


def _after_records() -> list[dict[str, Any]]:
    return [r for r in read_records(resolve_dirs().data) if r.get("event") == "after"]


# --- own $R/$I clean-up (see module docstring) -------------------------------------------------


def _parse_i(data: bytes) -> str:
    version = struct.unpack_from("<q", data, 0)[0]
    if version == 2:
        (nchars,) = struct.unpack_from("<i", data, 24)
        return data[28 : 28 + nchars * 2].decode("utf-16-le").rstrip("\x00")
    return data[24 : 24 + 520].decode("utf-16-le").split("\x00", 1)[0]


def _purge_own(original: Path, sentinel_name: str, sentinel: bytes) -> str:
    """Permanently remove the ``$R``/``$I`` pair of ``original`` if every check passes;
    return what was done (the caller asserts on it)."""
    recs = [r for r in _after_records() if r.get("path") == str(original)]
    if len(recs) != 1 or recs[0].get("outcome") != "recycled":
        return "no single recycled audit record: left in the Recycle Bin"
    r_path = recs[0].get("recycle_path")
    sid = recycle.current_user_sid()
    if not isinstance(r_path, str) or sid is None:
        return "no $R path or SID: left in the Recycle Bin"
    rp = Path(r_path)
    bin_dir = Path("C:\\$Recycle.Bin") / sid
    if str(rp.parent).casefold() != str(bin_dir).casefold() or not rp.name.startswith("$R"):
        return f"{rp} is not in {bin_dir}: left in the Recycle Bin"
    ip = rp.with_name("$I" + rp.name[2:])
    if not ip.is_file() or _parse_i(ip.read_bytes()).casefold() != str(original).casefold():
        return f"{ip} does not name {original}: left in the Recycle Bin"
    if rp.is_symlink() or not rp.exists():
        return f"{rp} missing or a link: left in the Recycle Bin"
    if rp.is_dir():
        entries = list(rp.rglob("*"))
        files = [e for e in entries if e.is_file() and not e.is_symlink()]
        dirs = [e for e in entries if e.is_dir()]
        if dirs or [f.name for f in files] != [sentinel_name] or files[0].read_bytes() != sentinel:
            return f"{rp} does not hold exactly the sentinel: left in the Recycle Bin"
        shutil.rmtree(rp)
    else:
        if original.name != sentinel_name or rp.read_bytes() != sentinel:
            return f"{rp} is not the sentinel file: left in the Recycle Bin"
        rp.unlink()
    ip.unlink()
    return "purged"


# --- tests -------------------------------------------------------------------------------------


def test_plain_file_goes_to_the_recycle_bin(sandbox: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    temp = Path(os.environ["USERPROFILE"], "AppData", "Local", "Temp")
    temp.mkdir(parents=True, exist_ok=True)
    name, token = _sentinel()
    f = Path(paths.canonical(temp)) / name
    f.write_bytes(token)
    _old(f)
    found = _scan(Path(paths.canonical(temp)))
    handle = found[str(f)]["handle"]
    result = _clean(handle)
    assert result.exit_code == 0, result.output
    assert "RECYCLED" in result.output and not f.exists()
    hist = runner.invoke(app, ["history", "--plain"])
    assert hist.exit_code == 0 and "RECYCLED" in hist.output and "yes" in hist.output
    entries = [r for r in _after_records() if r["path"] == str(f)]
    assert entries and Path(entries[0]["recycle_path"]).exists()
    assert _purge_own(f, name, token) == "purged"


def test_directory_goes_to_the_recycle_bin(sandbox: Path) -> None:
    name, token = _sentinel()
    pyc = sandbox / "proj" / "pkg" / "__pycache__"
    pyc.mkdir(parents=True)
    (pyc / name).write_bytes(token)
    _old(pyc / name, pyc)
    found = _scan(sandbox / "proj")
    result = _clean(found[str(pyc)]["handle"])
    assert result.exit_code == 0, result.output
    assert not pyc.exists() and (sandbox / "proj" / "pkg").exists()
    hist = runner.invoke(app, ["history", "--plain"])
    assert hist.exit_code == 0 and "RECYCLED" in hist.output
    assert _purge_own(pyc, name, token) == "purged"


def _long_tree(base: Path, name: str, token: bytes) -> Path:
    pyc = base / "__pycache__"
    deep = pyc
    while len(str(deep)) < 280:
        deep = deep / ("d" * 40)
    Path(paths.to_extended(str(deep))).mkdir(parents=True)
    leaf = Path(paths.to_extended(str(deep / name)))
    leaf.write_bytes(token)
    assert len(str(deep / name)) > 260
    return pyc


def _count_files(path: Path) -> int:
    return sum(len(files) for _r, _d, files in os.walk(paths.to_extended(str(path))))


def _remove_tree(path: Path) -> None:
    shutil.rmtree(paths.to_extended(str(path)), ignore_errors=True)


def test_long_descendant_is_refused_and_preserved(sandbox: Path) -> None:
    name, token = _sentinel()
    pyc = _long_tree(sandbox / "proj", name, token)
    try:
        found = _scan(sandbox / "proj")
        item = found.get(str(pyc))
        assert item is not None and item["selectable"], "expected a selectable __pycache__"
        result = _clean(item["handle"])
        assert result.exit_code == 4, result.output
        assert "REFUSED" in result.output and "path too long" in result.output
        assert pyc.exists() and _count_files(pyc) == 1
        assert _after_records() == []  # never handed to the shell
    finally:
        _remove_tree(pyc)


def test_sink_alone_preserves_a_long_descendant_tree(sandbox: Path) -> None:
    """Bypass every pre-flight check and give the E5 tree straight to IFileOperation: the
    sink must cancel (PreDeleteItem without 0x80 on a child) and the tree must survive."""
    name, token = _sentinel()
    pyc = _long_tree(sandbox / "e5", name, token)
    try:
        with ShellRecycler() as rec:
            res = rec.recycle(str(pyc))
        assert pyc.exists() and _count_files(pyc) == 1, res
        assert not res.performed and (res.sink_refused or res.alarm), res
    finally:
        _remove_tree(pyc)


def test_junction_inside_is_refused_and_preserved(sandbox: Path) -> None:
    import _winapi

    name, token = _sentinel()
    target = sandbox / "junction-target"
    target.mkdir()
    (target / name).write_bytes(token)
    pyc = sandbox / "proj" / "pkg" / "__pycache__"
    pyc.mkdir(parents=True)
    _winapi.CreateJunction(str(target), str(pyc / "j"))
    (pyc / "m.pyc").write_bytes(b"x")
    _old(pyc / "m.pyc", pyc)
    found = _scan(sandbox / "proj")
    item = found.get(str(pyc))
    if item is not None and item["selectable"]:
        result = _clean(item["handle"])
        assert result.exit_code == 4, result.output
        assert "REFUSED" in result.output
    assert (pyc / "m.pyc").exists() and (pyc / "j").exists()
    assert (target / name).read_bytes() == token
    assert _after_records() == []
    (pyc / "j").rmdir()  # removes the junction itself, never its target


def test_sink_raise_cancels_a_real_operation(
    sandbox: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sink unit check against real COM: with the recycle flag treated as missing, the
    raised E_ABORT must cancel the operation and leave the file in place (M0-S1 E6)."""
    name, token = _sentinel()
    f = sandbox / name
    f.write_bytes(token)
    monkeypatch.setattr(shellop, "TSF_DELETE_RECYCLE_IF_POSSIBLE", 0x40000000)
    with ShellRecycler() as rec:
        res = rec.recycle(str(f))
    assert f.read_bytes() == token
    assert res.sink_refused and not res.performed and res.hresult == E_ABORT
    assert res.pre_calls >= 1 and res.newly_created is None
