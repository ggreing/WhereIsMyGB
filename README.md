**English** | [한국어](README.ko.md) | [日本語](README.ja.md)

# WhereIsMyGB

**See what fills your Windows drive, whether you can remove it, and why.**
A free, open-source desktop app and command-line tool. It only ever moves what you pick to
the Recycle Bin.

<img src="docs/images/demo-en.gif" width="820" alt="Picking two drives, scanning them, looking at the results by grade, opening one item, confirming and moving nine items to the Recycle Bin">

*The pictures show the real window with made-up drives and files.*

> **Status: v0.0.1 preview, not released yet.** Everything below works on Windows. There is
> no download on the releases page yet: see [Try it now](#try-it-now).

## How to use it

### 1. Pick the drives

Tick one or more drives and press **Scan**. To look at a single folder, use **Scan a folder
only**. Only names and sizes are read; file contents are never opened. USB and network
drives, and drives without a reliable Recycle Bin such as exFAT, are not scanned.

<img src="docs/images/drives-en.png" width="820" alt="The Drives page with drive C: and D: ticked">

### 2. Read the result by grade

The bar on top splits the space into three grades. Click a grade to show only its items.

| Grade | What it means | Can you pick it? |
|---|---|---|
| 🟩 **Safe** | Made again or downloaded again when needed: caches, temporary files, build output | Yes. The clearest cases are already ticked |
| 🟨 **Needs a look** | May still matter to you: games, AI models, old installers, large unknown folders | Only one by one. A lock means this app won't move it: the details say what to do instead |
| 🟥 **Don't touch** | Used by Windows or your apps, or personal keys and certificates | No, always locked |

<img src="docs/images/results-en.png" width="820" alt="The Results page: a bar split by grade and a list of items, largest first">

### 3. Click an item to learn more

The column on the right says what it is, why it has that grade and how to clean it up. If
another program should do the cleaning (Steam, Docker, Ollama, Hugging Face), it shows the
steps or a command to copy. WhereIsMyGB never runs that command itself. **What's inside**
shows the largest things in a folder.

<img src="docs/images/detail-en.png" width="820" alt="A downloaded AI model is selected; the right column explains what it is and how to clean it up">

### 4. Confirm, and it moves to the Recycle Bin

Press **Move to Recycle Bin** and check the list once more. Each item is checked again right
before it moves. If anything is unclear or has changed, it stays where it is.

<img src="docs/images/confirm-en.png" width="820" alt="The confirmation with the list of items and the space expected to be freed">

### 5. Undo, or empty the Recycle Bin

Changed your mind? Restore the items from the Windows Recycle Bin; **Cleanup history** lists
everything that was moved. **The space is only freed when you empty the Recycle Bin**, and
WhereIsMyGB never does that for you.

<img src="docs/images/moved-en.png" width="820" alt="The result page: nine items moved, none left behind">

## Optional: AI guesses for unknown items

Off by default. Turn it on in **Settings** to add an "AI guess" to items of 100 MB or more
that no rule explains. It only describes: it can never change a grade, tick anything or move
anything.

| Where it runs | What leaves your PC |
|---|---|
| **On this PC** (built-in, default) | Nothing about your files. The model is downloaded once from huggingface.co after you agree |
| **Claude** (your API key) | Masked folder information. You see exactly what is sent before the first request |
| **OpenAI-compatible server** | The same, to the server you enter (or nothing, if it runs on your own PC) |

<img src="docs/images/settings-en.png" width="640" alt="The AI settings: off, with the built-in AI chosen">

## What it recognises

- **Games:** Steam, Epic Games, Battle.net, Riot, EA, Ubisoft, GOG and Xbox, and how to remove a game properly
- **Developer files:** `node_modules`, `.venv`, build output, package caches
- **AI models:** Hugging Face and Ollama, model by model
- **Containers and virtual machines:** Docker and WSL disks
- **Windows and apps:** temporary files, browser and app caches, `Windows.old`, old installers
- **Korean certificates (NPKI, GPKI, EPKI):** always protected

Fixed [rules](src/whereismygb/rules/catalog) decide the grade, and the strictest answer wins.
Sizes take hard links, cloud-only files and the Recycle Bin limit into account.

## Safety promise

- **Recycle bin only.** The only destructive action on your files is moving items *you
  explicitly selected* to the recycle bin. If a location cannot guarantee a recycle (network
  drives, FAT/exFAT, `NukeOnDelete`, over-capacity, long paths, running as administrator), the tool
  refuses. It never empties the recycle bin and never deletes permanently.
- **Nothing leaves your PC by default.** No telemetry, no auto-update, no remote rules, and AI
  is off. If you turn AI on, the built-in AI downloads its model once from huggingface.co (after
  you agree) and then runs on your PC. A cloud AI you choose (bring your own key) receives masked
  folder information; you see exactly what is sent before the first request.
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

## Install

Requirements: Windows 10 22H2 or later, x64 (cleaning is Windows only; scanning and
reports also run on Linux and macOS).

### Try it now

Until the first release, run it from a copy of this repository (Python 3.12+ and
[uv](https://docs.astral.sh/uv/)):

```console
git clone https://github.com/ggreing/WhereIsMyGB.git
cd WhereIsMyGB
uv sync                        # or: py -3.13 -m uv sync
uv run whereismygb-gui         # the window
uv run whereismygb --help      # the command line
```

The built-in AI engine is only in the installer. Every push to `main` also builds an unsigned
test installer: open the latest run under
[Actions](https://github.com/ggreing/WhereIsMyGB/actions/workflows/ci.yml) and download
`installer-ci` (GitHub sign-in needed, kept for 7 days).

### Windows app (recommended)

1. Download `WhereIsMyGB-0.0.1-setup-x64.exe` from the
   [releases page](https://github.com/ggreing/WhereIsMyGB/releases) (*after release*).
2. Run it. **No administrator rights are needed**: it installs for your account only, into
   `%LOCALAPPDATA%\Programs\WhereIsMyGB`, and adds WhereIsMyGB to the Start menu.
   A desktop icon and the `whereismygb` command on your PATH are optional (both unticked).
3. WhereIsMyGB opens when setup finishes. Pick a drive and follow [How to use it](#how-to-use-it).

The previews are **not code-signed**. SmartScreen may show "Windows protected your PC":
verify the download (below), then click **More info** and **Run anyway**. Smart App
Control in enforced mode blocks unsigned programs; see the [FAQ](#faq).

**Uninstall:** Settings > Apps > Installed apps > WhereIsMyGB > Uninstall. This removes
the program only. Your scan data and cleaning history (`%LOCALAPPDATA%\WhereIsMyGB`) are kept;
delete that folder yourself if you no longer need it. Items that are already in the Recycle
Bin stay there. **Upgrade:** run the newer setup; it closes a running WhereIsMyGB first.

### Command line and Python package (advanced)

The installer also contains the command-line tool `whereismygb.exe` (tick "Add the whereismygb command
to PATH", or run it from the install folder). Without the installer:

**Python package** (Python 3.12+; *after release*):

```console
uv tool install whereismygb        # command line only; or: pipx install whereismygb
whereismygb --version
pip install "whereismygb[gui]"     # with the window (Qt/PySide6); start it with whereismygb-gui
```

The v0.0.x previews go to TestPyPI first, not to PyPI. Until a version is on PyPI, install
the wheel attached to its [GitHub release](https://github.com/ggreing/WhereIsMyGB/releases)
(dependencies still come from PyPI):

```console
uv tool install https://github.com/ggreing/WhereIsMyGB/releases/download/v0.0.1/whereismygb-0.0.1-py3-none-any.whl
```

**Command-line zip** (no Python needed; *after release*): download
`whereismygb-0.0.1-win-x64.zip`, verify it (below), unzip it to a folder of your choice and run
`.\whereismygb.exe` from a terminal in that folder. Keep `whereismygb.exe` next to its `_internal`
folder. This zip has no window and no Qt.

### Verify a download

Every release has a `SHA256SUMS` file and GitHub build provenance (an attestation that the
file was built by this repository's release workflow):

```console
# PowerShell: compare with the line for the file in SHA256SUMS
Get-FileHash .\WhereIsMyGB-0.0.1-setup-x64.exe -Algorithm SHA256
# Linux / macOS / Git Bash
sha256sum -c SHA256SUMS --ignore-missing
# GitHub CLI: checks the signature and that the file was built from this repository
gh attestation verify WhereIsMyGB-0.0.1-setup-x64.exe --repo ggreing/WhereIsMyGB
gh attestation verify whereismygb-0.0.1-win-x64.zip --repo ggreing/WhereIsMyGB
```

## Command line

Shown with `uv run whereismygb` in a copy of this repository (requires Python 3.12+ and
[uv](https://docs.astral.sh/uv/)); with the package or the exe installed, drop `uv run`.

```console
py -3.13 -m uv sync                 # installs whereismygb into .venv (elsewhere: uv sync)
uv run whereismygb scan                   # your profile by default, or: uv run whereismygb scan D:\work
uv run whereismygb report                 # what takes space, findings by rule with handles <scan>:<id>
uv run whereismygb report --plan          # one ranked plan: Recycle Bin groups + commands to run yourself
uv run whereismygb clean                  # preview only: groups g1, g2, ..., capacity, what is left out
uv run whereismygb clean --select 7f3a9c:42,7f3a9c:43 --execute   # move these to the Recycle Bin
uv run whereismygb history                # what was moved, where it is in the Recycle Bin
uv run whereismygb doctor                 # read-only check-up; --export diag.zip for a bug report
```

- `clean` without `--execute` never moves anything. `--execute` asks for a selection
  (`1-5,8`, `g2`, `-g2.3`, `safe`, `none`, `?`) and a confirmation; add `--yes` to skip
  the prompts (it then needs `--select` handles). REVIEW items can only be picked by handle.
- Commands such as `ollama rm` or `docker system prune` are only ever shown as text: whereismygb
  never runs them.
- Every command takes `--plain`; `report`, `clean`, `history` and `doctor` take
  `--lang en|ko` (or set `WHEREISMYGB_LANG`); `scan`, `report` and `doctor` can print `--json`.
  `WHEREISMYGB_HOME` moves whereismygb's own data (scan database, audit log) to another local folder.

## FAQ

**Windows SmartScreen says "Windows protected your PC".** The v0.0.x installer and exe
are not code-signed yet, so SmartScreen does not know them. If you verified the download (above),
click **More info** and then **Run anyway**. Signed builds are planned for v0.1.0.

**The installer or exe is blocked by Smart App Control.** In enforced mode, Smart App Control blocks
unsigned programs and there is no way to allow one. Use the Python package instead
(`uv tool install whereismygb` or `pipx install whereismygb`, or the release wheel
while a preview is on TestPyPI only); it runs on your own Python and works the same way.

**Why is the exe a folder and not a single file?** A one-file exe unpacks itself to
`%TEMP%` on every start, which is slow and often trips antivirus heuristics. The onedir
layout starts quickly and contains the licence texts of everything it bundles (see
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)). In the app it also keeps the Qt
libraries (LGPL-3.0) as separate files that you can replace.

**Where does WhereIsMyGB keep its data?** In `%LOCALAPPDATA%\WhereIsMyGB` (scan database,
audit log of every move), separate from the program folder
`%LOCALAPPDATA%\Programs\WhereIsMyGB`. Uninstalling removes only the program folder.
`WHEREISMYGB_HOME` moves the data to another local folder.

## Design documents

- [Design document (Korean)](docs/DESIGN.md)
- [Architecture Decision Records](docs/adr/README.md)

## Development quickstart

Requirements: Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```console
py -3.13 -m uv sync          # Windows; elsewhere: uv sync
uv run pytest
uv run whereismygb --version
uv run whereismygb doctor
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for linting, type checking and the rule review policy.

## License

[MIT](LICENSE) © 2026 ggreing
