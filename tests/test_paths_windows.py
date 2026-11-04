r"""``core.paths`` against real entries under pytest's ``tmp_path`` (Windows only).

Every entry these tests create lives under ``tmp_path`` on the C: volume (%TEMP%); the
module skips itself if %TEMP% is anywhere else. The SUBST test maps a free drive letter to
a ``tmp_path`` folder and always removes the mapping again.
"""

from __future__ import annotations

import os
import string
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from storage_advisor.core import paths

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows file system")


@pytest.fixture
def base(tmp_path: Path) -> Path:
    """``tmp_path`` in canonical form, guaranteed to be on the C: volume."""
    if not str(tmp_path).upper().startswith("C:\\"):
        pytest.skip("tmp_path is not on the C: volume")
    return Path(paths.canonical(tmp_path))


def test_canonical_restores_on_disk_casing(base: Path) -> None:
    real = base / "MixedCase" / "SubDir"
    real.mkdir(parents=True)
    query = str(real).swapcase()
    query = query[0].upper() + query[1:]  # keep the drive letter stable
    assert paths.canonical(query) == str(real)
    assert paths.path_key(query) == str(real).casefold()


def test_canonical_accepts_forward_slashes_and_pathlike(base: Path) -> None:
    real = base / "fwd"
    real.mkdir()
    assert paths.canonical(str(real).replace("\\", "/")) == str(real)
    assert paths.canonical(real) == str(real)
    assert paths.canonical(str(real) + "\\") == str(real)


def test_canonical_korean_names(base: Path) -> None:
    real = base / "한글 폴더" / "사진"
    real.mkdir(parents=True)
    (real / "파일.txt").write_bytes(b"x")
    assert paths.canonical(real / "파일.txt") == str(real / "파일.txt")
    assert paths.path_key(real) == str(real).casefold()


def test_canonical_keeps_missing_tail(base: Path) -> None:
    (base / "Exists").mkdir()
    query = str(base / "EXISTS" / "Missing" / "Deeper")
    assert paths.canonical(query) == str(base / "Exists" / "Missing" / "Deeper")


def test_canonical_relative_path(base: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (base / "Rel").mkdir()
    monkeypatch.chdir(base)
    assert paths.canonical("rel") == str(base / "Rel")


def test_canonical_drive_root_keeps_separator() -> None:
    assert paths.canonical("C:\\") == "C:\\"
    assert paths.canonical("c:/") == "C:\\"
    assert paths.path_key("C:\\") == "c:\\"


def test_canonical_strips_extended_prefix(base: Path) -> None:
    real = base / "ext"
    real.mkdir()
    assert paths.canonical(paths.to_extended(str(real))) == str(real)


def test_canonical_rejects_device_paths() -> None:
    with pytest.raises(OSError):
        paths.canonical("\\\\.\\C:")


def test_junction_is_not_followed(base: Path) -> None:
    import _winapi

    target = base / "Target"
    (target / "Child").mkdir(parents=True)
    junction = base / "Junction"
    _winapi.CreateJunction(str(target), str(junction))
    try:
        # The junction itself canonicalizes to its own path, never to the target...
        assert paths.canonical(junction) == str(junction)
        assert paths.canonical(str(junction).lower()) == str(junction)
        # ...while a junction in an intermediate component is traversed by the open.
        assert paths.canonical(junction / "child") == str(target / "Child")
        key_j = paths.path_key(junction)
        key_t = paths.path_key(target)
        assert key_j != key_t
        assert not paths.is_same_or_ancestor(key_j, key_t)
    finally:
        os.rmdir(junction)  # removes the junction only, never the target  # noqa: PTH106
    assert (target / "Child").is_dir()


def test_long_path_over_max_path(base: Path) -> None:
    segment = "LongSegment_0123456789_abcdefghij"
    deep = str(base)
    while len(deep) <= 300:
        deep = paths.join(deep, segment)
    os.makedirs(paths.to_extended(deep))  # noqa: PTH103
    leaf = paths.join(deep, "Leaf.TXT")
    with open(paths.to_extended(leaf), "wb") as fh:  # noqa: PTH123
        fh.write(b"x")
    assert len(leaf) > 260
    assert paths.canonical(leaf.lower()[:3] + leaf[3:].swapcase()) == leaf
    assert paths.canonical(leaf.replace("Leaf.TXT", "leaf.txt")) == leaf
    assert paths.expand_long_name(leaf) == leaf
    assert paths.is_same_or_ancestor(paths.path_key(base), paths.path_key(leaf))


def _short_name(p: str) -> str:
    from storage_advisor.platform import _win32 as w

    return w.short_path_name(p)


def test_short_name_expansion(base: Path) -> None:
    real = base / "A Very Long Directory Name" / "Another Long Child Name"
    real.mkdir(parents=True)
    short = _short_name(str(real))
    if short.casefold() == str(real).casefold():
        pytest.skip("8.3 short names are disabled on this volume")
    assert paths.expand_long_name(short) == str(real)
    assert paths.canonical(short) == str(real)
    missing_tail = paths.join(short, "NotThere")
    assert paths.expand_long_name(missing_tail) == paths.join(str(real), "NotThere")
    assert paths.expand_long_name(paths.to_extended(short)) == paths.to_extended(str(real))


def _free_drive_letter() -> str | None:
    """A letter absent from ``GetLogicalDrives`` (no I/O on any existing drive)."""
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetLogicalDrives.argtypes = []
    kernel32.GetLogicalDrives.restype = ctypes.c_uint32
    mask = int(kernel32.GetLogicalDrives())
    for letter in reversed(string.ascii_uppercase[7:]):  # Z..H; skip A-G entirely
        if not mask & (1 << (ord(letter) - ord("A"))):
            return letter
    return None


def _drive_mounted(letter: str) -> bool:
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetLogicalDrives.argtypes = []
    kernel32.GetLogicalDrives.restype = ctypes.c_uint32
    return bool(int(kernel32.GetLogicalDrives()) & (1 << (ord(letter) - ord("A"))))


@pytest.fixture
def subst_drive(base: Path) -> Iterator[tuple[str, Path]]:
    # SUBST maps a drive letter for the whole logon session (Explorer and file system
    # filters see a new drive arrive), so it only runs when explicitly requested.
    if not os.environ.get("STADV_TEST_SUBST"):
        pytest.skip("set STADV_TEST_SUBST=1 to run the SUBST test (maps a drive letter)")
    letter = _free_drive_letter()
    if letter is None:
        pytest.skip("no free drive letter for SUBST")
    target = base / "Subst Target"
    (target / "Inner").mkdir(parents=True)
    drive = f"{letter}:"
    exe = str(Path(os.environ.get("SYSTEMROOT", "C:\\Windows")) / "System32" / "subst.exe")
    # Arguments are a fixed executable, a free drive letter and a tmp_path folder.
    made = subprocess.run(  # noqa: S603
        [exe, drive, str(target)], capture_output=True, check=False, timeout=30
    )
    if made.returncode != 0:
        pytest.skip(f"subst failed: {made.stdout!r} {made.stderr!r}")
    try:
        yield drive, target
    finally:
        removed = subprocess.run(  # noqa: S603
            [exe, drive, "/D"], capture_output=True, check=False, timeout=30
        )
        if removed.returncode != 0 or _drive_mounted(letter):
            pytest.fail(
                f"could not remove SUBST drive {drive} (rc={removed.returncode}, "
                f"{removed.stderr!r}); remove it manually with: subst {drive} /D"
            )


def test_subst_drive_resolves_to_real_path(subst_drive: tuple[str, Path]) -> None:
    from storage_advisor.platform import volume

    drive, target = subst_drive
    assert volume.is_subst_drive(drive)
    assert volume.is_subst_drive(drive + "\\")
    dos = volume.query_dos_device(drive)
    assert dos is not None
    assert dos.startswith("\\??\\")
    assert paths.canonical(drive + "\\inner") == str(target / "Inner")
    assert paths.canonical(drive + "\\") == str(target)
    assert paths.canonical(drive + "\\inner\\missing") == str(target / "Inner" / "missing")
