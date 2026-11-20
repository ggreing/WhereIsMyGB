r"""Smoke-test a built ``WhereIsMyGB-App.exe`` headless (ADR-0010, DESIGN §12).

Usage::

    python packaging/smoke_gui_exe.py dist/pyinstaller/WhereIsMyGB/WhereIsMyGB-App.exe

Runs ``WhereIsMyGB-App.exe --smoke --smoke-out <tmp>/smoke.json`` with
``QT_QPA_PLATFORM=offscreen``, ``WHEREISMYGB_HOME`` in a fresh temporary folder and
``WHEREISMYGB_LANG=en``. In smoke mode the window is built over a backend that offers no folder
suggestions and opens no scan database, so nothing on disk is listed, scanned or written.
The JSON line must say:

* ``smoke: ok``, the expected version, ``frozen: true``, platform ``offscreen``;
* the Qt and PySide6 versions pinned in ``pyproject.toml`` (extra ``gui``);
* the window icon was loaded from the bundled ``.ico`` with the 16-256 px frames;
* all three documents of the About page (notices, LGPL-3.0, licence) are bundled files;
* the Claude SDK pinned in ``pyproject.toml`` (extra ``cloud``) imports and builds a
  client offline, and the local AI engine is found next to the exe (``engine\``).

When ``whereismygb.exe`` sits next to it (the installer bundle), ``whereismygb.exe --version`` must
print the same version.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
ICON_SIZES = (16, 24, 32, 48, 256)
DOCUMENTS = ("lgpl", "license", "notices")


def source_version() -> str:
    about = (ROOT / "src" / "whereismygb" / "__about__.py").read_text(encoding="utf-8")
    match = re.search(r'^__version__ = "([^"]+)"$', about, re.MULTILINE)
    if match is None:
        raise SystemExit("cannot read __version__ from __about__.py")
    return match.group(1)


def pinned_qt_version() -> str:
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r'"PySide6-Essentials==([^"]+)"', text)
    if match is None:
        raise SystemExit("cannot find the PySide6-Essentials pin in pyproject.toml")
    return match.group(1)


def pinned_cloud_version() -> str:
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r'"anthropic==([^"]+)"', text)
    if match is None:
        raise SystemExit("cannot find the anthropic pin in pyproject.toml")
    return match.group(1)


def check_info(
    info: dict[str, Any],
    version: str,
    qt: str,
    *,
    cloud: str | None = None,
    engine: bool = False,
) -> list[str]:
    """Problems in the ``--smoke`` JSON of a frozen build (pure; unit-tested). ``cloud``:
    the Claude SDK version required; ``engine``: the local AI engine must be found."""
    problems: list[str] = []
    expect = {
        "smoke": "ok",
        "version": version,
        "frozen": True,
        "platform": "offscreen",
        "pyside": qt,
        "window_title": "WhereIsMyGB",
        "icon_file": True,
    }
    for key, want in expect.items():
        if info.get(key) != want:
            problems.append(f"{key}={info.get(key)!r}, expected {want!r}")
    if not str(info.get("qt", "")).startswith(qt.rsplit(".", 1)[0]):
        problems.append(f"qt={info.get('qt')!r}, expected {qt}")
    sizes = set(info.get("icon_sizes") or [])
    if not set(ICON_SIZES) <= sizes:
        problems.append(f"icon sizes {sorted(sizes)} lack {sorted(set(ICON_SIZES) - sizes)}")
    found = sorted(info.get("documents_found") or [])
    if found != sorted(DOCUMENTS):
        problems.append(f"bundled documents found {found}, expected {sorted(DOCUMENTS)}")
    if cloud is not None and info.get("cloud_sdk") != cloud:
        problems.append(f"cloud_sdk={info.get('cloud_sdk')!r}, expected {cloud!r}")
    if engine and info.get("engine") is not True:
        problems.append("the local AI engine (engine\\llama-server.exe) was not found")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("exe", type=Path, help="path to WhereIsMyGB-App.exe")
    parser.add_argument("--version", default=None, help="expected version (default: source)")
    parser.add_argument("--timeout", type=int, default=120)
    args = parser.parse_args(argv)
    version = args.version or source_version()
    exe: Path = args.exe.resolve()
    if not exe.is_file():
        print(f"FAIL: {exe} not found", file=sys.stderr)
        return 1

    problems: list[str] = []
    home = tempfile.mkdtemp(prefix="whereismygb-gui-smoke-")
    out = Path(home) / "smoke.json"
    env = dict(
        os.environ, WHEREISMYGB_HOME=home, WHEREISMYGB_LANG="en", QT_QPA_PLATFORM="offscreen"
    )
    env.pop("WHEREISMYGB_TEST_RECYCLE", None)
    try:
        proc = subprocess.run(  # noqa: S603 (fixed argument list, no shell)
            [str(exe), "--smoke", "--smoke-out", str(out)],
            env=env,
            capture_output=True,
            timeout=args.timeout,
            check=False,
        )
        print(f"$ {exe.name} --smoke  -> exit {proc.returncode}")
        if proc.returncode != 0:
            problems.append(f"--smoke exited {proc.returncode}")
        if not out.is_file():
            problems.append("--smoke wrote no JSON")
        else:
            line = out.read_text(encoding="utf-8").strip()
            print(f"    {line}")
            problems += check_info(
                json.loads(line),
                version,
                pinned_qt_version(),
                cloud=pinned_cloud_version(),
                engine=(exe.parent / "engine" / "llama-server.exe").is_file(),
            )

        cli = exe.with_name("whereismygb.exe")
        if cli.is_file():
            res = subprocess.run(  # noqa: S603
                [str(cli), "--version"], env=env, capture_output=True, timeout=60, check=False
            )
            text = res.stdout.decode("utf-8", "replace").strip()
            print(f"$ whereismygb.exe --version  -> exit {res.returncode}: {text}")
            if res.returncode != 0 or text != f"whereismygb {version}":
                problems.append(f"whereismygb.exe --version: exit {res.returncode}, {text!r}")
    finally:
        shutil.rmtree(home, ignore_errors=True)

    for p in problems:
        print(f"FAIL: {p}", file=sys.stderr)
    if not problems:
        print(f"OK: GUI smoke test passed for WhereIsMyGB {version}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
