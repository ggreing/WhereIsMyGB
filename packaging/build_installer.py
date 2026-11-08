r"""Build the Windows installer: GUI bundle -> checks -> smoke test -> Inno Setup (ADR-0010).

Usage (Windows, from the repository root)::

    py -3.13 -m uv sync --locked --group build --extra gui
    py -3.13 -m uv run --no-sync python packaging/build_installer.py [--iscc PATH]

Steps:

1. PyInstaller ``packaging/pyinstaller/storage-advisor.spec`` ->
   ``dist/pyinstaller/StorageAdvisor/`` (``StorageAdvisor.exe`` + ``stadv.exe``, onedir);
2. ``packaging/check_exe.py`` on that folder (manifests, version resources, windowed GUI
   exe with icon, no Qt in ``stadv.exe``, trimmed Qt as separate files, licence texts);
3. ``packaging/smoke_gui_exe.py`` (``StorageAdvisor.exe --smoke`` offscreen; nothing is
   scanned);
4. ``ISCC.exe /DAppVersion=<version> ... packaging/installer/storage-advisor.iss`` ->
   ``dist/StorageAdvisor-<version>-setup-x64.exe``;
5. prints the size of the onedir folder and of the setup, and the setup's SHA-256.

The installer is compiled, never run. ISCC is looked up in this order: ``--iscc``, the
``ISCC`` environment variable, ``build/tools/innosetup/ISCC.exe`` (a portable copy:
``innosetup-6.7.4.exe /PORTABLE=1 /CURRENTUSER /VERYSILENT /NOICONS /DIR=build\tools\innosetup``,
see docs/RELEASING.md), ``PATH``, and the default Inno Setup 6 folders. Without it the
script stops after step 3 with exit code 2 (``--no-installer`` makes that a success).

Release CI installs exactly :data:`INNO_SETUP_VERSION`, checking :data:`INNO_SETUP_SHA256`
(the digest GitHub shows for the release asset, equal to the ``file-hash`` of its
``.issig`` signature file) and the Authenticode signature (publisher "Pyrsys B.V.").
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "packaging" / "pyinstaller" / "storage-advisor.spec"
ISS = ROOT / "packaging" / "installer" / "storage-advisor.iss"
DIST = ROOT / "dist"
BUNDLE = DIST / "pyinstaller" / "StorageAdvisor"
WORK = ROOT / "build" / "pyinstaller-gui"

# The Inno Setup build that compiles release installers (pinned; see release.yml).
INNO_SETUP_VERSION = "6.7.4"
INNO_SETUP_URL = (
    "https://github.com/jrsoftware/issrc/releases/download/is-6_7_4/innosetup-6.7.4.exe"
)
INNO_SETUP_SHA256 = "a549929319f9120716677c685535ca4671e4b937b5fdc87e2585f32d8eb30e8c"
INNO_SETUP_PUBLISHER = "Pyrsys B.V."
# innoextract 1.9 (2020, the latest release) was tried to unpack ISCC without running the
# installer. It verified (GPG key ADE9653703D4ADE0E997758128555A66D7E1DEC9, SHA-256 below,
# equal to constexpr.org/innoextract/files/innoextract-1.9/SHA256SUMS) but cannot read
# Inno Setup 6.7.x installers ("Could not determine setup data version"; it supports up to
# 6.2.x). Local builds use Inno Setup's own portable mode instead (docs/RELEASING.md).
INNOEXTRACT_URL = (
    "https://github.com/dscharrer/innoextract/releases/download/1.9/innoextract-1.9-windows.zip"
)
INNOEXTRACT_SHA256 = "6989342c9b026a00a72a38f23b62a8e6a22cc5de69805cf47d68ac2fec993065"


def source_version() -> str:
    about = (ROOT / "src" / "storage_advisor" / "__about__.py").read_text(encoding="utf-8")
    match = re.search(r'^__version__ = "([^"]+)"$', about, re.MULTILINE)
    if match is None:
        raise SystemExit("cannot read __version__ from __about__.py")
    return match.group(1)


def numeric_version(version: str) -> str:
    """``X.Y.Z.0`` for the installer's version resource (``0.1.0rc1`` -> ``0.1.0.0``)."""
    match = re.match(r"^(\d+)\.(\d+)\.(\d+)", version)
    if match is None:
        raise ValueError(f"not a release version: {version!r}")
    return ".".join(match.groups()) + ".0"


def setup_name(version: str) -> str:
    return f"StorageAdvisor-{version}-setup-x64.exe"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def tree_size(folder: Path) -> tuple[int, int]:
    """``(bytes, files)`` under ``folder``."""
    files = [p for p in folder.rglob("*") if p.is_file()]
    return sum(p.stat().st_size for p in files), len(files)


def find_iscc(explicit: str | None, env: dict[str, str] | None = None) -> Path | None:
    env = dict(os.environ) if env is None else env
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    if env.get("ISCC"):
        candidates.append(Path(env["ISCC"]))
    candidates.append(ROOT / "build" / "tools" / "innosetup" / "ISCC.exe")
    on_path = shutil.which("ISCC", path=env.get("PATH"))
    if on_path:
        candidates.append(Path(on_path))
    for var, sub in (
        ("LOCALAPPDATA", "Programs"),
        ("ProgramFiles(x86)", ""),
        ("ProgramFiles", ""),
    ):
        base = env.get(var)
        if base:
            candidates.append(Path(base) / sub / "Inno Setup 6" / "ISCC.exe")
    for c in candidates:
        if c.is_file():
            return c
    return None


def run(args: list[str]) -> None:
    print(f"$ {' '.join(args)}", flush=True)
    subprocess.run(args, check=True, cwd=ROOT)  # noqa: S603 (fixed argument lists)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--iscc", default=None, help="path to ISCC.exe (Inno Setup 6)")
    parser.add_argument("--version", default=None, help="version (default: source)")
    parser.add_argument("--skip-build", action="store_true", help="reuse the built bundle")
    parser.add_argument(
        "--no-installer", action="store_true", help="succeed without ISCC (bundle only)"
    )
    args = parser.parse_args(argv)
    version = args.version or source_version()
    py = sys.executable

    if not args.skip_build:
        run(
            [
                py,
                "-m",
                "PyInstaller",
                str(SPEC),
                "--noconfirm",
                "--clean",
                "--distpath",
                str(DIST / "pyinstaller"),
                "--workpath",
                str(WORK),
            ]
        )
    run([py, str(ROOT / "packaging" / "check_exe.py"), str(BUNDLE), "--version", version])
    run(
        [
            py,
            str(ROOT / "packaging" / "smoke_gui_exe.py"),
            str(BUNDLE / "StorageAdvisor.exe"),
            "--version",
            version,
        ]
    )
    size, count = tree_size(BUNDLE)
    print(f"onedir: {BUNDLE} = {size:,} bytes ({size / 2**20:.1f} MiB) in {count} files")

    iscc = find_iscc(args.iscc)
    if iscc is None:
        print(
            "ISCC.exe (Inno Setup 6) not found: pass --iscc or set ISCC. "
            "The installer was not compiled.",
            file=sys.stderr,
        )
        return 0 if args.no_installer else 2
    run(
        [
            str(iscc),
            "/Qp",
            f"/DAppVersion={version}",
            f"/DAppVersionNumeric={numeric_version(version)}",
            f"/DBundleDir={BUNDLE}",
            f"/DOutputDir={DIST}",
            str(ISS),
        ]
    )
    setup = DIST / setup_name(version)
    if not setup.is_file():
        print(f"FAIL: {setup} was not created", file=sys.stderr)
        return 1
    print(
        f"setup: {setup} = {setup.stat().st_size:,} bytes ({setup.stat().st_size / 2**20:.1f} MiB)"
    )
    print(f"sha256: {sha256(setup)}  {setup.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
