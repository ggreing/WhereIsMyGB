r"""Load the built-in catalog and user rules (DESIGN §6.1 invariant 5, §6.3).

* Built-in rules: every ``*.yaml`` in the ``storage_advisor/rules/catalog`` package folder
  (shipped as package data). An invalid built-in file is a bug and raises.
* User rules: ``<data>\rules.d\*.yaml`` (``core.appdirs`` data folder). Each file is
  validated on its own; an invalid file is skipped as a whole and reported as a notice. A
  user rule may not reuse a built-in id. User rules take part in the same strictest-wins
  merge as built-in rules, so on a target a built-in rule also matches they can only make
  the verdict stricter.
* Loosening a built-in rule needs an explicit override (``overrides:`` with ``rule_id``).
  An override may change ``risk``, ``default_selected`` and ``enabled``; it can never touch
  a ``risk: never`` rule, and it cannot reach the structural and protected layers at all
  (they are code, not rules). ``default_selected: true`` still needs ``risk: safe``.

Parsing uses ``yaml.safe_load`` only; files larger than ``MAX_RULE_FILE_BYTES``, links and
reparse points are refused. Only rules for the running platform are returned.
"""

from __future__ import annotations

import dataclasses
import os
import stat
import sys
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

import yaml

from storage_advisor.core.models import FindingAction, Notice, Risk
from storage_advisor.rules.model import Override, Rule
from storage_advisor.rules.schema import RuleSchemaError, rule_problem, validate_document

__all__ = [
    "MAX_RULE_FILE_BYTES",
    "USER_RULES_DIR",
    "RuleSet",
    "current_platform",
    "load_builtin_rules",
    "load_rules",
    "load_user_rules",
]

MAX_RULE_FILE_BYTES = 256 * 1024
USER_RULES_DIR = "rules.d"


_PLATFORM_NAMES = {"win32": "windows", "darwin": "macos"}


def current_platform() -> str:
    """``windows``, ``macos`` or ``linux`` (the rule ``platforms`` values)."""
    return _PLATFORM_NAMES.get(sys.platform, "linux")


@dataclass(frozen=True, slots=True)
class RuleSet:
    """Rules after overrides (enabled and disabled), plus what loading had to report."""

    rules: tuple[Rule, ...]
    notices: tuple[Notice, ...] = ()
    user_files: tuple[str, ...] = ()
    """User rule files that were loaded (for ``doctor``)."""

    @property
    def by_id(self) -> dict[str, Rule]:
        return {r.id: r for r in self.rules}

    @property
    def enabled(self) -> tuple[Rule, ...]:
        return tuple(r for r in self.rules if r.enabled)


def _parse(text: str, where: str) -> object:
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise RuleSchemaError(where, f"not valid YAML: {exc}") from None


def load_builtin_rules() -> list[Rule]:
    """Every rule of the shipped catalog (all platforms), validated.

    Raises:
        RuleSchemaError: a catalog file is invalid or two files share a rule id.
    """
    catalog = resources.files("storage_advisor.rules").joinpath("catalog")
    rules: list[Rule] = []
    seen: dict[str, str] = {}
    entries = sorted(
        (e for e in catalog.iterdir() if e.name.endswith(".yaml")), key=lambda e: e.name
    )
    for entry in entries:
        doc = _parse(entry.read_text(encoding="utf-8"), entry.name)
        file_rules, _ = validate_document(doc, origin="builtin", where=entry.name)
        for r in file_rules:
            if r.id in seen:
                raise RuleSchemaError(entry.name, f"rule id {r.id} also defined in {seen[r.id]}")
            seen[r.id] = entry.name
        rules.extend(file_rules)
    return rules


def _read_user_file(path: Path) -> str:
    st = os.lstat(path)
    attrs = getattr(st, "st_file_attributes", 0)
    if stat.S_ISLNK(st.st_mode) or attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise RuleSchemaError(path.name, "links and reparse points are not read")
    if not stat.S_ISREG(st.st_mode):
        raise RuleSchemaError(path.name, "not a regular file")
    if st.st_size > MAX_RULE_FILE_BYTES:
        raise RuleSchemaError(path.name, f"larger than {MAX_RULE_FILE_BYTES} bytes")
    return path.read_text(encoding="utf-8")


def load_user_rules(
    data_dir: Path | None,
) -> tuple[list[Rule], list[Override], list[Notice], list[str]]:
    """Rules and overrides from ``<data_dir>/rules.d/*.yaml`` (sorted by name).

    Returns ``(rules, overrides, notices, loaded_file_names)``; never raises for a bad file.
    """
    if data_dir is None:
        return [], [], [], []
    folder = data_dir / USER_RULES_DIR
    try:
        st = os.lstat(folder)
    except OSError:
        return [], [], [], []
    attrs = getattr(st, "st_file_attributes", 0)
    if not stat.S_ISDIR(st.st_mode) or attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        msg = f"{folder} is not a plain folder; user rules were not loaded"
        return [], [], [Notice("user_rules_skipped", msg)], []
    rules: list[Rule] = []
    overrides: list[Override] = []
    notices: list[Notice] = []
    loaded: list[str] = []
    try:
        files = sorted(p for p in folder.iterdir() if p.suffix.casefold() == ".yaml")
    except OSError as exc:
        return [], [], [Notice("user_rules_skipped", f"cannot list {folder}: {exc}")], []
    for path in files:
        origin = f"user:{path.name}"
        try:
            doc = _parse(_read_user_file(path), path.name)
            warnings: list[str] = []
            file_rules, file_overrides = validate_document(
                doc, origin=origin, where=path.name, warnings=warnings
            )
        except (OSError, UnicodeDecodeError, RuleSchemaError) as exc:
            notices.append(Notice("user_rules_invalid", f"skipped user rule file {exc}"))
            continue
        notices.extend(Notice("user_rule_adjusted", w) for w in warnings)
        rules.extend(file_rules)
        overrides.extend(file_overrides)
        loaded.append(path.name)
    return rules, overrides, notices, loaded


def _apply_override(rule: Rule, ov: Override) -> tuple[Rule | None, str | None]:
    """Return (new rule, None) or (None, refusal reason)."""
    if rule.risk is Risk.NEVER:
        return None, "rules with risk 'never' cannot be overridden"
    risk = ov.risk if ov.risk is not None else rule.risk
    default_selected = (
        ov.default_selected if ov.default_selected is not None else rule.default_selected
    )
    if default_selected and risk is not Risk.SAFE:
        if ov.default_selected:
            return None, "default_selected needs risk 'safe'"
        default_selected = False  # tightening the risk drops the default selection
    enabled = ov.enabled if ov.enabled is not None else rule.enabled
    # Tightening to never makes the rule explain-only, as a never rule must be (the judge
    # treated it so already); then the result must pass the schema's cross-field checks.
    action = FindingAction.EXPLAIN_ONLY if risk is Risk.NEVER else rule.action
    new = dataclasses.replace(
        rule, risk=risk, default_selected=default_selected, enabled=enabled, action=action
    )
    problem = rule_problem(new)
    if problem is not None:
        return None, problem
    return new, None


def load_rules(
    data_dir: Path | None = None,
    *,
    platform: str | None = None,
    builtin: list[Rule] | None = None,
) -> RuleSet:
    """Built-in + user rules for ``platform`` (default: the running one), overrides applied.

    Raises:
        RuleSchemaError: the built-in catalog is invalid (never for user files).
    """
    platform = platform or current_platform()
    base = load_builtin_rules() if builtin is None else list(builtin)
    user_rules, overrides, notices, loaded = load_user_rules(data_dir)
    builtin_ids = {r.id for r in base}
    by_id: dict[str, Rule] = {r.id: r for r in base}
    for r in user_rules:
        if r.id in by_id:
            why = "built-in" if r.id in builtin_ids else "another user"
            notices.append(
                Notice(
                    "user_rule_duplicate",
                    f"user rule {r.id} ({r.origin}) ignored: the id belongs to a {why} rule; "
                    "use an override to change a built-in rule",
                )
            )
            continue
        by_id[r.id] = r
    for ov in overrides:
        target = by_id.get(ov.rule_id)
        if target is None or not target.is_builtin:
            notices.append(
                Notice(
                    "override_ignored",
                    f"override of {ov.rule_id} ({ov.origin}) ignored: no such built-in rule",
                )
            )
            continue
        new, reason = _apply_override(target, ov)
        if new is None:
            notices.append(
                Notice(
                    "override_refused", f"override of {ov.rule_id} ({ov.origin}) refused: {reason}"
                )
            )
            continue
        by_id[ov.rule_id] = new
    rules = tuple(r for r in by_id.values() if platform in r.platforms)
    return RuleSet(rules=rules, notices=tuple(notices), user_files=tuple(loaded))
