# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html)
(0.x: minor versions may contain breaking changes).

## [Unreleased]

## [0.0.1] - 2026-11-06

First public **preview** (unsigned; DESIGN §12). It contains the whole v0.1 feature set for
Windows x64: metadata-only scanning, the rule layer with catalog v1, the size report and
the execution plan (`report --plan`), recycle-bin-only cleaning (`clean`), `history` and
a read-only `doctor`. There is no local AI yet (planned for v0.2). Scanning and reports
also run on Linux and macOS; `clean` is Windows only.

Distribution: an unsigned Windows installer (`StorageAdvisor-0.0.1-setup-x64.exe`:
per-user, no administrator rights, opens the desktop window), a Python package
(`storage-advisor`, command `stadv`; this preview goes to TestPyPI first) and an unsigned
command-line exe (`stadv-0.0.1-win-x64.zip`, PyInstaller onedir), with `SHA256SUMS` and
GitHub build provenance. SmartScreen may warn about the installer and the exe, and Smart
App Control in enforced mode blocks them; see the README FAQ.

### Added

- Whole-drive scans and the space view engine (ADR-0011; the new window screens follow
  separately, the current window is unchanged): a list of the fixed local drives
  (NTFS/ReFS; other file systems, SUBST aliases and unreadable drives are shown with the
  reason they are not scanned; a drive that does not answer within 5 seconds is reported
  instead of freezing the list), drive-root scans through the usual checks (Storage
  Advisor's own folder, OneDrive folders and other users' profiles are skipped; folders
  that cannot be read count as errors and the scan still completes), and a "where did my
  space go" view: the biggest folders and files of one or more drives, largest first,
  each with a plain-language explanation and one of three grades, Safe, Needs a look or
  Don't touch. The grade only labels the rule verdict: what can be moved and what is
  checked for you are exactly the `stadv clean` plan. Each item also says what kind of
  thing it is ("Needs a look · Game (Steam)", "Don't touch · Windows", unknown for
  what no rule explains). Games installed by a launcher are always shown as Needs a look,
  also inside Program Files, and are never moved or checked for you. The view lists
  everything of 100 MiB or more: rule items, protected and system areas, folders and
  files no rule explains (at most 500 of each per drive; the rest is counted and
  reported, never silently dropped). Nested items are counted once in every total, also
  when a folder scan lies inside a drive scan. A drill-down shows the biggest folders and
  files inside a folder without walking the whole folder. Checked items from several
  drives move in one go, each through the same checks as `stadv clean --select ...
  --execute`; when a batch is stopped (permanent-delete alarm, time-out, the history file
  cannot be written) nothing else moves, and the results so far are kept if the run is
  interrupted.
- Explanations for big things that are never moved: the Windows folder, installed
  programs, ProgramData, the installer cache, the virtual-memory and hibernation files
  (text-only guidance: Disk Cleanup, Settings > Storage, `powercfg /h off` in an
  administrator terminal; Storage Advisor never runs a command), virtual disks, Outlook
  data, keys and wallets.
- Rule catalog `games.yaml`: games installed by Steam (every library), Epic Games,
  Battle.net, Riot Games, the EA app, Ubisoft Connect, GOG and the Xbox app are shown one
  by one with how to uninstall them in their launcher (never moved). Steam shader cache
  and unfinished downloads and the NVIDIA/AMD shader caches are included but disabled
  until verified on a real machine. Rule format: `unit: child_dirs` now works with
  `project_artifact` matches (a `never` rule still protects the whole folder; with
  `cachedir_tag` it is refused in the built-in catalog and, as before, ignored with a
  notice in your own rule files, so no rule of such a file is lost), and a new
  `marker_dir` match recognises an install by a marker such as `.egstore` (explain-only
  rules only). Overrides in your rule files are checked like rules: tightening to
  `never` makes a rule explain-only, and an override that would break a rule is refused.
  When a folder of such a rule is moved, its project's last use is re-checked on the
  same project folder the scan looked at. Folders directly at the top of a drive
  (`D:\Games`) are never offered for moving: the Recycle Bin executor always refused
  them, and the plan now says so up front (`drive_root_child`).
- Windows installer (ADR-0010): `StorageAdvisor-0.0.1-setup-x64.exe` (Inno Setup 6)
  installs Storage Advisor for the current user into
  `%LOCALAPPDATA%\Programs\Storage Advisor` without administrator rights, adds a Start
  menu entry (a desktop icon and adding the `stadv` command to the user PATH are optional
  tasks), and opens the window when it finishes. English, Korean and Japanese setup
  languages. Before installing, the wizard shows a welcome page, the licence (MIT text
  plus a summary of the bundled third-party components and their licences) and an
  information page: what the app does and never does, privacy (no network, telemetry or
  auto-update), permissions, what is installed where, registry use, the data folder,
  uninstalling and requirements. Uninstalling (Settings > Apps) removes the program files only and keeps your
  data in `%LOCALAPPDATA%\stadv`. It removes only its own entry from your PATH; when that
  was the only entry, the now empty user `Path` value is deleted instead of being left
  behind. Upgrades close a running Storage Advisor first. While Storage Advisor is moving
  items to the Recycle Bin, Setup and the uninstaller wait: when they start they say so
  and let you retry (OK) or quit (Cancel), and Setup checks again on the "Preparing to
  Install" page and stops with "let it finish, then run Setup again" before any program
  file is replaced or removed. The
  install folder holds the windowed `StorageAdvisor.exe` and the console `stadv.exe`
  side by side (`stadv.exe` never loads Qt); Qt is trimmed to QtCore, QtGui and QtWidgets
  and kept as separate, replaceable DLLs (LGPL-3.0). New app icon (drawn by
  `packaging/icon/make_icon.py`), also used as the window icon. Build:
  `packaging/build_installer.py` (PyInstaller `storage-advisor.spec`, bundle checks in
  `check_exe.py`, a headless `StorageAdvisor.exe --smoke` start, ISCC); CI compiles the
  installer on every push and the release workflow attaches it, with `SHA256SUMS` and
  build provenance, to the draft release.
- Desktop window (preview, ADR-0010): installed by the Windows installer above, or
  `pip install "storage-advisor[gui]"` and run `stadv-gui` (or `stadv gui`). Pick a
  suggested folder (Downloads, your dev folders, your whole profile without OneDrive;
  cloud sync folders are never offered or scanned) or choose one, watch the scan with
  live counts and a Cancel button, then review a plain-language summary ("3.4 GB can be
  cleaned: 12 safe, 4 to review") and a checklist grouped like `stadv clean`: SAFE items
  are checked for you, REVIEW items only when you check them yourself, and items that are
  left out, protected or not selectable are shown greyed out with the reason and cannot
  be checked. Commands such as `docker system prune` are shown with a Copy button and
  never run. Moving asks for confirmation (count, the size the Recycle Bin receives and,
  labelled separately, the space expected to be freed, which is the same figure as the
  "Selected" total; the Recycle Bin of each drive, "you can restore them from the Recycle
  Bin", the Storage Sense auto-empty warning; Cancel is the default) and then goes through
  exactly the same checks as `stadv clean --select ... --execute`, planned against exactly
  the scan and items you confirmed (anything else is reported as not included, with the
  reason); items changed since the scan are skipped. While items are moving, closing the
  window is refused, and so is a Windows sign-out or shutdown: Windows lists Storage
  Advisor on its sign-out/shutdown screen with the reason "Storage Advisor is moving items
  to the Recycle Bin". If you choose to sign out or shut down anyway, the history marks
  the item in progress as interrupted. Setup and the uninstaller do not run during a move
  either (see the installer above). A scan that fails after you pressed
  Cancel reports its error instead of "cancelled". When
  Storage Advisor runs as administrator the window says so and the move button is
  disabled. Also a history page and a diagnostics and about page. English and Korean
  (Windows display language by default, `--lang`), light and dark mode, high-DPI. Qt is
  used through PySide6-Essentials 6.12.0 under the LGPL-3.0 (see
  `THIRD_PARTY_NOTICES.md`); the plain `storage-advisor` package and the `stadv` command
  stay CLI-only and never load Qt.
- Internal: the `clean` orchestration and the execution plan moved into a UI-neutral
  `storage_advisor.session` package that the CLI and the window share; the CLI's output
  and exit codes are unchanged.
- Release packaging: project URLs in the package metadata; a PyInstaller onedir build
  (`packaging/pyinstaller/stadv.spec`, no UPX, console, version resource, default
  manifest with `longPathAware`, which `packaging/check_exe.py` verifies on the built exe
  together with `asInvoker`, the bundled rule catalog and the licence texts); smoke-test,
  zip, `SHA256SUMS` and release-notes helpers in `packaging/`; a tag-triggered release
  workflow (wheel + sdist, exe, checksums, build provenance, Trusted Publishing to
  TestPyPI/PyPI, draft GitHub Release); `THIRD_PARTY_NOTICES.md`; `docs/RELEASING.md`.
- In the frozen exe, the folder that holds `stadv.exe` is protected like stadv's other
  install folders, so a scan of e.g. Downloads never offers stadv itself.
- Project skeleton: `src/storage_advisor` package layout (DESIGN §3.2), `stadv` CLI with
  `--version` and a placeholder `doctor` command (Python, platform, elevation, LongPathsEnabled).
- Tooling: uv + hatchling, ruff, mypy (strict), pytest; CI on Windows, Linux and macOS
  with Python 3.12, 3.13 and 3.14.
- Repository hygiene: README (en/ko/ja), CONTRIBUTING, SECURITY, Code of Conduct
  (Contributor Covenant 3.0), issue forms and pull request template.
- M1 scanning (metadata only, DESIGN §4): pre-flight probes (volume, file system, cluster
  size, media via `IOCTL_STORAGE_QUERY_PROPERTY` without admin, SUBST/UNC/remote detection),
  a strategy router (SSD: 4-8 threads, HDD/unknown: sequential, remote: refused) and a
  `scandir` scanner that never opens file contents, never follows reparse points and never
  opens cloud placeholders. Cloud-only files count as 0 bytes locally and are reported
  separately; compressed, sparse, WOF and dedup files use `GetCompressedFileSizeW` (no
  other reparse tag is ever opened). Network, mapped-drive and device roots are refused
  before any file system call. Cloud sync folders such as OneDrive are not descended by
  default (`--include-sync-roots` opts in, ADR-0009); `--workers` is capped at 8 (2 on
  HDD/unknown media). Names that are not valid Unicode and sibling names that collide
  after case folding no longer abort a scan.
- Path identity in `core/paths.py` (`canonical`, `path_key`, segment-wise comparison,
  long-path and 8.3 handling).
- `scan.db` (schema v1 from DESIGN §5.3, WAL) with a single writer thread, bottom-up
  aggregation, `CLOUD_DESCENDANT` propagation, retention of one scan per overlapping root
  and cleanup of stale running/aborted scans; a non-blocking data-folder lock.
- Self-owned data folders (`%LOCALAPPDATA%\stadv`, or `STADV_HOME\stadv-data` with an
  ownership marker); unsafe override roots are refused.
- `stadv scan [PATH] [--workers N] [--gentle] [--plain] [--json]`: scans the user profile
  by default, prints a pre-flight block, live progress (off with `--plain`, `--json` or a
  non-TTY) and a summary (entries, folders, files, allocated vs. logical size, cloud-only
  size, folders not scanned, elapsed, entries/s, scan.db size). Exit status 0, or 4 when
  some folders could not be listed (denied or partial). `--gentle` is accepted but has no
  effect yet.
- `stadv report [PATH] [--top N] [--scan UID] [--plain] [--json]`: size view of the latest
  scan with the largest folders up to three levels down as a non-overlapping list, the
  largest files, cloud-only size, folders that were not scanned and the disk space stadv
  itself uses. File names are shown as plain text with control characters replaced.
- Tests: a golden fixture tree (node_modules-like tree, `.venv`, Korean names, junction
  loop, path over 260 characters, hidden/system files, hard-link pair) scanned end to end.
- M2 rule layer (DESIGN §6, decisions in §6.6): every scan now ends with a judging phase
  that stores exactly one verdict per target in `scan.db` before the scan is marked
  completed. Layers: structural roots (drive roots, `C:\Users`, every profile, known
  folders via `SHGetKnownFolderPath` including Known Folder Move, sync-root tops, the
  AppData folders and all their parents), the protected list (system folders,
  credentials, NPKI certificates anywhere, password-manager and wallet data, virtual disks
  and Outlook data files, which also make every parent folder non-selectable, stadv's own
  folders), then declarative YAML rules where the strictest match wins, then large
  folders no rule explains (1 GiB and up, `review`). Items in cloud sync folders are
  demoted to `review`; cloud placeholders, links and folders that could not be listed
  completely are never selectable.
- Built-in rule catalog v1 (47 Windows rules, 45 enabled): user temp files (older than
  48 hours), Python/pytest/mypy/Ruff caches, pip/npm/Cargo/Go caches, Chrome/Edge/Firefox,
  Discord/Slack/Teams caches, crash dumps, node_modules (with lock file, idle 90 days,
  50 MB+; never inside an app's `resources\app`), `.venv` (REVIEW without a lock file),
  Rust/.NET/Gradle/Maven/Unity/Unreal build output, uv cache, any folder with a valid
  `CACHEDIR.TAG`, Hugging Face models and datasets one by one, old installers in
  Downloads, Maven repository, Android emulators, Yarn Berry cache. System areas that need
  administrator rights (Windows Temp, Windows Update, Delivery Optimization, error reports,
  Windows.old) and caches best cleaned by their own tool (pnpm, NuGet, Go modules, Conda,
  Ollama, Docker) are shown as guidance with the command to run yourself; stadv never
  runs commands. KakaoTalk and Naver Whale rules ship disabled until verified.
- Rule files are YAML (`yaml.safe_load` only) with strict validation: unknown keys,
  regular expressions, shell text and inconsistent risk/selection settings are rejected.
  Your own rules go in `<data folder>\rules.d\*.yaml`; they can only make verdicts
  stricter unless an explicit override names a built-in rule (rules marked `never`, the
  structural roots and the protected list can never be loosened). Path templates resolve
  known folders through the shell API and TEMP from your user environment; a template
  that points somewhere unsafe (for example TEMP set to `C:\` or to your profile)
  disables the rules using it for that run and is reported.
- `stadv scan` prints a Findings block (items and reclaimable size per risk, size
  selected by default, protected items, rule notices); `--json` includes it.
- `stadv report` lists the findings grouped by rule with handles `<scan>:<id>`, text
  labels SAFE / LIKELY SAFE / REVIEW / PROTECTED, rule names and restore notes in English
  or Korean (`--lang en|ko`, `STADV_LANG`, or the Windows display language), commands to
  run yourself as text, and rule notices. `--risk safe,likely_safe,review,never` (or
  `all`) filters the list; protected and structural items are hidden by default.
  `--json` includes everything.
- Safety hardening of the rule layer (M2 review): a profile reached through a junction
  (e.g. `C:\Users` linked to another drive) keeps every protection, and if the profile
  cannot be matched with the scanned paths only protected items are shown; sync-client
  markers in folders above the scanned folder (Syncthing, Dropbox, Google Drive, Synology,
  Nextcloud, Resilio) mark the whole scan as synced; your own rules can no longer loosen a
  built-in verdict through the generic cache-tag rule or by wrapping a folder the catalog
  only explains; `never` rules also cover a scan started inside them; TEMP is refused when
  it points into your documents or other user folders or uses a short (8.3) name, and a
  TEMP outside its usual place is REVIEW only; the folders stadv runs from (its Python
  environment and package) are protected. The Internet cache rule now only covers the
  browser cache (Outlook attachments and Word recovery files in INetCache are
  protected) and needs 7 days of age; crash dumps need 7 days and are not selected by
  default; editor extension `node_modules` (VS Code, Cursor) are never offered; generic
  CACHEDIR.TAG folders can only be selected one by one. More protected files and folders:
  `.avhd`, `.qcow2`, `.opvault`, `.psafe3`, `.enpassdb`, `.ppk`, `.pem`, `.key`, GPKI and
  EPKI. Key files (`.pem`, `.key`, `.ppk`) shipped inside package trees (node_modules,
  site-packages, virtual environments, Cargo/Go/Gradle/Maven caches, vendor folders) stay
  protected themselves but no longer block the folder around them.
- Dependency: PyYAML. The scan database format version is now 4 (verdict rows are fully
  immutable and two more consistency checks); older databases are rebuilt by the next
  scan.
- M3 recycle-bin executor (DESIGN §7, decisions in §7.6; Windows only): `stadv clean`
  moves selected findings to the Recycle Bin and never deletes anything itself. Each
  item is re-checked right before it moves: the scan must be the current one and at most
  24 hours old; the item must still be the same file or folder (path and file ID
  recorded by the scan), must not be or sit under a link, must not be a drive root, a
  profile, a known folder or protected, must not contain protected items, links or
  junctions of any kind, cloud-only files, `.git` or paths of 260 characters or more,
  and its rule conditions (age, project idle time, files in use for `%TEMP%`) are checked
  again. Items changed since the scan are confirmed again, or skipped with `--yes`. The
  volume must be a plain local NTFS/ReFS drive (no SUBST, folder mount or network drive)
  whose Recycle Bin is enabled, not set to delete immediately and large enough for the
  whole batch, so Windows never pushes older items out. One shell operation per item
  runs on its own thread with a progress sink that cancels anything that would not go to
  the Recycle Bin; if a permanent delete is ever detected, the rest of the batch is
  stopped. `clean` refuses to run as administrator.
- `stadv clean`: preview by default (groups by rule with SAFE / LIKELY SAFE / REVIEW
  labels, exclusive and shared size, paths, a Recycle Bin capacity line and the items
  left out with the reason, e.g. "application running: msedge.exe x3"); `--execute`
  asks for a selection (`1-5,8`, `g2`, `-g2.3`, `safe`, `none`, `?`) and a confirmation
  that lists rule ids and names (typing `yes` above 10 GB or 1,000 items);
  `--select <handles> --execute --yes` runs without prompts. Bulk selection only takes
  SAFE / LIKELY SAFE rule items; REVIEW items need their handle. Also `--risk`, `--rule`,
  `--category`, `--exclude`, `--max-bytes`, `--max-items`, `--allow-sync-root`,
  `--lang`. Exit status 0 done, 3 refused, 4 some items not moved, 1 alarm or error.
- `stadv history`: every item `clean` handled, its original path, its Recycle Bin item
  and whether that item is still there, plus the Storage Sense Recycle Bin setting.
- Every executed item is written to `audit.jsonl` in the data folder before and after it
  moves (path, file ID, size, rules, risk, scan, Recycle Bin item, outcome).
- Scans now record the file ID of every item that can be cleaned.
- M3 safety review fixes: the item's identity is checked once more right before the shell call (and the shell gets exactly the path checked there); the 260 limit counts UTF-16 units, so names with emoji are measured correctly; Ctrl+C or an error during a move is recorded (`interrupted`, with what was observed) and `history` shows items whose outcome was never written as "interrupted - check the Recycle Bin"; a shell call that hangs for 10 minutes stops the batch (`timeout`) and releases the lock; a folder an app recreates right after it was recycled is no longer reported as refused; removing items from the selection (`-g2`, `-1-5`, `-safe`) now also removes REVIEW items; an unusable `--exclude` handle stops the run (exit 2); `history` only checks real Recycle Bin item paths and skips damaged audit lines; the scan age, current-scan check and running applications are re-checked for every item during the run; `%TEMP%` items that are too new or in use are reported as skipped; Recycle Bin registry values of the wrong type refuse the volume; the `RecycleBinSize` policy uses the stricter of the user and machine values.
- `clean` warns when Storage Sense will empty the Recycle Bin ("items stay recoverable for about N day(s)"), honouring the machine policy over your own setting.
- `stadv report --plan` (DESIGN §10.3): one table that ranks what `clean` can move to the
  Recycle Bin (the same groups `g1`, `g2`, ... as `clean`, with risk labels and how many
  items are selected by default) together with the commands stadv only shows as text
  (`ollama rm`, `docker system prune` + vhdx compact, `pnpm store prune`, ...), by the
  space they would free. Groups you can take in bulk and commands come first; REVIEW
  items are flagged "pick by handle" with their handles. Below the table: how much the
  Recycle Bin holds now (empty it in Explorer to get that space back at once), how many
  items fit under the Recycle Bin limit and how many would exceed it, the Storage Sense
  warning (items stay recoverable for about N days), a warning when the scan is older
  than the 24 hours `clean` accepts, and the items left out with the reason: application
  running, path too long, sync folder (needs `--allow-sync-root`), administrator
  required (use Disk Cleanup). `--json` and `--lang en|ko` are supported; nothing is
  ever run.
- `stadv doctor` is now a real read-only check-up (it replaces the placeholder): OS
  build, Python/stadv version and whether it runs as a frozen exe, elevation (with the
  `runas /trustlevel:0x20000` hint), LongPathsEnabled, the VC++ runtime, CPU instruction
  sets (AVX/AVX2/AVX-512, for the local engine planned for v0.2), the Recycle Bin
  policies and, for the system drive and every drive you scanned (or `--volume X:`),
  MaxCapacity, NukeOnDelete and the current usage, Storage Sense and its retention, sync
  folders (names only; never opened), TEMP/TMP of your user environment against the
  process, rule templates (resolved roots and rules disabled for this run), your rules in
  `rules.d` (count, ids, errors), the data folders and their ownership marker, the lock,
  `scan.db` (size, version) and the last scan per folder, and "local AI: not available
  in v0.1". Each check is OK / WARN / FAIL / INFO with a one-line hint; the exit status
  is 1 when any check FAILs. `--json`, `--plain`, `--lang en|ko`. Other drive letters
  are never enumerated.
- `stadv doctor --export PATH` writes a diagnostics bundle (`.json`, or `.zip` with
  `doctor.json` and `scan_summary.json`) to attach to a bug report: the checks plus a
  summary of each scan (root, counts, sizes, findings per risk; no file or folder names).
  Your user name, profile path, SIDs and computer name are replaced with `<USER>`,
  `<USERPROFILE>`, `<SID>` and `<HOST>`. It refuses to write directly into your profile,
  a well-known folder (Desktop, Documents, ...) or a drive root, and anywhere on a network
  path or inside a cloud sync folder.

[Unreleased]: https://github.com/ggreing/storage-advisor/compare/v0.0.1...HEAD
[0.0.1]: https://github.com/ggreing/storage-advisor/releases/tag/v0.0.1
