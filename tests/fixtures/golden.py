"""Golden fixture: a small but representative tree for end-to-end scan/report tests.

``build_golden(base)`` creates, below ``base`` (always a pytest ``tmp_path``):

- ``proj/node_modules``: a node_modules-like tree, ``NODE_PACKAGES`` packages, each
  ``pkgNN/{package.json, lib/index.js, lib/sub/deep/f0..f9.js}`` with small files;
- ``.venv`` with ``pyvenv.cfg`` and ``Lib/site-packages/mod/__init__.py``;
- Korean names: ``문서/보고서 최종본.txt`` and ``문서/사진/여름 휴가.jpg``;
- ``media/big.bin``: the largest file;
- ``links/loop``: a junction back to the golden root (Windows only; a loop if followed);
- a path longer than 260 characters ending in ``deep.txt`` (created through ``\\\\?\\``);
- ``attrs/hidden.txt`` (HIDDEN) and ``attrs/system.dat`` (SYSTEM) on Windows;
- ``hard/original.bin`` and its hard link ``hard/twin.bin``.

The builder records what it created so tests can assert exact totals. ``remove_golden``
deletes the tree (junction first, so its target is never touched). Nothing outside
``base`` is created, read or modified. At most a few hundred files are created.
"""

from __future__ import annotations

import os
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path

NODE_PACKAGES = 20
DEEP_FILES = 10
KOREAN_DIR = "문서"
KOREAN_FILE = "보고서 최종본.txt"
KOREAN_SUBDIR = "사진"
KOREAN_PHOTO = "여름 휴가.jpg"
BIG_SIZE = 300_000
PHOTO_SIZE = 70_000
HARDLINK_SIZE = 12_345
LONG_SEGMENT = "segment_" + "x" * 32  # 40 characters
LONG_DEPTH = 7

_FILE_ATTRIBUTE_HIDDEN = 0x2
_FILE_ATTRIBUTE_SYSTEM = 0x4


@dataclass
class GoldenTree:
    """What ``build_golden`` created."""

    root: Path
    dirs: int = 1
    """Folders including the root and the junction (scanned as a leaf folder)."""
    files: int = 0
    logical: int = 0
    """Sum of file sizes, the hard-link twin counted again (both rows store the size)."""
    junction: Path | None = None
    long_file: Path | None = None
    hidden_file: Path | None = None
    system_file: Path | None = None
    hardlinks: tuple[Path, Path] | None = None
    created: list[Path] = field(default_factory=list)

    def _mkdir(self, path: Path) -> Path:
        os.mkdir(_ext(path))  # noqa: PTH102 - extended-length form for long paths
        self.dirs += 1
        return path

    def _write(self, path: Path, size: int) -> Path:
        with open(_ext(path), "wb") as fh:  # noqa: PTH123 - extended-length form
            fh.write(b"g" * size)
        self.files += 1
        self.logical += size
        return path


def _ext(path: Path) -> str:
    """``\\\\?\\`` form on Windows so paths over MAX_PATH work without LongPathsEnabled."""
    s = os.path.abspath(path)  # noqa: PTH100
    if sys.platform == "win32" and not s.startswith("\\\\?\\"):
        return "\\\\?\\" + s
    return s


def _set_attrs(path: Path, attrs: int) -> bool:
    """``SetFileAttributesW`` with an explicit prototype; True on success."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    set_attrs = kernel32.SetFileAttributesW
    set_attrs.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
    set_attrs.restype = wintypes.BOOL
    return bool(set_attrs(_ext(path), attrs))


def _junction(link: Path, target: Path) -> bool:
    if sys.platform != "win32":
        return False
    try:
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    except (ImportError, AttributeError, OSError):
        return False
    return True


def build_golden(base: Path) -> GoldenTree:
    """Create the golden tree at ``base / "golden"`` and return what was created."""
    root = base / "golden"
    root.mkdir()
    g = GoldenTree(root=root)

    proj = g._mkdir(root / "proj")
    g._write(proj / "package.json", 120)
    nm = g._mkdir(proj / "node_modules")
    for i in range(NODE_PACKAGES):
        pkg = g._mkdir(nm / f"pkg{i:02d}")
        g._write(pkg / "package.json", 200 + i)
        lib = g._mkdir(pkg / "lib")
        g._write(lib / "index.js", 900 + i)
        deep = g._mkdir(g._mkdir(lib / "sub") / "deep")
        for j in range(DEEP_FILES):
            g._write(deep / f"f{j}.js", 100 + 30 * j)

    venv = g._mkdir(root / ".venv")
    g._write(venv / "pyvenv.cfg", 180)
    mod = g._mkdir(g._mkdir(g._mkdir(venv / "Lib") / "site-packages") / "mod")
    g._write(mod / "__init__.py", 64)

    docs = g._mkdir(root / KOREAN_DIR)
    g._write(docs / KOREAN_FILE, 2_000)
    g._write(g._mkdir(docs / KOREAN_SUBDIR) / KOREAN_PHOTO, PHOTO_SIZE)

    g._write(g._mkdir(root / "media") / "big.bin", BIG_SIZE)

    links = g._mkdir(root / "links")
    if _junction(links / "loop", root):
        g.junction = links / "loop"
        g.dirs += 1

    cur = g._mkdir(root / "long")
    for _ in range(LONG_DEPTH):
        cur = g._mkdir(cur / LONG_SEGMENT)
    g.long_file = g._write(cur / "deep.txt", 777)

    attrs = g._mkdir(root / "attrs")
    hidden = g._write(attrs / "hidden.txt", 1_000)
    system = g._write(attrs / "system.dat", 1_000)
    if _set_attrs(hidden, _FILE_ATTRIBUTE_HIDDEN):
        g.hidden_file = hidden
    if _set_attrs(system, _FILE_ATTRIBUTE_SYSTEM):
        g.system_file = system

    hard = g._mkdir(root / "hard")
    original = g._write(hard / "original.bin", HARDLINK_SIZE)
    twin = hard / "twin.bin"
    try:
        os.link(_ext(original), _ext(twin))
    except OSError:
        pass
    else:
        g.files += 1
        g.logical += HARDLINK_SIZE
        g.hardlinks = (original, twin)
    return g


def remove_golden(g: GoldenTree) -> None:
    """Delete the tree: the junction first (never its target), then everything else."""
    if g.junction is not None and os.path.lexists(g.junction):
        os.rmdir(g.junction)  # noqa: PTH106 - removes the junction itself only
    failed: list[str] = []
    for path in (g.hidden_file, g.system_file):
        if path is not None and path.exists() and not _set_attrs(path, 0x80):  # NORMAL
            failed.append(str(path))
    shutil.rmtree(_ext(g.root), ignore_errors=True)
    if failed or os.path.lexists(_ext(g.root)):
        raise RuntimeError(
            f"golden tree cleanup incomplete (attribute reset failed for {failed}); "
            f"remove {g.root} manually"
        )
