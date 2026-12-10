# Contributing

Thank you for your interest. The project is an unreleased **preview**: the source of truth is
[docs/DESIGN.md](docs/DESIGN.md) (Korean) and the [ADRs](docs/adr/README.md). Please read the
relevant section before opening a pull request that changes behaviour.

By participating you agree to the [Code of Conduct](CODE_OF_CONDUCT.md).

## Development setup

Requirements: Python 3.12 or newer and [uv](https://docs.astral.sh/uv/).

```console
uv sync                      # creates .venv and installs the dev dependency group
uv run whereismygb --version
```

On Windows, if `uv` is not on `PATH`, run it through the launcher: `py -3.13 -m uv sync`.

## Checks

Every pull request must pass the same checks as CI:

```console
uv run ruff check
uv run ruff format --check   # run `uv run ruff format` to fix
uv run mypy                  # strict mode on src/
uv run pytest
```

- Use `uv add` / `uv remove` to change dependencies, and commit the updated `uv.lock`.
  CI runs `uv sync --locked` and fails if the lock file is out of date.
- New code needs tests. The `trash/` module (the recycle-bin executor) requires
  **100% branch coverage** (DESIGN §7.5).
- Code that only makes sense on Windows must have a documented fallback on other platforms
  and must keep `mypy` passing on all of them.
- The service layer must not import Typer. Keep `cli/` thin.

## Commit messages

Use [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/), for example:

```
feat(scan): skip cloud placeholders before reparse checks
fix(trash): refuse SUBST drives that point to a local path
docs(adr): record the default local model decision
rule(dev): add Gradle build output rule
```

Common types: `feat`, `fix`, `docs`, `test`, `refactor`, `perf`, `build`, `ci`, `chore`, and
`rule` for catalog changes. Mark breaking changes with `!` or a `BREAKING CHANGE:` footer.
For user-visible changes, also update the Unreleased section of `CHANGELOG.md` by hand.

## Rule pull requests (DESIGN §6.3)

Cleanup rules decide what users may move to the recycle bin, so they are reviewed like security
changes.

- Every rule must include `references` (official documentation or source code) **or**
  `verified_on` (the OS and app version where you checked the path).
- Rules are declarative YAML only: no code, no shell, no arbitrary regular expressions.
  `native_cleanup` is a text hint from an allow-list and is never executed.
- `default_selected: true` is only allowed for `risk: safe`.
- **Any change that relaxes a risk level** (for example `review` to `likely_safe`), enables
  `default_selected`, or widens a match must carry the `safety-classification-change` label
  and needs **approval from two reviewers**.
- Do not import BleachBit CleanerML (GPLv3). Do not use winapp2.ini until its license is
  confirmed. When porting from Kudu (MIT), keep its NOTICE.
- Rules for Korean apps (KakaoTalk, Whale, security plug-ins) start as `review` and disabled
  until verified on a real Korean Windows installation.

## Reporting dangerous suggestions

If the tool suggests removing something that must not be removed, **do not open a public issue**
when it could hurt other users: follow [SECURITY.md](SECURITY.md). For low-impact cases, use
the "Dangerous suggestion" issue form.
