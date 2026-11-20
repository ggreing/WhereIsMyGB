r"""Build the Windows installer: GUI bundle -> checks -> smoke test -> Inno Setup (ADR-0010).

Usage (Windows, from the repository root)::

    py -3.13 -m uv sync --locked --no-dev --group build --extra gui --extra cloud
    py -3.13 -m uv run --no-sync python packaging/build_installer.py [--iscc PATH]

Steps:

1. PyInstaller ``packaging/pyinstaller/whereismygb-app.spec`` ->
   ``dist/pyinstaller/WhereIsMyGB/`` (``WhereIsMyGB-App.exe`` + ``whereismygb.exe``, onedir;
   the window carries the ``cloud`` extra, the Claude SDK);
2. the local AI engine (ADR-0014): the pinned upstream llama.cpp release zip
   (:data:`LLAMA_URL`, exact size and SHA-256) is downloaded once into
   ``build/cache/llama.cpp`` (reused when it verifies, refused when it does not). Only
   ``llama-server.exe`` and the DLLs it loads (:data:`ENGINE_FILES`, its import closure,
   checked again on every build by :func:`missing_imports`; the CPU backends
   :data:`ENGINE_CPU_BACKENDS` it loads at run time) and the OpenMP licence go into
   ``engine\`` next to ``WhereIsMyGB-App.exe`` (where ``llm.engine.locate_engine`` looks in
   the installed app), with the llama.cpp MIT licence and copies of the Visual C++ runtime
   DLLs the bundle already ships. ``engine\llama-server.exe --version`` must start: the
   only upstream binary this script runs, and no model is loaded;
3. ``packaging/check_exe.py`` on that folder (manifests, version resources, windowed GUI
   exe with icon, no Qt in ``whereismygb.exe``, trimmed Qt as separate files, licence texts,
   the engine files, the Claude SDK in the window's archive);
4. ``packaging/smoke_gui_exe.py`` (``WhereIsMyGB-App.exe --smoke`` offscreen; nothing is
   scanned; the frozen window imports the Claude SDK and finds the engine);
5. ``ISCC.exe /DAppVersion=<version> ... packaging/installer/whereismygb.iss`` ->
   ``dist/WhereIsMyGB-<version>-setup-x64.exe``;
6. prints the size of the onedir folder and of the setup, and the setup's SHA-256.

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
import struct
import subprocess
import sys
import urllib.request
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "packaging" / "pyinstaller" / "whereismygb-app.spec"
ISS = ROOT / "packaging" / "installer" / "whereismygb.iss"
DIST = ROOT / "dist"
BUNDLE = DIST / "pyinstaller" / "WhereIsMyGB"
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


# The local AI engine (ADR-0014): upstream llama.cpp b12360 (= v1.0.0, commit 2d8a325029),
# CPU build for Windows x64. Pinned by exact size and SHA-256; fetched at build time only.
LLAMA_TAG = "b12360"
LLAMA_ZIP = f"llama-{LLAMA_TAG}-bin-win-cpu-x64.zip"
LLAMA_URL = f"https://github.com/ggml-org/llama.cpp/releases/download/{LLAMA_TAG}/{LLAMA_ZIP}"
LLAMA_SIZE = 25_097_627
LLAMA_SHA256 = "eae1726047e0eaa707b1302929d196c999b96c2f243b21aea6e93bcebacc4e17"
ENGINE_CACHE = ROOT / "build" / "cache" / "llama.cpp"
ENGINE_DIR = "engine"
#: ``llama-server.exe`` and its import closure inside the zip (recorded 2026-11-20 from
#: b12360 with :func:`pe_imports`; :func:`missing_imports` checks it on every build). The
#: other 30 files of the zip (the other tools, ``ggml-rpc.dll`` and its server) stay out.
ENGINE_FILES = (
    "llama-server.exe",
    "llama-server-impl.dll",
    "llama-common.dll",
    "llama.dll",
    "mtmd.dll",
    "ggml.dll",
    "ggml-base.dll",
    "libomp.dll",
)
#: CPU backends ``ggml`` loads at run time (``GGML_BACKEND_DL``: the best one for the CPU).
ENGINE_CPU_BACKENDS = tuple(
    f"ggml-cpu-{v}.dll"
    for v in (
        "x64",
        "sse42",
        "sandybridge",
        "ivybridge",
        "piledriver",
        "haswell",
        "skylakex",
        "cannonlake",
        "cascadelake",
        "cooperlake",
        "icelake",
        "alderlake",
        "sapphirerapids",
        "zen4",
    )
)
#: Licence files shipped in the zip (the OpenMP runtime ``libomp.dll``).
ENGINE_LICENSES = ("LICENSE-LLVM-OpenMP",)
#: The zip has no licence file of llama.cpp itself: ours (MIT) goes next to it.
ENGINE_MIT = ROOT / "packaging" / "licenses" / "llama.cpp-MIT.txt"
ENGINE_MIT_NAME = "LICENSE-llama.cpp.txt"
#: Visual C++ runtime DLLs ``llama-server`` imports: copies of the ones the bundle already
#: ships (Python / PySide6), so the engine starts without a separate VC++ install. Required:
#: the build stops when one is missing (``check_exe.py`` checks them too).
VC_RUNTIME = ("MSVCP140.dll", "VCRUNTIME140.dll", "VCRUNTIME140_1.dll")
_SYSTEM_DLL = re.compile(
    r"^(kernel32|advapi32|user32|ws2_32|crypt32|psapi|ole32|shell32|bcrypt|ntdll|"
    r"msvcp140(_\d)?|vcruntime140(_\d)?|api-ms-win-.*)\.dll$",
    re.IGNORECASE,
)


def source_version() -> str:
    about = (ROOT / "src" / "whereismygb" / "__about__.py").read_text(encoding="utf-8")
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
    return f"WhereIsMyGB-{version}-setup-x64.exe"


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


# --- the local AI engine ----------------------------------------------------------------------


def _matches(path: Path, size: int, digest: str) -> bool:
    return path.stat().st_size == size and sha256(path) == digest


def _urlopen(url: str) -> Any:
    return urllib.request.urlopen(url, timeout=120)  # noqa: S310 - https only (checked)


def fetch_engine_zip(
    cache: Path = ENGINE_CACHE,
    *,
    url: str = LLAMA_URL,
    size: int = LLAMA_SIZE,
    digest: str = LLAMA_SHA256,
    opener: Callable[[str], Any] = _urlopen,
) -> Path:
    """The pinned engine zip in ``cache``: reused when it verifies, else downloaded once.

    Raises:
        SystemExit: a cached file or the download does not match the pinned size and
            SHA-256 (a cached mismatch is never replaced silently: delete it yourself).
    """
    cache.mkdir(parents=True, exist_ok=True)
    target = cache / url.rsplit("/", 1)[-1]
    if target.is_file():
        if _matches(target, size, digest):
            print(f"engine: reusing {target}")
            return target
        raise SystemExit(
            f"FAIL: {target} does not match the pinned size/SHA-256; delete it and build again"
        )
    if not url.startswith("https://"):
        raise SystemExit(f"FAIL: refusing a non-https engine URL: {url}")
    part = target.with_name(target.name + ".part")
    print(f"engine: downloading {url}")
    with opener(url) as resp, part.open("wb") as out:
        left = size + 1  # one byte more than pinned is enough to know it is wrong
        while left > 0:
            chunk = resp.read(min(1 << 20, left))
            if not chunk:
                break
            out.write(chunk)
            left -= len(chunk)
    if not _matches(part, size, digest):
        got = (part.stat().st_size, sha256(part))
        part.unlink()
        raise SystemExit(f"FAIL: the engine download does not match the pin: {got}")
    part.replace(target)
    return target


def engine_members() -> tuple[str, ...]:
    """Every file taken from the zip (see :data:`ENGINE_FILES`)."""
    return (*ENGINE_FILES, *ENGINE_CPU_BACKENDS, *ENGINE_LICENSES)


def install_engine(zip_path: Path, bundle: Path, *, mit: Path = ENGINE_MIT) -> Path:
    """Put the engine files into ``<bundle>/engine`` (replacing an older build's folder)."""
    engine = bundle / ENGINE_DIR
    if engine.exists():
        shutil.rmtree(engine)
    engine.mkdir(parents=True)
    with zipfile.ZipFile(zip_path) as z:
        names = {i.filename: i for i in z.infolist()}
        missing = [m for m in engine_members() if m not in names]
        if missing:
            raise SystemExit(f"FAIL: the engine zip lacks {missing}")
        for member in engine_members():  # plain names only: nothing outside engine\
            (engine / member).write_bytes(z.read(names[member]))
    shutil.copyfile(mit, engine / ENGINE_MIT_NAME)
    internal = bundle / "_internal"
    for dll in VC_RUNTIME:
        for where in (internal, internal / "PySide6", internal / "shiboken6"):
            found = next(
                (p for p in sorted(where.glob("*.dll")) if p.name.lower() == dll.lower()), None
            )
            if found is not None:
                shutil.copyfile(found, engine / dll)
                break
        else:
            raise SystemExit(f"FAIL: {dll} is not in the bundle; llama-server needs it")
    return engine


def pe_imports(path: Path) -> list[str]:
    """DLL names a PE file imports (import and delay-import tables; standard library only)."""
    data = path.read_bytes()
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    if data[pe : pe + 4] != b"PE\0\0":
        raise ValueError(f"{path.name} is not a PE file")
    coff = pe + 4
    sections_n = struct.unpack_from("<H", data, coff + 2)[0]
    opt_size = struct.unpack_from("<H", data, coff + 16)[0]
    opt = coff + 20
    dirs = opt + (112 if struct.unpack_from("<H", data, opt)[0] == 0x20B else 96)
    sections = []
    for i in range(sections_n):
        vsize, va, rsize, ptr = struct.unpack_from("<IIII", data, opt + opt_size + 40 * i + 8)
        sections.append((va, max(vsize, rsize), ptr))

    def at(rva: int) -> int:
        for va, size, ptr in sections:
            if va <= rva < va + size:
                return rva - va + ptr
        raise ValueError(f"{path.name}: RVA {rva:#x} outside every section")

    def name(rva: int) -> str:
        o = at(rva)
        return data[o : data.index(b"\0", o)].decode("ascii")

    out: list[str] = []
    for index, step, field in ((1, 20, 12), (13, 32, 4)):  # imports, delay imports
        table = struct.unpack_from("<I", data, dirs + 8 * index)[0]
        o = at(table) if table else -1
        while o >= 0:
            rva = struct.unpack_from("<I", data, o + field)[0]
            if rva == 0:
                break
            out.append(name(rva))
            o += step
    return out


def missing_imports(engine: Path, root: str = "llama-server.exe") -> list[str]:
    """Problems of the engine folder: DLLs a PE in it imports that are neither in it nor
    part of Windows / the VC++ runtime, and PE files ``root`` never reaches (other than the
    CPU backends, loaded at run time, and the runtime copies). Empty when complete."""
    local = {p.name.lower(): p for p in engine.iterdir() if p.suffix.lower() in (".exe", ".dll")}
    missing: set[str] = set()
    for p in local.values():
        for dll in pe_imports(p):
            if dll.lower() not in local and not _SYSTEM_DLL.match(dll):
                missing.add(f"missing: {dll} (imported by {p.name})")
    seen: set[str] = set()
    todo = [root.lower()]
    while todo:
        n = todo.pop()
        if n in seen or n not in local:
            continue
        seen.add(n)
        todo += [d.lower() for d in pe_imports(local[n])]
    extra = _runtime_names()
    unused = [
        f"unused: {n}"
        for n in sorted(local)
        if n not in seen and not n.startswith("ggml-cpu-") and n not in extra
    ]
    return sorted(missing) + unused


def _runtime_names() -> set[str]:
    return {d.lower() for d in VC_RUNTIME}


def check_engine(engine: Path, timeout_s: int = 60) -> str:
    """``engine/llama-server.exe --version`` (no model, no server): the build's only run of
    an upstream binary. Returns its output.

    Raises:
        SystemExit: it did not start, or does not report the pinned build.
    """
    exe = engine / "llama-server.exe"
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("LLAMA_")}
    proc = subprocess.run(  # noqa: S603 (fixed argument list, no shell)
        [str(exe), "--version"],
        cwd=engine,
        env=env,
        capture_output=True,
        timeout=timeout_s,
        check=False,
    )
    text = (proc.stdout + proc.stderr).decode("utf-8", "replace").strip()
    print(f"$ {ENGINE_DIR}\\llama-server.exe --version  -> exit {proc.returncode}")
    for line in text.splitlines():
        print(f"    {line}")
    if proc.returncode != 0 or LLAMA_TAG[1:] not in text:
        raise SystemExit(f"FAIL: llama-server --version: exit {proc.returncode}, {text[:200]!r}")
    return text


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
    engine = install_engine(fetch_engine_zip(), BUNDLE)
    gaps = missing_imports(engine)
    if gaps:
        print(f"FAIL: engine folder: {gaps}", file=sys.stderr)
        return 1
    print(f"engine: {len(list(engine.iterdir()))} files in {engine}")
    check_engine(engine)
    run([py, str(ROOT / "packaging" / "check_exe.py"), str(BUNDLE), "--version", version])
    run(
        [
            py,
            str(ROOT / "packaging" / "smoke_gui_exe.py"),
            str(BUNDLE / "WhereIsMyGB-App.exe"),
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
