**English** | [한국어](README.ko.md) | [日本語](README.ja.md)

# WhereDidMyGBGo

> **Status: v0.0.1 preview (unsigned).** Scanning, rule-based findings, the execution
> plan, recycle-bin-only cleaning, history and `doctor` work on Windows, in a desktop
> window and on the command line. The preview ships as an **unsigned** Windows installer,
> a command-line zip and a Python package (see [Install](#install) and the [FAQ](#faq));
> signed builds are planned for v0.1.0. Read the preview of every `clean` before you add
> `--execute`.

WhereDidMyGBGo is a Windows-first, open-source desktop app and command-line tool that
scans your local disk and goes beyond "what is big" to explain **"can I remove this, and
why?"**

The name is the question it answers: *where did my GB go?* The command is `wheremygb`.
Why this name, and what it replaced: [ADR-0012](docs/adr/0012-rename-to-wheredidmygbgo.md).

## What it will do

- **Deterministic rules decide.** Structural protection, a protected list (system files,
  credentials, certificates, virtual disks, mail stores) and declarative YAML rules classify each
  item as `safe`, `likely safe`, `review` or `protected`. The strictest verdict always wins.
- **AI only advises.** A small local model (llama.cpp) summarizes large, unclassified folders and
  explains what they probably are. It can sort and explain, but it can never make anything
  selectable or change a risk level.
- **Knows developer and ML clutter.** `node_modules`, `.venv`, build outputs, package caches,
  Hugging Face / Ollama models (per model), Docker/WSL disks, and Korean apps (KakaoTalk, Whale,
  NPKI protection).
- **Accurate numbers.** Hard links, cloud placeholders and recycle-bin limits are taken into
  account when estimating how much space you would actually get back.
- **Execution plan.** Things that cannot go to the recycle bin (for example `docker system prune`,
  `ollama rm`) are shown as text commands for you to run yourself.

## Safety promise

- **Recycle bin only.** The only destructive action on your files is moving items *you
  explicitly selected* to the recycle bin. If a location cannot guarantee a recycle (network
  drives, FAT/exFAT, `NukeOnDelete`, over-capacity, long paths, running as administrator), the tool
  refuses. It never empties the recycle bin and never deletes permanently.
- **Nothing leaves your PC by default.** No telemetry, no auto-update, no remote rules. The
  default AI runs locally. Cloud AI (bring your own key) is opt-in, and paths are masked before
  they are sent.
- **No self-elevation.** It never asks for administrator rights, and it refuses to clean when
  it is run elevated.
- **Fail closed.** Every item is checked again right before it moves (same file ID, no
  links inside, not protected, not changed since the scan, Recycle Bin large enough); if
  anything cannot be confirmed, the item is refused and left where it is.
- **Sync folders are skipped by default.** OneDrive and other cloud sync roots are not
  scanned unless you pass `--include-sync-roots`, and items there also need
  `--allow-sync-root`, because a deletion there reaches every device.
- **Storage Sense caveat.** If Storage Sense is set to empty the Recycle Bin after N days,
  recycled items can only be restored for about N days; `report --plan`, `clean`,
  `history` and `doctor` say so.

## Design

- [Design document (Korean)](docs/DESIGN.md)
- [Architecture Decision Records](docs/adr/README.md)

## Install

Requirements: Windows 10 22H2 or later, x64 (cleaning is Windows only; scanning and
reports also run on Linux and macOS).

### Windows app (recommended)

1. Download `WhereDidMyGBGo-0.0.1-setup-x64.exe` from the
   [releases page](https://github.com/ggreing/WhereDidMyGBGo/releases) (*after release*).
2. Run it. **No administrator rights are needed**: it installs for your account only, into
   `%LOCALAPPDATA%\Programs\WhereDidMyGBGo`, and adds WhereDidMyGBGo to the Start menu.
   A desktop icon and the `wheremygb` command on your PATH are optional (both unticked).
3. WhereDidMyGBGo opens when setup finishes: pick a folder, scan, review the list and
   move what you checked to the Recycle Bin.

The previews are **not code-signed**. SmartScreen may show "Windows protected your PC":
verify the download (below), then click **More info** and **Run anyway**. Smart App
Control in enforced mode blocks unsigned programs; see the [FAQ](#faq).

**Uninstall:** Settings > Apps > Installed apps > WhereDidMyGBGo > Uninstall. This removes
the program only. Your scan data and cleaning history (`%LOCALAPPDATA%\WhereDidMyGBGo`) are kept;
delete that folder yourself if you no longer need it. Items that are already in the Recycle
Bin stay there. **Upgrade:** run the newer setup; it closes a running WhereDidMyGBGo first.

### Command line and Python package (advanced)

The installer also contains the command-line tool `wheremygb.exe` (tick "Add the wheremygb command
to PATH", or run it from the install folder). Without the installer:

**Python package** (Python 3.12+; *after release*):

```console
uv tool install wheremygb        # command line only; or: pipx install wheremygb
wheremygb --version
pip install "wheremygb[gui]"     # with the window (Qt/PySide6); start it with wheremygb-gui
```

The v0.0.x previews go to TestPyPI first, not to PyPI. Until a version is on PyPI, install
the wheel attached to its [GitHub release](https://github.com/ggreing/WhereDidMyGBGo/releases)
(dependencies still come from PyPI):

```console
uv tool install https://github.com/ggreing/WhereDidMyGBGo/releases/download/v0.0.1/wheremygb-0.0.1-py3-none-any.whl
```

**Command-line zip** (no Python needed; *after release*): download
`wheremygb-0.0.1-win-x64.zip`, verify it (below), unzip it to a folder of your choice and run
`.\wheremygb.exe` from a terminal in that folder. Keep `wheremygb.exe` next to its `_internal`
folder. This zip has no window and no Qt.

### Verify a download

Every release has a `SHA256SUMS` file and GitHub build provenance (an attestation that the
file was built by this repository's release workflow):

```console
# PowerShell: compare with the line for the file in SHA256SUMS
Get-FileHash .\WhereDidMyGBGo-0.0.1-setup-x64.exe -Algorithm SHA256
# Linux / macOS / Git Bash
sha256sum -c SHA256SUMS --ignore-missing
# GitHub CLI: checks the signature and that the file was built from this repository
gh attestation verify WhereDidMyGBGo-0.0.1-setup-x64.exe --repo ggreing/wheremygb
gh attestation verify wheremygb-0.0.1-win-x64.zip --repo ggreing/wheremygb
```

## Usage

Shown with `uv run wheremygb` in a copy of this repository (requires Python 3.12+ and
[uv](https://docs.astral.sh/uv/)); with the package or the exe installed, drop `uv run`.

```console
py -3.13 -m uv sync                 # installs wheremygb into .venv (elsewhere: uv sync)
uv run wheremygb scan                   # your profile by default, or: uv run wheremygb scan D:\work
uv run wheremygb report                 # what takes space, findings by rule with handles <scan>:<id>
uv run wheremygb report --plan          # one ranked plan: Recycle Bin groups + commands to run yourself
uv run wheremygb clean                  # preview only: groups g1, g2, ..., capacity, what is left out
uv run wheremygb clean --select 7f3a9c:42,7f3a9c:43 --execute   # move these to the Recycle Bin
uv run wheremygb history                # what was moved, where it is in the Recycle Bin
uv run wheremygb doctor                 # read-only check-up; --export diag.zip for a bug report
```

- `clean` without `--execute` never moves anything. `--execute` asks for a selection
  (`1-5,8`, `g2`, `-g2.3`, `safe`, `none`, `?`) and a confirmation; add `--yes` to skip
  the prompts (it then needs `--select` handles). REVIEW items can only be picked by handle.
- Commands such as `ollama rm` or `docker system prune` are only ever shown as text: wheremygb
  never runs them.
- Every command takes `--plain`; `report`, `clean`, `history` and `doctor` take
  `--lang en|ko` (or set `WHEREMYGB_LANG`); `scan`, `report` and `doctor` can print `--json`.
  `WHEREMYGB_HOME` moves wheremygb's own data (scan database, audit log) to another local folder.

## FAQ

**Windows SmartScreen says "Windows protected your PC".** The v0.0.x installer and exe
are not code-signed yet, so SmartScreen does not know them. If you verified the download (above),
click **More info** and then **Run anyway**. Signed builds are planned for v0.1.0.

**The installer or exe is blocked by Smart App Control.** In enforced mode, Smart App Control blocks
unsigned programs and there is no way to allow one. Use the Python package instead
(`uv tool install wheremygb` or `pipx install wheremygb`, or the release wheel
while a preview is on TestPyPI only); it runs on your own Python and works the same way.

**Why is the exe a folder and not a single file?** A one-file exe unpacks itself to
`%TEMP%` on every start, which is slow and often trips antivirus heuristics. The onedir
layout starts quickly and contains the licence texts of everything it bundles (see
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)). In the app it also keeps the Qt
libraries (LGPL-3.0) as separate files that you can replace.

**Where does WhereDidMyGBGo keep its data?** In `%LOCALAPPDATA%\WhereDidMyGBGo` (scan database,
audit log of every move), separate from the program folder
`%LOCALAPPDATA%\Programs\WhereDidMyGBGo`. Uninstalling removes only the program folder.
`WHEREMYGB_HOME` moves the data to another local folder.

## Development quickstart

Requirements: Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```console
py -3.13 -m uv sync          # Windows; elsewhere: uv sync
uv run pytest
uv run wheremygb --version
uv run wheremygb doctor
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for linting, type checking and the rule review policy.

## License

[MIT](LICENSE) © 2026 ggreing
