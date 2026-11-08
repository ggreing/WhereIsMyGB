r"""Print the GitHub Release body for a version: preview banner + its CHANGELOG section.

Usage::

    python packaging/release_notes.py 0.0.1 --target testpypi > notes.md

Fails (exit 1) when ``CHANGELOG.md`` has no ``## [<version>] - <date>`` section, so a
release can never go out with an empty or stale body.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO = "ggreing/storage-advisor"

BANNER = """\
> [!WARNING]
> **Unsigned preview ({version}).** The Windows installer and exe are **not code-signed**
> yet. SmartScreen may warn ("More info" -> "Run anyway"); with Smart App Control in
> enforced mode they will not run at all - use the Python package instead
> (`uv tool install storage-advisor` or `pipx install storage-advisor`{pypi_note}).
> Read the preview of every `stadv clean` before you add `--execute`.

**Windows app:** download `StorageAdvisor-{version}-setup-x64.exe`, run it (no administrator
rights needed; it installs for your account only) and Storage Advisor opens. Uninstall it
from Settings -> Apps; your scan data and history in `%LOCALAPPDATA%\\stadv` are kept.
The command-line tool alone is in `stadv-{version}-win-x64.zip`.

### Verify the download

```console
sha256sum -c SHA256SUMS --ignore-missing          # or PowerShell: Get-FileHash <file>
gh attestation verify StorageAdvisor-{version}-setup-x64.exe --repo {repo}
gh attestation verify stadv-{version}-win-x64.zip --repo {repo}
```

"""


def changelog_section(text: str, version: str) -> str | None:
    heading = re.compile(rf"^## \[{re.escape(version)}\] - \d{{4}}-\d{{2}}-\d{{2}}\s*$", re.M)
    match = heading.search(text)
    if match is None:
        return None
    rest = text[match.end() :]
    end = re.search(r"^## \[", rest, re.M)
    body = rest[: end.start()] if end else rest
    # Drop link reference definitions ("[0.0.1]: https://...") at the end of the file.
    body = re.sub(r"^\[[^\]]+\]: \S+\s*$", "", body, flags=re.M)
    return body.strip() or None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("version")
    parser.add_argument(
        "--target",
        choices=["pypi", "testpypi", "none"],
        default="pypi",
        help="where the release workflow published the Python package",
    )
    args = parser.parse_args(argv)
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    section = changelog_section(text, args.version)
    if section is None:
        print(
            f"FAIL: no '## [{args.version}] - YYYY-MM-DD' section in CHANGELOG.md", file=sys.stderr
        )
        return 1
    wheel = (
        f"https://github.com/{REPO}/releases/download/v{args.version}/"
        f"storage_advisor-{args.version}-py3-none-any.whl"
    )
    where = {
        "pypi": "",
        "testpypi": "; this preview is on TestPyPI only, so install the wheel below: ",
        "none": "; this build is not on PyPI, so install the wheel below: ",
    }[args.target]
    pypi_note = f"{where}`uv tool install {wheel}`" if where else ""
    sys.stdout.write(BANNER.format(version=args.version, repo=REPO, pypi_note=pypi_note))
    sys.stdout.write(section + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
