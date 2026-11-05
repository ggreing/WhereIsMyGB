r"""Write ``SHA256SUMS`` for release files (same format as ``sha256sum``; check with ``-c``).

Usage::

    python packaging/sha256sums.py dist/*.whl dist/*.tar.gz dist/*.zip --out dist/SHA256SUMS

Each line is ``<sha256>  <file name>`` (two spaces, base name only, LF line ends), sorted by
name. Verify on Linux/macOS with ``sha256sum -c SHA256SUMS`` and on Windows with
``Get-FileHash -Algorithm SHA256 <file>``.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    files: list[Path] = sorted(args.files, key=lambda p: p.name)
    names = [p.name for p in files]
    if len(set(names)) != len(names):
        print("FAIL: duplicate file names", file=sys.stderr)
        return 1
    lines = [f"{digest(p)}  {p.name}\n" for p in files]
    args.out.write_bytes("".join(lines).encode("ascii"))
    sys.stdout.write("".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
