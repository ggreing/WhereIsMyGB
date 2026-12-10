r"""Check a built PyInstaller onedir bundle before it is shipped (DESIGN §12, ADR-0008/0010).

Usage::

    uv run --group build python packaging/check_exe.py dist/pyinstaller/whereismygb
    uv run --group build python packaging/check_exe.py dist/pyinstaller/WhereIsMyGB

Checks (any failure exits 1):

* ``whereismygb.exe`` embeds an application manifest (RT_MANIFEST) that declares
  ``longPathAware`` = ``true`` and ``requestedExecutionLevel`` = ``asInvoker`` without
  ``uiAccess`` (whereismygb never asks for elevation, ADR-0007);
* the version resource matches ``src/whereismygb/__about__.py`` (or ``--version``);
* no PE file in the bundle is UPX-packed (no ``UPX*`` sections);
* the rule catalog (every ``rules/catalog/*.yaml`` of the source tree), the pywin32
  pieces the recycle executor needs (``pythoncom3*.dll``, ``pywintypes3*.dll``,
  ``win32com/shell/shell.pyd``) and the licence texts (CPython's ``LICENSE.txt``, the
  ``.dist-info`` of every bundled distribution, Typer's vendored Click licence) are in
  the bundle.

When the folder also holds ``WhereIsMyGB-App.exe`` (the installer bundle built from
``whereismygb-app.spec``), the window is checked as well:

* ``WhereIsMyGB-App.exe`` is a windowed (GUI subsystem) exe with an icon, the same manifest
  rules and version resource; ``whereismygb.exe`` stays a console exe;
* ``whereismygb.exe``'s embedded module archive contains no ``PySide6``, ``shiboken6`` or
  ``whereismygb.gui`` module (the console program never imports Qt), while
  ``WhereIsMyGB-App.exe``'s has ``whereismygb.gui.app``;
* Qt is present as separate, replaceable files (LGPL-3.0): ``Qt6Core/Gui/Widgets.dll``,
  the ``QtCore/QtGui/QtWidgets.pyd`` bindings, ``shiboken6/Shiboken.pyd``, the
  ``qwindows``, ``qoffscreen`` and ``qico`` plugins; and trimmed: no other ``Qt6*.dll``,
  plugin or translation, no ``opengl32sw.dll``, no Qt tools (``*.exe`` under PySide6);
* the documents the About page opens (``_internal/LICENSE``,
  ``_internal/THIRD_PARTY_NOTICES.md``, ``_internal/licenses/LGPL-3.0.txt`` and
  ``GPL-3.0.txt``), the PySide6/shiboken6 ``.dist-info`` and the window icon are present;
* the Claude SDK (extra ``cloud``): ``anthropic`` and ``pydantic`` are in the window's
  archive and not in ``whereismygb.exe``'s, and the ``.dist-info`` (licence texts) of the
  SDK and every dependency it pulls in are bundled;
* the local AI engine (ADR-0014): ``engine\llama-server.exe``, the DLLs it loads, the CPU
  backends and the llama.cpp / OpenMP licences are next to the window, and nothing else
  from the upstream zip (no other tool, no ``ggml-rpc.dll``).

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
RT_GROUP_ICON = 14
SUBSYSTEM_GUI = 2  # IMAGE_SUBSYSTEM_WINDOWS_GUI
SUBSYSTEM_CONSOLE = 3  # IMAGE_SUBSYSTEM_WINDOWS_CUI
GUI_EXE = "WhereIsMyGB-App.exe"
# Modules the console exe must not contain (ADR-0010: the CLI never imports Qt).
CONSOLE_FORBIDDEN = ("PySide6", "shiboken6", "whereismygb.gui")
# Qt as separate files in the installer bundle (relative to _internal/).
QT_REQUIRED = (
    "PySide6/Qt6Core.dll",
    "PySide6/Qt6Gui.dll",
    "PySide6/Qt6Widgets.dll",
    "PySide6/QtCore.pyd",
    "PySide6/QtGui.pyd",
    "PySide6/QtWidgets.pyd",
    "PySide6/pyside6.abi3.dll",
    "shiboken6/Shiboken.pyd",
    "shiboken6/shiboken6.abi3.dll",
    "PySide6/plugins/platforms/qwindows.dll",
    "PySide6/plugins/platforms/qoffscreen.dll",
    "PySide6/plugins/imageformats/qico.dll",
)
GUI_DOCUMENTS = (
    "LICENSE",
    "THIRD_PARTY_NOTICES.md",
    "licenses/LGPL-3.0.txt",
    "licenses/GPL-3.0.txt",
    "pyside6_essentials-*.dist-info",
    "shiboken6-*.dist-info",
    "whereismygb/gui/whereismygb.ico",
)
# The Claude SDK and its dependencies (spec_common.CLOUD_DISTS, as .dist-info folder names).
CLOUD_DIST_INFO = (
    "anthropic",
    "anyio",
    "idna",
    "typing_extensions",
    "docstring_parser",
    "httpx2",
    "httpcore2",
    "h11",
    "truststore",
    "jiter",
    "opentelemetry_api",
    "pydantic",
    "pydantic_core",
    "annotated_types",
    "typing_inspection",
    "sniffio",
)
# The local AI engine next to the window (relative to the bundle; build_installer.py).
ENGINE_REQUIRED = (
    "engine/llama-server.exe",
    "engine/llama-server-impl.dll",
    "engine/llama-common.dll",
    "engine/llama.dll",
    "engine/mtmd.dll",
    "engine/ggml.dll",
    "engine/ggml-base.dll",
    "engine/libomp.dll",
    "engine/ggml-cpu-x64.dll",
    "engine/ggml-cpu-haswell.dll",
    "engine/LICENSE-llama.cpp.txt",
    "engine/LICENSE-LLVM-OpenMP",
    # the Visual C++ runtime llama-server imports (copies of the bundle's own)
    "engine/MSVCP140.dll",
    "engine/VCRUNTIME140.dll",
    "engine/VCRUNTIME140_1.dll",
)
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
    "pydantic",
    "pydantic_core",
    "annotated_types",
    "typing_inspection",
    "typing_extensions",
)


def source_version() -> str:
    about = (ROOT / "src" / "whereismygb" / "__about__.py").read_text(encoding="utf-8")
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


def check_exe_file(exe: Path, version: str, *, gui: bool = False) -> list[str]:
    """Manifest, version resource and subsystem (console, or windowed when ``gui``) of one
    exe; a windowed exe must also carry an icon (RT_GROUP_ICON)."""
    import pefile  # imported here so the pure checks above work without it (tests)

    if not exe.is_file():
        return [f"{exe} not found"]
    problems: list[str] = []
    pe = pefile.PE(str(exe), fast_load=True)
    try:
        pe.parse_data_directories(
            directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]]
        )
        manifest = read_manifest(pe)
        strings = read_version_strings(pe)
        subsystem = pe.OPTIONAL_HEADER.Subsystem
        resources = getattr(pe, "DIRECTORY_ENTRY_RESOURCE", None)
        types = {r.id for r in resources.entries} if resources is not None else set()
    finally:
        pe.close()

    if manifest is None:
        problems.append(f"{exe.name} has no embedded RT_MANIFEST resource")
    else:
        manifest_problems = [f"{exe.name}: {m}" for m in check_manifest(manifest)]
        problems.extend(manifest_problems)
        if not manifest_problems:
            print(
                f"{exe.name} manifest: longPathAware=true, requestedExecutionLevel=asInvoker,"
                " uiAccess=false"
            )

    for key in ("FileVersion", "ProductVersion"):
        if strings.get(key) != version:
            problems.append(
                f"{exe.name}: version resource {key}={strings.get(key)!r}, expected {version!r}"
            )
    if strings.get("OriginalFilename") != exe.name:
        problems.append(f"{exe.name}: OriginalFilename={strings.get('OriginalFilename')!r}")
    if strings.get("ProductName") != "WhereIsMyGB":
        problems.append(f"{exe.name}: ProductName={strings.get('ProductName')!r}")
    want = SUBSYSTEM_GUI if gui else SUBSYSTEM_CONSOLE
    if subsystem != want:
        problems.append(f"{exe.name}: PE subsystem {subsystem}, expected {want}")
    if gui and RT_GROUP_ICON not in types:
        problems.append(f"{exe.name} has no icon (RT_GROUP_ICON)")
    print(f"{exe.name}: version {strings.get('FileVersion')} ({strings.get('ProductName')})")
    return problems


def check_bundle(bundle: Path, version: str) -> list[str]:
    exe = bundle / "whereismygb.exe"
    internal = bundle / "_internal"
    if not exe.is_file():
        return [f"{exe} not found"]
    problems = check_exe_file(exe, version)

    packed = []
    for path in [exe, *internal.rglob("*.dll"), *internal.rglob("*.pyd")]:
        if upx_sections(path):
            packed.append(str(path.relative_to(bundle)))
    if packed:
        problems.append(f"UPX-packed files: {packed}")

    src_catalog = ROOT / "src" / "whereismygb" / "rules" / "catalog"
    want = sorted(p.name for p in src_catalog.glob("*.yaml"))
    got = sorted(p.name for p in (internal / "whereismygb/rules/catalog").glob("*.yaml"))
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

    console = archive_modules(exe)
    bad = forbidden_modules(console)
    if bad:
        problems.append(f"whereismygb.exe contains GUI/Qt modules: {bad[:10]}")
    if not (bundle / GUI_EXE).is_file():
        # the standalone console zip carries no Qt at all
        qt_dirs = [d for d in ("PySide6", "shiboken6") if (internal / d).exists()]
        if qt_dirs:
            problems.append(f"console bundle contains {qt_dirs}")

    print(f"catalog files: {len(got)}; PE files without UPX: checked")
    print(
        f"archive: whereismygb.exe {len(console)} modules, none from {', '.join(CONSOLE_FORBIDDEN)}"
    )
    return problems


def archive_modules(exe: Path) -> set[str]:
    """Module names in the PYZ archive embedded in a PyInstaller exe."""
    from PyInstaller.archive.readers import CArchiveReader

    archive = CArchiveReader(str(exe))
    names = [n for n in archive.toc if n.endswith(".pyz")]
    if len(names) != 1:
        raise ValueError(f"{exe.name}: expected one PYZ archive, found {names}")
    return set(archive.open_embedded_archive(names[0]).toc)


def forbidden_modules(
    modules: set[str], prefixes: tuple[str, ...] = CONSOLE_FORBIDDEN
) -> list[str]:
    """Modules that are, or are inside, one of ``prefixes``."""
    return sorted(m for m in modules if any(m == p or m.startswith(p + ".") for p in prefixes))


def qt_extras(internal: Path) -> list[str]:
    """Qt files that the trimmed bundle must not contain (relative to ``_internal``)."""
    allowed = set(QT_REQUIRED)
    extras: list[str] = []
    for path in sorted(internal.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(internal).as_posix()
        name = path.name
        if rel in allowed:
            continue
        if (
            (name.startswith("Qt6") and name.endswith(".dll"))
            or rel.startswith(("PySide6/plugins/", "PySide6/translations/", "PySide6/qml/"))
            or name.lower() == "opengl32sw.dll"
            or (rel.startswith("PySide6/") and name.lower().endswith(".exe"))
            or (rel.startswith("PySide6/Qt") and name.endswith(".pyd"))
        ):
            extras.append(rel)
    return sorted(extras)


def check_gui_bundle(bundle: Path, version: str) -> list[str]:
    """The installer bundle: :func:`check_bundle` (whereismygb.exe) plus the window checks."""
    internal = bundle / "_internal"
    problems = check_bundle(bundle, version)
    problems += check_exe_file(bundle / GUI_EXE, version, gui=True)
    if problems and not (bundle / GUI_EXE).is_file():
        return problems

    window = archive_modules(bundle / GUI_EXE)
    if "whereismygb.gui.app" not in window or "PySide6" not in window:
        problems.append(f"{GUI_EXE} lacks whereismygb.gui.app or PySide6")
    print(f"archive: {GUI_EXE} {len(window)} modules")

    for rel in QT_REQUIRED:
        if not (internal / rel).is_file():
            problems.append(f"missing Qt file: _internal/{rel}")
    extras = qt_extras(internal)
    if extras:
        problems.append(f"Qt files that should have been trimmed: {extras[:20]}")
    for pattern in GUI_DOCUMENTS:
        if not list(internal.glob(pattern)):
            problems.append(f"missing from bundle: _internal/{pattern}")
    print(f"Qt files: {len(QT_REQUIRED)} required present, {len(extras)} extra")
    problems += check_cloud(window, archive_modules(bundle / "whereismygb.exe"), internal)
    problems += check_engine_files(bundle)
    return problems


def check_cloud(window: set[str], console: set[str], internal: Path) -> list[str]:
    """The Claude SDK is in the window and not in the console exe; licences bundled."""
    problems: list[str] = []
    for module in ("anthropic", "pydantic", "pydantic_core", "httpx2"):
        if module not in window:
            problems.append(f"{GUI_EXE} lacks the module {module} (extra cloud)")
    if "anthropic" in console:
        problems.append("whereismygb.exe contains the Claude SDK")
    for dist in CLOUD_DIST_INFO:
        if not list(internal.glob(f"{dist}-*.dist-info")):
            problems.append(f"missing from bundle: _internal/{dist}-*.dist-info")
    return problems


def check_engine_files(bundle: Path) -> list[str]:
    """The engine folder holds what llama-server needs and nothing else from the zip."""
    problems = [
        f"missing engine file: {rel}" for rel in ENGINE_REQUIRED if not (bundle / rel).is_file()
    ]
    engine = bundle / "engine"
    if engine.is_dir():
        for p in engine.iterdir():
            name = p.name.lower()
            if (name.endswith(".exe") and name != "llama-server.exe") or name == "ggml-rpc.dll":
                problems.append(f"engine folder holds {p.name}, which the app does not use")
        print(f"engine files: {len(list(engine.iterdir()))}")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("bundle", type=Path, help="onedir folder containing whereismygb.exe")
    parser.add_argument("--version", default=None, help="expected version (default: source)")
    args = parser.parse_args(argv)
    version = args.version or source_version()
    gui = (args.bundle / GUI_EXE).is_file()
    problems = (check_gui_bundle if gui else check_bundle)(args.bundle, version)
    for p in problems:
        print(f"FAIL: {p}", file=sys.stderr)
    if not problems:
        what = f"{GUI_EXE} and whereismygb.exe" if gui else "whereismygb.exe"
        print(f"OK: {what} in {args.bundle} pass all checks for {version}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
