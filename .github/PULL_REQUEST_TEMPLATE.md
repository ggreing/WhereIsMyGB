## Summary

<!-- What does this change and why? Link the issue and the DESIGN section / ADR it follows. -->

## Type of change

- [ ] Bug fix
- [ ] Feature
- [ ] Rule catalog change
- [ ] Documentation / ADR
- [ ] Build / CI / chores

## Checklist

- [ ] `uv run ruff check`, `uv run ruff format --check`, `uv run mypy` and `uv run pytest` pass locally
- [ ] Tests were added or updated
- [ ] `uv.lock` is updated if dependencies changed
- [ ] The PR title follows [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/)
- [ ] `CHANGELOG.md` (Unreleased) is updated for user-visible changes

## Safety (required for rule, scan, trash, session or llm changes)

- [ ] Nothing new can delete permanently; the only destructive action is moving user-selected items to the recycle bin
- [ ] The AI layer still cannot change selectability or risk
- [ ] No new network call happens without an explicit user action
- [ ] Rules include `references` or `verified_on`
- [ ] If this PR **relaxes** a risk level, enables `default_selected` or widens a match, it carries the `safety-classification-change` label and has two approvals
