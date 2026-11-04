**English** | [한국어](README.ko.md) | [日本語](README.ja.md)

# Storage Advisor (working title)

> **Status: pre-release (v0.1 in development).** Scanning, rule-based findings, the
> execution plan, recycle-bin-only cleaning, history and `doctor` work on Windows. There
> is no PyPI package or signed executable yet: install from source as shown below, and
> read the preview of every `clean` before you add `--execute`.

Storage Advisor is a Windows-first, open-source command-line tool that scans your local disk and
goes beyond "what is big" to explain **"can I remove this, and why?"**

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

## Usage (pre-release, from source)

Requirements: Windows 10 22H2 or later (cleaning is Windows only; scanning and reports also
run on Linux and macOS), Python 3.12+ and [uv](https://docs.astral.sh/uv/). There is no
PyPI release yet. In a copy of this repository:

```console
py -3.13 -m uv sync                 # installs stadv into .venv (elsewhere: uv sync)
uv run stadv scan                   # your profile by default, or: uv run stadv scan D:\work
uv run stadv report                 # what takes space, findings by rule with handles <scan>:<id>
uv run stadv report --plan          # one ranked plan: Recycle Bin groups + commands to run yourself
uv run stadv clean                  # preview only: groups g1, g2, ..., capacity, what is left out
uv run stadv clean --select 7f3a9c:42,7f3a9c:43 --execute   # move these to the Recycle Bin
uv run stadv history                # what was moved, where it is in the Recycle Bin
uv run stadv doctor                 # read-only check-up; --export diag.zip for a bug report
```

- `clean` without `--execute` never moves anything. `--execute` asks for a selection
  (`1-5,8`, `g2`, `-g2.3`, `safe`, `none`, `?`) and a confirmation; add `--yes` to skip
  the prompts (it then needs `--select` handles). REVIEW items can only be picked by handle.
- Commands such as `ollama rm` or `docker system prune` are only ever shown as text: stadv
  never runs them.
- Every command takes `--plain`; `report`, `clean`, `history` and `doctor` take
  `--lang en|ko` (or set `STADV_LANG`); `scan`, `report` and `doctor` can print `--json`.
  `STADV_HOME` moves stadv's own data (scan database, audit log) to another local folder.

## Development quickstart

Requirements: Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```console
py -3.13 -m uv sync          # Windows; elsewhere: uv sync
uv run pytest
uv run stadv --version
uv run stadv doctor
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for linting, type checking and the rule review policy.

## License

[MIT](LICENSE) © 2026 ggreing
