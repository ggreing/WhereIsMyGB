"""Release tooling in ``packaging/`` (pure parts; the exe itself is checked in release.yml)."""

from __future__ import annotations

import hashlib
import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]

GOOD = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">
  <trustInfo xmlns="urn:schemas-microsoft-com:asm.v3">
    <security><requestedPrivileges>
      <requestedExecutionLevel level="{level}" uiAccess="{ui}"/>
    </requestedPrivileges></security>
  </trustInfo>
  <application xmlns="urn:schemas-microsoft-com:asm.v3">
    <windowsSettings>{settings}</windowsSettings>
  </application>
</assembly>
"""
LONG_PATH = (
    '<longPathAware xmlns="http://schemas.microsoft.com/SMI/2016/WindowsSettings">'
    "{value}</longPathAware>"
)


def load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"_pkg_{name}", ROOT / "packaging" / name)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def check_exe() -> ModuleType:
    return load("check_exe.py")


def manifest(level: str = "asInvoker", ui: str = "false", long_path: str | None = "true") -> str:
    settings = LONG_PATH.format(value=long_path) if long_path is not None else ""
    return GOOD.format(level=level, ui=ui, settings=settings)


def test_default_pyinstaller_manifest_passes(check_exe: ModuleType) -> None:
    assert check_exe.check_manifest(manifest()) == []


@pytest.mark.parametrize("value", [None, "false", ""])
def test_missing_or_false_long_path_aware_fails(check_exe: ModuleType, value: str | None) -> None:
    problems = check_exe.check_manifest(manifest(long_path=value))
    assert any("longPathAware" in p for p in problems)


@pytest.mark.parametrize("level", ["requireAdministrator", "highestAvailable"])
def test_elevation_request_fails(check_exe: ModuleType, level: str) -> None:
    problems = check_exe.check_manifest(manifest(level=level))
    assert any("asInvoker" in p for p in problems)


def test_ui_access_fails(check_exe: ModuleType) -> None:
    assert check_exe.check_manifest(manifest(ui="true")) == ["uiAccess must be false"]


def test_source_version_matches_package(check_exe: ModuleType) -> None:
    from storage_advisor import __version__

    assert check_exe.source_version() == __version__


def test_sha256sums_format(tmp_path: Path) -> None:
    sums = load("sha256sums.py")
    b = tmp_path / "b.whl"
    a = tmp_path / "a.tar.gz"
    b.write_bytes(b"wheel")
    a.write_bytes(b"sdist")
    out = tmp_path / "SHA256SUMS"
    assert sums.main([str(b), str(a), "--out", str(out)]) == 0
    expected = (
        f"{hashlib.sha256(b'sdist').hexdigest()}  a.tar.gz\n"
        f"{hashlib.sha256(b'wheel').hexdigest()}  b.whl\n"
    )
    assert out.read_bytes() == expected.encode("ascii")
