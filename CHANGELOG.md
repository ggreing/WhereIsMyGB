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
