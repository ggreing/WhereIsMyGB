"""Names that used to abort a whole scan in the writer (DESIGN §4.2, §4.3).

* Sibling folders whose keys collide would violate ``UNIQUE(scan_id, path_key)``.
* Names with lone UTF-16 surrogates (or POSIX ``surrogateescape`` bytes) cannot be bound by
  sqlite3 or printed as UTF-8.

Every scan runs through the real ``Writer`` (``run_scan``) into a scan.db under the
isolated ``WHEREISMYGB_HOME`` from ``conftest.py``; trees live under ``tmp_path``.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from whereismygb.cli.app import app
from whereismygb.core import paths
from whereismygb.core.appdirs import resolve_dirs
from whereismygb.core.models import DirFlags, FileFlags, ScanStatus
from whereismygb.scan.service import ScanOutcome, run_scan
from whereismygb.store.schema import SCAN_DB_NAME, open_scan_db

LONE = "\udc80"  # a lone low surrogate: invalid UTF-16 on NTFS, surrogateescape on POSIX


def _db() -> sqlite3.Connection:
    return open_scan_db(resolve_dirs().cache / SCAN_DB_NAME, readonly=True)


def _dirs(conn: sqlite3.Connection, scan_id: int) -> dict[str, tuple[int, str]]:
    rows = conn.execute("SELECT path, flags, path_key FROM dir WHERE scan_id = ?", (scan_id,))
    return {os.path.basename(r[0]): (int(r[1]), str(r[2])) for r in rows}  # noqa: PTH119


def _scan(root: Path) -> ScanOutcome:
    return run_scan(root, workers=1)


# --- key collisions -------------------------------------------------------------------------------


@pytest.mark.skipif(
    sys.platform != "win32", reason="Linux keys are case-sensitive; macOS APFS merges ß/ss"
)
def test_names_casefold_merges_are_distinct_keys(tmp_path: Path) -> None:
    """NTFS keeps ``ß``/``ss`` and ``ﬁ``/``fi`` apart; the keys must too (no abort)."""
    root = tmp_path / "fold"
    for name in ("Straße", "Strasse", "ﬁle", "file"):  # noqa: RUF001 - the point of the test
        (root / name).mkdir(parents=True)
        (root / name / "x.bin").write_bytes(b"x" * 10)
    outcome = _scan(root)
    assert outcome.scan.status is ScanStatus.COMPLETED
    assert outcome.stats.errors == 0
    conn = _db()
    try:
        dirs = _dirs(conn, outcome.scan.id)
    finally:
        conn.close()
    keys = {dirs[n][1] for n in ("Straße", "Strasse", "ﬁle", "file")}  # noqa: RUF001
    assert len(keys) == 4


@pytest.mark.skipif(sys.platform == "darwin", reason="APFS cannot hold both Straße and Strasse")
def test_colliding_sibling_keys_skip_the_second_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two on-disk names, one key (a per-directory case-sensitive folder, simulated by a
    key function that folds ``ß`` to ``ss``): the scan completes, the second folder and its
    subtree are skipped with an error, and the parent is PARTIAL."""
    root = tmp_path / "collide"
    for name in ("Straße", "Strasse"):
        (root / name / "deep").mkdir(parents=True)
        (root / name / "deep" / "x.bin").write_bytes(b"x" * 10)
    (root / "plain.txt").write_bytes(b"y")
    real = paths.key_from_canonical
    monkeypatch.setattr(paths, "key_from_canonical", lambda c: real(c).replace("ß", "ss"))

    outcome = _scan(root)

    assert outcome.scan.status is ScanStatus.COMPLETED
    assert outcome.stats.errors == 1
    assert outcome.stats.partial_dirs == 1
    conn = _db()
    try:
        dirs = _dirs(conn, outcome.scan.id)
        n_files = conn.execute(
            "SELECT COUNT(*) FROM file f JOIN dir d ON d.id = f.dir_id WHERE d.scan_id = ?",
            (outcome.scan.id,),
        ).fetchone()[0]
    finally:
        conn.close()
    root_flags = dirs["collide"][0]
    assert root_flags & DirFlags.SCAN_ROOT and root_flags & DirFlags.PARTIAL
    kept = [n for n in ("Straße", "Strasse") if n in dirs]
    assert len(kept) == 1, dirs
    assert n_files == 2  # plain.txt + the kept folder's x.bin


# --- unstorable names -----------------------------------------------------------------------------


class _Entry:
    """A DirEntry stand-in whose ``name`` differs from the real on-disk name."""

    def __init__(self, real: os.DirEntry[str], name: str) -> None:
        self._real = real
        self.name = name
        self.path = real.path

    def stat(self, *, follow_symlinks: bool = True) -> os.stat_result:
        return self._real.stat(follow_symlinks=follow_symlinks)


_REAL_SCANDIR = os.scandir


class _Listing:
    def __init__(self, path: str, renames: dict[str, str]) -> None:
        self._it = _REAL_SCANDIR(path)
        self._renames = renames

    def __enter__(self) -> _Listing:
        return self

    def __exit__(self, *exc: object) -> None:
        self._it.close()

    def __iter__(self) -> Iterator[Any]:
        for entry in self._it:
            new = self._renames.get(entry.name)
            yield entry if new is None else _Entry(entry, new)


def _check_lossy_scan(outcome: ScanOutcome, file_name: str, dir_name: str) -> None:
    assert outcome.scan.status is ScanStatus.COMPLETED
    shown_file = paths.display_name(file_name)
    shown_dir = paths.display_name(dir_name)
    assert paths.is_storable(shown_file) and shown_file != file_name
    conn = _db()
    try:
        dirs = _dirs(conn, outcome.scan.id)
        files = {
            str(r[0]): int(r[1])
            for r in conn.execute(
                "SELECT f.name, f.flags FROM file f JOIN dir d ON d.id = f.dir_id "
                "WHERE d.scan_id = ?",
                (outcome.scan.id,),
            )
        }
    finally:
        conn.close()
    assert files[shown_file] & FileFlags.NAME_LOSSY
    assert not files["ok.txt"] & FileFlags.NAME_LOSSY
    assert dirs[shown_dir][0] & DirFlags.NAME_LOSSY
    assert "inside.bin" not in files, "a folder with an unstorable name is never listed"
    assert outcome.stats.errors == 2
    assert outcome.stats.partial_dirs == 1

    result = CliRunner().invoke(app, ["report", "--json"])
    assert result.exit_code == 0, result.output
    doc = json.loads(result.output)
    shown = [f["path"] for f in doc["files"]]
    assert any(p.endswith(shown_file) for p in shown)
    gaps = {os.path.basename(d["path"]): d["flags"] for d in doc["not_scanned"]["dirs"]}  # noqa: PTH119
    assert "bad-name" in gaps[shown_dir]


def test_unstorable_names_from_the_listing_are_stored_lossy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "names"
    (root / "plaindir").mkdir(parents=True)
    (root / "plaindir" / "inside.bin").write_bytes(b"z" * 100)
    (root / "plain.txt").write_bytes(b"x" * 10)
    (root / "ok.txt").write_bytes(b"x" * 10)
    bad_file, bad_dir = f"a{LONE}b.txt", f"d{LONE}ir"
    renames = {"plain.txt": bad_file, "plaindir": bad_dir}

    def fake_scandir(path: str) -> Any:
        if os.path.basename(path.rstrip("\\/")) == "names":  # noqa: PTH119
            return _Listing(path, renames)
        return _REAL_SCANDIR(path)

    with monkeypatch.context() as m:
        m.setattr(os, "scandir", fake_scandir)
        outcome = _scan(root)
    _check_lossy_scan(outcome, bad_file, bad_dir)


@pytest.mark.skipif(sys.platform != "win32", reason="NTFS accepts unpaired UTF-16 names")
def test_real_ntfs_names_with_lone_surrogates(tmp_path: Path) -> None:
    root = tmp_path / "ntfs"
    root.mkdir()
    bad_file, bad_dir = f"weird{LONE}.txt", f"we{LONE}ird"
    try:
        (root / bad_file).write_bytes(b"x" * 10)
        (root / bad_dir).mkdir()
        (root / bad_dir / "inside.bin").write_bytes(b"z" * 100)
    except (OSError, UnicodeError) as exc:
        pytest.skip(f"cannot create a name with a lone surrogate here: {exc}")
    (root / "ok.txt").write_bytes(b"x" * 10)
    _check_lossy_scan(_scan(root), bad_file, bad_dir)
