# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html)
(0.x: minor versions may contain breaking changes).

## [Unreleased]

### Added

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
