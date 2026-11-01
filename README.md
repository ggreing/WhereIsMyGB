**English** | [한국어](README.ko.md) | [日本語](README.ja.md)

# Storage Advisor (working title)

> **Status: pre-alpha, design phase.** Nothing here cleans anything yet. The CLI only has
> `--version` and a placeholder `doctor` command. Do not use it on real data.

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
- OneDrive and other sync folders get extra warnings, because deletions there sync to every
  device.

## Design

- [Design document (Korean)](docs/DESIGN.md)
- [Architecture Decision Records](docs/adr/README.md)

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
