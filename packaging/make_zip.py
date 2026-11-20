r"""Zip the onedir bundle as ``dist/whereismygb-<version>-win-x64.zip`` (DESIGN §12).

Usage::

    python packaging/make_zip.py dist/pyinstaller/whereismygb --out dist

The archive holds one top folder ``whereismygb-<version>-win-x64/`` with ``whereismygb.exe``,
``_internal/``, ``LICENSE``, ``THIRD_PARTY_NOTICES.md`` and ``README.txt``. Entries are
sorted and stamped with ``SOURCE_DATE_EPOCH`` (default 1980-01-01) so the archive layout
does not depend on the build machine.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXTRA_FILES = ("LICENSE", "THIRD_PARTY_NOTICES.md")
README_TXT = """\
WhereIsMyGB (whereismygb) {version} - UNSIGNED PREVIEW for Windows x64

Run from this folder in a terminal:   .\\whereismygb.exe --help
Keep whereismygb.exe next to the _internal folder.

This build is not code-signed. SmartScreen may warn ("More info" -> "Run anyway").
With Smart App Control in enforced mode it will not run at all; use the Python
package instead (see the README; once it is on PyPI):
    uv tool install whereismygb      (or: pipx install whereismygb)

Verify the download against SHA256SUMS and the GitHub build provenance:
    https://github.com/ggreing/WhereIsMyGB/releases
"""


def source_version() -> str:
    about = (ROOT / "src" / "whereismygb" / "__about__.py").read_text(encoding="utf-8")
    match = re.search(r'^__version__ = "([^"]+)"$', about, re.MULTILINE)
    if match is None:
        raise SystemExit("cannot read __version__ from __about__.py")
    return match.group(1)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("bundle", type=Path, help="onedir folder containing whereismygb.exe")
    parser.add_argument("--out", type=Path, default=ROOT / "dist", help="output folder")
    parser.add_argument("--version", default=None, help="version (default: source)")
    args = parser.parse_args(argv)
    version = args.version or source_version()
    bundle: Path = args.bundle
    if not (bundle / "whereismygb.exe").is_file():
        print(f"FAIL: {bundle / 'whereismygb.exe'} not found", file=sys.stderr)
        return 1

    epoch = int(os.environ.get("SOURCE_DATE_EPOCH", "315532800"))  # 1980-01-01
    stamp = time.gmtime(max(epoch, 315532800))[:6]
    top = f"whereismygb-{version}-win-x64"
    args.out.mkdir(parents=True, exist_ok=True)
    target = args.out / f"{top}.zip"

    entries: list[tuple[str, bytes]] = []
    for path in sorted(bundle.rglob("*")):
        if path.is_file():
            entries.append((f"{top}/{path.relative_to(bundle).as_posix()}", path.read_bytes()))
    for name in EXTRA_FILES:
        entries.append((f"{top}/{name}", (ROOT / name).read_bytes()))
    readme = README_TXT.format(version=version).replace("\n", "\r\n").encode("utf-8")
    entries.append((f"{top}/README.txt", readme))

    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for name, data in sorted(entries):
            info = zipfile.ZipInfo(name, date_time=stamp)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, data, compresslevel=9)
    print(f"wrote {target} ({target.stat().st_size:,} bytes, {len(entries)} files)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
