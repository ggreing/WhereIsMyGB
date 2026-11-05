r"""Check a built PyInstaller onedir bundle before it is zipped (DESIGN §12, ADR-0008).

Usage::

    uv run --group build python packaging/check_exe.py dist/pyinstaller/stadv

Checks (any failure exits 1):

* ``stadv.exe`` embeds an application manifest (RT_MANIFEST) that declares
  ``longPathAware`` = ``true`` and ``requestedExecutionLevel`` = ``asInvoker`` without
  ``uiAccess`` (stadv never asks for elevation, ADR-0007);
* the version resource matches ``src/storage_advisor/__about__.py`` (or ``--version``);
* no PE file in the bundle is UPX-packed (no ``UPX*`` sections);
* the rule catalog (every ``rules/catalog/*.yaml`` of the source tree), the pywin32
  pieces the recycle executor needs (``pythoncom3*.dll``, ``pywintypes3*.dll``,
  ``win32com/shell/shell.pyd``) and the licence texts (CPython's ``LICENSE.txt``, the
  ``.dist-info`` of every bundled distribution, Typer's vendored Click licence) are in
  the bundle.

Needs ``pefile`` (installed with PyInstaller, i.e. the ``build`` dependency group) for the
bundle checks; :func:`check_manifest` is pure and covered by ``tests/test_packaging.py``.
"""

from __future__ import annotations

import argparse
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import pefile

ROOT = Path(__file__).resolve().parents[1]
RT_MANIFEST = 24
NS_WINDOWS_SETTINGS_2016 = "http://schemas.microsoft.com/SMI/2016/WindowsSettings"
NS_ASM_V3 = "urn:schemas-microsoft-com:asm.v3"
# Runtime distributions whose .dist-info (licence files) the spec copies.
LICENSED_DISTS = (
    "typer",
    "rich",
    "platformdirs",
    "pyyaml",
    "pywin32",
    "markdown_it_py",
    "mdurl",
    "pygments",
    "annotated_doc",
    "colorama",
    "shellingham",
)


def source_version() -> str:
    about = (ROOT / "src" / "storage_advisor" / "__about__.py").read_text(encoding="utf-8")
    match = re.search(r'^__version__ = "([^"]+)"$', about, re.MULTILINE)
    if match is None:
        raise SystemExit("cannot read __version__ from __about__.py")
    return match.group(1)


def read_manifest(pe: pefile.PE) -> str | None:
    resources = getattr(pe, "DIRECTORY_ENTRY_RESOURCE", None)
    if resources is None:
        return None
    for rtype in resources.entries:
        if rtype.id != RT_MANIFEST:
            continue
        for name in rtype.directory.entries:
            for lang in name.directory.entries:
                data = lang.data.struct
                raw: bytes = pe.get_data(data.OffsetToData, data.Size)
                return raw.decode("utf-8-sig")
    return None


def check_manifest(text: str) -> list[str]:
    problems: list[str] = []
    # Our own build output, not untrusted input.
    root = ET.fromstring(text)  # noqa: S314
    long_path = [e.text for e in root.iter(f"{{{NS_WINDOWS_SETTINGS_2016}}}longPathAware")]
    if [(t or "").strip().lower() for t in long_path] != ["true"]:
        problems.append(f"longPathAware must be exactly one element 'true', got {long_path!r}")
    levels = [e.attrib for e in root.iter(f"{{{NS_ASM_V3}}}requestedExecutionLevel")]
    if len(levels) != 1 or levels[0].get("level") != "asInvoker":
        problems.append(f"requestedExecutionLevel must be asInvoker, got {levels!r}")
    elif levels[0].get("uiAccess", "false").lower() != "false":
        problems.append("uiAccess must be false")
    return problems


def read_version_strings(pe: pefile.PE) -> dict[str, str]:
    out: dict[str, str] = {}
    for info in getattr(pe, "FileInfo", []) or []:
        for entry in info:
            for table in getattr(entry, "StringTable", []):
                for k, v in table.entries.items():
                    out[k.decode()] = v.decode()
    return out


def upx_sections(path: Path) -> list[str]:
    import pefile

    pe = pefile.PE(str(path), fast_load=True)
    try:
        names = [s.Name.rstrip(b"\0").decode("ascii", "replace") for s in pe.sections]
    finally:
        pe.close()
    return [n for n in names if n.upper().startswith("UPX")]


def check_bundle(bundle: Path, version: str) -> list[str]:
    import pefile  # imported here so the pure checks above work without it (tests)

    problems: list[str] = []
    exe = bundle / "stadv.exe"
    internal = bundle / "_internal"
    if not exe.is_file():
        return [f"{exe} not found"]

    pe = pefile.PE(str(exe), fast_load=True)
    try:
        pe.parse_data_directories(
            directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]]
        )
        manifest = read_manifest(pe)
        strings = read_version_strings(pe)
    finally:
        pe.close()

    if manifest is None:
        problems.append("stadv.exe has no embedded RT_MANIFEST resource")
    else:
        manifest_problems = check_manifest(manifest)
        problems.extend(manifest_problems)
        if not manifest_problems:
            print("manifest: longPathAware=true, requestedExecutionLevel=asInvoker, uiAccess=false")

    for key in ("FileVersion", "ProductVersion"):
        if strings.get(key) != version:
            problems.append(f"version resource {key}={strings.get(key)!r}, expected {version!r}")
    if strings.get("OriginalFilename") != "stadv.exe":
        problems.append(f"OriginalFilename={strings.get('OriginalFilename')!r}")

    packed = []
    for path in [exe, *internal.rglob("*.dll"), *internal.rglob("*.pyd")]:
        if upx_sections(path):
            packed.append(str(path.relative_to(bundle)))
    if packed:
        problems.append(f"UPX-packed files: {packed}")

    src_catalog = ROOT / "src" / "storage_advisor" / "rules" / "catalog"
    want = sorted(p.name for p in src_catalog.glob("*.yaml"))
    got = sorted(p.name for p in (internal / "storage_advisor/rules/catalog").glob("*.yaml"))
    if not want or want != got:
        problems.append(f"rule catalog mismatch: source {want}, bundle {got}")

    for pattern in (
        # licence texts (THIRD_PARTY_NOTICES.md)
        "python/LICENSE.txt",
        "python/cpython-3.*-license.rst",
        "typer/_click/LICENSE.txt",
        *(f"{dist}-*.dist-info" for dist in LICENSED_DISTS),
        # recycle executor (pywin32, imported lazily)
        "pywin32_system32/pythoncom3*.dll",
        "pywin32_system32/pywintypes3*.dll",
        "win32com/shell/shell.pyd",
    ):
        if not list(internal.glob(pattern)):
            problems.append(f"missing from bundle: _internal/{pattern}")

    print(f"version resource: {strings.get('FileVersion')} ({strings.get('ProductName')})")
    print(f"catalog files: {len(got)}; PE files without UPX: checked")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("bundle", type=Path, help="onedir folder containing stadv.exe")
    parser.add_argument("--version", default=None, help="expected version (default: source)")
    args = parser.parse_args(argv)
    version = args.version or source_version()
    problems = check_bundle(args.bundle, version)
    for p in problems:
        print(f"FAIL: {p}", file=sys.stderr)
    if not problems:
        print(f"OK: {args.bundle / 'stadv.exe'} passes all checks for {version}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
