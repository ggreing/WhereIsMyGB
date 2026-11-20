r"""Smoke-test a built ``whereismygb`` (the frozen exe or an installed console script).

Usage::

    python packaging/smoke_exe.py dist/pyinstaller/whereismygb/whereismygb.exe --scan-root .

Runs only read-only commands, with ``WHEREISMYGB_HOME`` in a fresh temporary folder (so the real
data folder is never touched) and ``WHEREISMYGB_LANG=en``:

* ``--version`` must print ``whereismygb <version>``;
* ``--help`` must list the commands;
* ``doctor --volume C: --plain`` (Windows) must run (exit 0, or 1 when a check FAILs on
  this machine) and report the expected version;
* ``scan <scan-root> --plain --workers 2`` must complete (exit 0, or 4 when some folders
  could not be listed).

Never point ``--scan-root`` at a profile, a cloud sync folder or a network path.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMMANDS = ("scan", "report", "clean", "history", "doctor")


def source_version() -> str:
    about = (ROOT / "src" / "whereismygb" / "__about__.py").read_text(encoding="utf-8")
    match = re.search(r'^__version__ = "([^"]+)"$', about, re.MULTILINE)
    if match is None:
        raise SystemExit("cannot read __version__ from __about__.py")
    return match.group(1)


def run(exe: str, args: list[str], env: dict[str, str]) -> tuple[int, str]:
    proc = subprocess.run(  # noqa: S603 (fixed argument list, no shell)
        [exe, *args], env=env, capture_output=True, timeout=600, check=False
    )
    out = (proc.stdout + proc.stderr).decode("utf-8", "replace")
    print(f"$ whereismygb {' '.join(args)}  -> exit {proc.returncode}")
    for line in out.splitlines()[:40]:
        print(f"    {line}")
    return proc.returncode, out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("exe", help="path to whereismygb.exe (or the whereismygb console script)")
    parser.add_argument("--scan-root", type=Path, default=ROOT, help="small local folder")
    parser.add_argument("--version", default=None, help="expected version (default: source)")
    args = parser.parse_args(argv)
    version = args.version or source_version()
    exe = shutil.which(args.exe) or args.exe

    problems: list[str] = []
    home = tempfile.mkdtemp(prefix="whereismygb-smoke-")
    env = dict(os.environ, WHEREISMYGB_HOME=home, WHEREISMYGB_LANG="en", NO_COLOR="1")
    env.pop("WHEREISMYGB_TEST_RECYCLE", None)
    try:
        code, out = run(exe, ["--version"], env)
        if code != 0 or out.strip() != f"whereismygb {version}":
            problems.append(f"--version: exit {code}, output {out.strip()!r}")

        code, out = run(exe, ["--help"], env)
        missing = [c for c in COMMANDS if c not in out]
        if code != 0 or missing:
            problems.append(f"--help: exit {code}, missing commands {missing}")

        doctor = ["doctor", "--plain"]
        if sys.platform == "win32":
            doctor[1:1] = ["--volume", "C:"]
        code, out = run(exe, doctor, env)
        if code not in (0, 1) or f"whereismygb {version}" not in out:
            problems.append(f"doctor: exit {code}, version line missing or crash")

        scan_root = str(args.scan_root.resolve())
        code, out = run(exe, ["scan", scan_root, "--plain", "--workers", "2"], env)
        if code not in (0, 4) or "Traceback" in out:
            problems.append(f"scan: exit {code}")
    finally:
        shutil.rmtree(home, ignore_errors=True)

    for p in problems:
        print(f"FAIL: {p}", file=sys.stderr)
    if not problems:
        print(f"OK: smoke test passed for whereismygb {version}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
