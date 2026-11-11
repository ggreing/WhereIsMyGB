"""Strict validation of rule documents (DESIGN §6.3). Pure: input is ``yaml.safe_load`` output.

Every key is checked; unknown keys are errors, as are wrong types, values outside the
enums and inconsistent combinations. Rules are declarative only: there is no field that
can hold code, shell text or a regular expression (patterns accept ``*``/``?`` globs,
``native_cleanup`` is an allowlist id).

Consistency rules enforced here (beyond plain types):

* ``default_selected: true`` only with ``risk: safe``;
* ``risk: never`` requires ``action: explain_only`` and no default selection;
* ``action: native_command`` requires ``native_cleanup``;
* ``target: file`` if and only if ``match.kind: file_pattern``; ``path`` rules target ``dir``
  or ``contents``; ``project_artifact`` / ``cachedir_tag`` / ``marker_dir`` rules target
  ``dir``; ``unit: child_dirs`` only with ``target: dir`` and a ``path`` or
  ``project_artifact`` match;
* ``marker_dir`` needs literal ``contains_any`` names and an advisory action
  (``explain_only`` / ``native_command``) below ``never`` (ADR-0011);
* a ``${env:...}`` pattern requires ``match.contains_any`` (rule 4: a relocated root must
  show a structural marker);
* ``references`` or ``verified_on`` must be non-empty;
* built-in rules need ``name`` and ``regeneration_note`` in both ``en`` and ``ko``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from storage_advisor.core.models import FindingAction, Risk
from storage_advisor.rules.model import (
    Category,
    Conditions,
    HardlinkRole,
    Localized,
    Match,
    MatchKind,
    Override,
    Rule,
    Target,
    Unit,
)
from storage_advisor.rules.native import NATIVE_COMMANDS
from storage_advisor.rules.templates import PatternError, parse_pattern

__all__ = ["SCHEMA_VERSION", "RuleSchemaError", "rule_problem", "validate_document"]

SCHEMA_VERSION = 1

_RULE_KEYS = frozenset(
    {
        "id",
        "name",
        "category",
        "platforms",
        "risk",
        "default_selected",
        "target",
        "unit",
        "requires_admin",
        "requires_closed",
        "hardlink_role",
        "match",
        "conditions",
        "regenerates",
        "regeneration_note",
        "native_cleanup",
        "action",
        "llm_hint",
        "references",
        "added_in",
        "verified_on",
        "enabled",
    }
)
_REQUIRED_RULE_KEYS = frozenset(
    {"id", "name", "category", "platforms", "risk", "target", "match", "action", "added_in"}
)
_MATCH_KEYS: dict[MatchKind, frozenset[str]] = {
    MatchKind.PATH: frozenset({"kind", "paths", "contains_any"}),
    MatchKind.PROJECT_ARTIFACT: frozenset(
        {
            "kind",
            "dir_name",
            "markers_any",
            "contains_any",
            "confidence_boost_if",
            "outermost_only",
            "exclude_ancestors",
        }
    ),
    MatchKind.FILE_PATTERN: frozenset({"kind", "in", "names"}),
    MatchKind.CACHEDIR_TAG: frozenset({"kind", "dir_name", "markers_any", "exclude_ancestors"}),
    MatchKind.MARKER_DIR: frozenset({"kind", "contains_any", "exclude_ancestors"}),
}
_CONDITION_KEYS = frozenset({"project_idle_days", "min_size_mb", "min_age_hours"})
_OVERRIDE_KEYS = frozenset({"rule_id", "risk", "default_selected", "enabled"})
_PLATFORMS = frozenset({"windows", "macos", "linux"})

_ID = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+$")
_VERSION = re.compile(r"^\d+\.\d+\.\d+$")
_EXE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}\.exe$")
_URL = re.compile(r"^https://[^\s<>\"'`]{4,300}$")
_NAME_LITERAL = re.compile(r"^[A-Za-z0-9._+@~#$ -]{1,128}$")
_EXT = re.compile(r"^[a-z0-9]{1,16}$")
_MAX_TEXT = 300


class RuleSchemaError(ValueError):
    """A rule document is invalid. ``where`` names the offending field."""

    def __init__(self, where: str, message: str) -> None:
        super().__init__(f"{where}: {message}")
        self.where = where


# --- primitive checks --------------------------------------------------------------------------


def _text(value: object, where: str, *, max_len: int = _MAX_TEXT) -> str:
    if not isinstance(value, str) or not value.strip():
        raise RuleSchemaError(where, "must be a non-empty string")
    if len(value) > max_len:
        raise RuleSchemaError(where, f"longer than {max_len} characters")
    if any(ord(c) < 32 or 0x7F <= ord(c) < 0xA0 for c in value):
        raise RuleSchemaError(where, "control characters are not allowed")
    return value.strip()


def _bool(value: object, where: str) -> bool:
    if not isinstance(value, bool):
        raise RuleSchemaError(where, "must be true or false")
    return value


def _int(value: object, where: str, *, lo: int = 0, hi: int = 1_000_000) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not lo <= value <= hi:
        raise RuleSchemaError(where, f"must be an integer between {lo} and {hi}")
    return value


def _list(value: object, where: str, *, max_items: int = 64) -> list[object]:
    if not isinstance(value, list):
        raise RuleSchemaError(where, "must be a list")
    if len(value) > max_items:
        raise RuleSchemaError(where, f"more than {max_items} items")
    return value


def _mapping(value: object, where: str) -> Mapping[str, Any]:
    if not isinstance(value, dict) or not all(isinstance(k, str) for k in value):
        raise RuleSchemaError(where, "must be a mapping with string keys")
    return value


def _only_keys(value: Mapping[str, Any], allowed: frozenset[str], where: str) -> None:
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise RuleSchemaError(where, f"unknown key(s): {', '.join(unknown)}")


def _enum[E](cls: type[E], value: object, where: str) -> E:
    try:
        return cls(value)  # type: ignore[call-arg]
    except (ValueError, TypeError):
        allowed = ", ".join(str(m.value) for m in cls)  # type: ignore[attr-defined]
        raise RuleSchemaError(where, f"must be one of: {allowed}") from None


def _localized(value: object, where: str, *, need_ko: bool) -> Localized:
    m = _mapping(value, where)
    _only_keys(m, frozenset({"en", "ko"}), where)
    if "en" not in m:
        raise RuleSchemaError(where, "needs an 'en' text")
    if need_ko and "ko" not in m:
        raise RuleSchemaError(where, "built-in rules need a 'ko' text")
    ko = _text(m["ko"], f"{where}.ko") if "ko" in m else None
    return Localized(_text(m["en"], f"{where}.en"), ko)


def _strings(value: object, where: str, check: re.Pattern[str] | None = None) -> tuple[str, ...]:
    out: list[str] = []
    for i, item in enumerate(_list(value, where)):
        text = _text(item, f"{where}[{i}]")
        if check is not None and not check.match(text):
            raise RuleSchemaError(f"{where}[{i}]", f"invalid value {text!r}")
        out.append(text)
    if len(set(out)) != len(out):
        raise RuleSchemaError(where, "duplicate items")
    return tuple(out)


def _marker(text: str, where: str) -> str:
    """Marker names: a literal file/folder name or ``*.<ext>`` (ASCII only, so SQLite's
    ``lower()`` folds them like ``core.paths``)."""
    if not text.isascii():
        raise RuleSchemaError(where, "marker names must be ASCII")
    if text.startswith("*."):
        if not _EXT.match(text[2:].lower()):
            raise RuleSchemaError(where, "a marker glob must be '*.<ext>' with a literal ext")
        return text
    if not _NAME_LITERAL.match(text) or text in (".", ".."):
        raise RuleSchemaError(where, f"invalid marker name {text!r}")
    return text


def _markers(value: object, where: str) -> tuple[str, ...]:
    items = _strings(value, where)
    return tuple(_marker(t, f"{where}[{i}]") for i, t in enumerate(items))


def _file_glob(text: str, where: str) -> str:
    """``names:`` entries: one segment, ``*``/``?`` globs, literal extension."""
    if not text.isascii() or "/" in text or "\\" in text:
        raise RuleSchemaError(where, "a file name glob is one ASCII segment")
    if any(c in text for c in '[]{}<>|":'):
        raise RuleSchemaError(where, "only '*' and '?' globs are allowed")
    stem, dot, ext = text.rpartition(".")
    if not dot or not stem:
        raise RuleSchemaError(where, "a file name glob needs a literal extension ('*.exe')")
    if not _EXT.match(ext.lower()):
        raise RuleSchemaError(where, "the extension must be literal (letters and digits)")
    return text


def _patterns(
    value: object, where: str, *, double_star: bool = False, any_prefix: bool = False
) -> tuple[str, ...]:
    items = _strings(value, where)
    for i, text in enumerate(items):
        try:
            parse_pattern(text, allow_double_star=double_star, allow_any_prefix=any_prefix)
        except PatternError as exc:
            raise RuleSchemaError(f"{where}[{i}]", str(exc)) from None
    return items


def _dir_names(value: object, where: str) -> tuple[tuple[str, ...], ...]:
    raw = [value] if isinstance(value, str) else _list(value, where)
    out: list[tuple[str, ...]] = []
    for i, item in enumerate(raw):
        text = _text(item, f"{where}[{i}]")
        segs = tuple(text.replace("\\", "/").split("/"))
        if len(segs) > 2:
            raise RuleSchemaError(f"{where}[{i}]", "at most two segments ('.yarn/cache')")
        for s in segs:
            if not _NAME_LITERAL.match(s) or s in (".", "..") or "*" in s or "?" in s:
                raise RuleSchemaError(f"{where}[{i}]", f"must be a literal name: {text!r}")
        out.append(segs)
    if not out:
        raise RuleSchemaError(where, "must not be empty")
    return tuple(out)


# --- blocks ------------------------------------------------------------------------------------


def _match(value: object, where: str) -> Match:
    m = _mapping(value, where)
    if "kind" not in m:
        raise RuleSchemaError(where, "needs 'kind'")
    kind = _enum(MatchKind, m["kind"], f"{where}.kind")
    _only_keys(m, _MATCH_KEYS[kind], where)
    if kind is MatchKind.PATH:
        if "paths" not in m:
            raise RuleSchemaError(where, "a path match needs 'paths'")
        paths = _patterns(m["paths"], f"{where}.paths")
        if not paths:
            raise RuleSchemaError(f"{where}.paths", "must not be empty")
        contains = _markers(m.get("contains_any", []), f"{where}.contains_any")
        if any(p.startswith("${env:") for p in paths) and not contains:
            raise RuleSchemaError(
                f"{where}.contains_any",
                "a ${env:...} path needs structural markers (DESIGN §6.3 rule 4)",
            )
        return Match(kind=kind, paths=paths, contains_any=contains)
    if kind is MatchKind.FILE_PATTERN:
        if "in" not in m or "names" not in m:
            raise RuleSchemaError(where, "a file_pattern match needs 'in' and 'names'")
        dirs = _patterns(m["in"], f"{where}.in")
        if any(p.startswith("${env:") for p in dirs):
            raise RuleSchemaError(f"{where}.in", "file_pattern folders cannot use ${env:...}")
        names = tuple(
            _file_glob(t, f"{where}.names[{i}]")
            for i, t in enumerate(_strings(m["names"], f"{where}.names"))
        )
        if not dirs or not names:
            raise RuleSchemaError(where, "'in' and 'names' must not be empty")
        return Match(kind=kind, paths=dirs, names=names)
    excl = _patterns(
        m.get("exclude_ancestors", []),
        f"{where}.exclude_ancestors",
        double_star=True,
        any_prefix=True,
    )
    if kind is MatchKind.MARKER_DIR:
        if "contains_any" not in m:
            raise RuleSchemaError(where, "a marker_dir match needs 'contains_any'")
        contains = _markers(m["contains_any"], f"{where}.contains_any")
        if not contains:
            raise RuleSchemaError(f"{where}.contains_any", "must not be empty")
        if any(c.startswith("*.") for c in contains):
            raise RuleSchemaError(
                f"{where}.contains_any", "marker_dir markers must be literal names (no '*.ext')"
            )
        return Match(kind=kind, contains_any=contains, exclude_ancestors=excl)
    markers = _markers(m.get("markers_any", []), f"{where}.markers_any")
    if kind is MatchKind.CACHEDIR_TAG:
        dir_name = _dir_names(m["dir_name"], f"{where}.dir_name") if "dir_name" in m else ()
        if markers and not dir_name:
            raise RuleSchemaError(where, "markers_any needs dir_name in a cachedir_tag match")
        return Match(kind=kind, dir_name=dir_name, markers_any=markers, exclude_ancestors=excl)
    if "dir_name" not in m:
        raise RuleSchemaError(where, "a project_artifact match needs 'dir_name'")
    return Match(
        kind=kind,
        dir_name=_dir_names(m["dir_name"], f"{where}.dir_name"),
        markers_any=markers,
        contains_any=_markers(m.get("contains_any", []), f"{where}.contains_any"),
        confidence_boost_if=_markers(
            m.get("confidence_boost_if", []), f"{where}.confidence_boost_if"
        ),
        outermost_only=_bool(m.get("outermost_only", False), f"{where}.outermost_only"),
        exclude_ancestors=excl,
    )


def _conditions(value: object, where: str, kind: MatchKind) -> Conditions:
    if value is None:
        return Conditions()
    m = _mapping(value, where)
    _only_keys(m, _CONDITION_KEYS, where)
    idle = m.get("project_idle_days")
    if idle is not None and kind not in (MatchKind.PROJECT_ARTIFACT, MatchKind.CACHEDIR_TAG):
        raise RuleSchemaError(where, "project_idle_days needs a project_artifact match")
    return Conditions(
        project_idle_days=None if idle is None else _int(idle, f"{where}.project_idle_days"),
        min_size_mb=None
        if m.get("min_size_mb") is None
        else _int(m["min_size_mb"], f"{where}.min_size_mb"),
        min_age_hours=None
        if m.get("min_age_hours") is None
        else _int(m["min_age_hours"], f"{where}.min_age_hours"),
    )


def _rule(value: object, where: str, origin: str, warnings: list[str] | None = None) -> Rule:
    m = _mapping(value, where)
    _only_keys(m, _RULE_KEYS, where)
    missing = sorted(_REQUIRED_RULE_KEYS - set(m))
    if missing:
        raise RuleSchemaError(where, f"missing key(s): {', '.join(missing)}")
    builtin = origin == "builtin"
    rule_id = _text(m["id"], f"{where}.id", max_len=64)
    if not _ID.match(rule_id):
        raise RuleSchemaError(f"{where}.id", "must look like 'area.name' (lowercase, digits, _)")
    where = f"{where}({rule_id})"
    risk = _enum(Risk, m["risk"], f"{where}.risk")
    default_selected = _bool(m.get("default_selected", False), f"{where}.default_selected")
    target = _enum(Target, m["target"], f"{where}.target")
    unit = _enum(Unit, m.get("unit", "self"), f"{where}.unit")
    action = _enum(FindingAction, m["action"], f"{where}.action")
    match = _match(m["match"], f"{where}.match")
    platforms = _strings(m["platforms"], f"{where}.platforms")
    if not platforms or not set(platforms) <= _PLATFORMS:
        raise RuleSchemaError(f"{where}.platforms", f"must be a subset of {sorted(_PLATFORMS)}")
    native = m.get("native_cleanup")
    if native is not None:
        native = _text(native, f"{where}.native_cleanup", max_len=64)
        if native not in NATIVE_COMMANDS:
            raise RuleSchemaError(f"{where}.native_cleanup", f"{native!r} is not in the allowlist")
    references = _strings(m.get("references", []), f"{where}.references", _URL)
    verified_on = _strings(m.get("verified_on", []), f"{where}.verified_on")
    regen = (
        _localized(m["regeneration_note"], f"{where}.regeneration_note", need_ko=builtin)
        if "regeneration_note" in m
        else None
    )
    if builtin and regen is None:
        raise RuleSchemaError(where, "built-in rules need a regeneration_note")
    added_in = _text(m["added_in"], f"{where}.added_in", max_len=20)
    if not _VERSION.match(added_in):
        raise RuleSchemaError(f"{where}.added_in", "must be a version like 0.1.0")

    if default_selected and risk is not Risk.SAFE:
        raise RuleSchemaError(where, "default_selected: true is only allowed with risk: safe")
    if risk is Risk.NEVER and action is not FindingAction.EXPLAIN_ONLY:
        raise RuleSchemaError(where, "risk: never requires action: explain_only")
    if action is FindingAction.NATIVE_COMMAND and native is None:
        raise RuleSchemaError(where, "action: native_command needs native_cleanup")
    if (target is Target.FILE) != (match.kind is MatchKind.FILE_PATTERN):
        raise RuleSchemaError(where, "target: file goes with (and only with) a file_pattern match")
    if match.kind in (
        MatchKind.PROJECT_ARTIFACT,
        MatchKind.CACHEDIR_TAG,
        MatchKind.MARKER_DIR,
    ) and target is not (Target.DIR):
        raise RuleSchemaError(where, f"a {match.kind.value} match needs target: dir")
    if unit is Unit.CHILD_DIRS and target is not Target.DIR:
        raise RuleSchemaError(where, "unit: child_dirs needs target: dir")
    if unit is Unit.CHILD_DIRS and match.kind not in (MatchKind.PATH, MatchKind.PROJECT_ARTIFACT):
        if match.kind is not MatchKind.CACHEDIR_TAG or builtin:
            raise RuleSchemaError(where, "unit: child_dirs needs a path or project_artifact match")
        # Backward compatibility: older versions accepted and ignored this combination in
        # user files. Keep that meaning (the tagged folder is the item) instead of
        # skipping the whole file, which would also drop its other rules.
        unit = Unit.SELF
        if warnings is not None:
            warnings.append(
                f"{where}: unit: child_dirs is not supported with cachedir_tag and is "
                "ignored (the tagged folder is one item, as before)"
            )
    if match.kind is MatchKind.MARKER_DIR and (action is FindingAction.TRASH or risk is Risk.NEVER):
        # Recognising an install by a marker is for explanations only (ADR-0011): such a
        # rule can never make anything selectable, and a never verdict could not be
        # checked above the scan root (rules.engine._never_covers_root).
        raise RuleSchemaError(
            where, "a marker_dir match needs action explain_only or native_command below never"
        )
    if not references and not verified_on:
        raise RuleSchemaError(where, "needs references or verified_on")

    return Rule(
        id=rule_id,
        name=_localized(m["name"], f"{where}.name", need_ko=builtin),
        category=_enum(Category, m["category"], f"{where}.category"),
        platforms=frozenset(platforms),
        risk=risk,
        default_selected=default_selected,
        target=target,
        unit=unit,
        requires_admin=_bool(m.get("requires_admin", False), f"{where}.requires_admin"),
        requires_closed=_strings(m.get("requires_closed", []), f"{where}.requires_closed", _EXE),
        hardlink_role=_enum(HardlinkRole, m.get("hardlink_role", "none"), f"{where}.hardlink_role"),
        match=match,
        conditions=_conditions(m.get("conditions"), f"{where}.conditions", match.kind),
        regenerates=_bool(m.get("regenerates", False), f"{where}.regenerates"),
        regeneration_note=regen or Localized(""),
        native_cleanup=native,
        action=action,
        llm_hint=None if m.get("llm_hint") is None else _text(m["llm_hint"], f"{where}.llm_hint"),
        references=references,
        added_in=added_in,
        verified_on=verified_on,
        enabled=_bool(m.get("enabled", True), f"{where}.enabled"),
        origin=origin,
    )


def _override(value: object, where: str, origin: str) -> Override:
    m = _mapping(value, where)
    _only_keys(m, _OVERRIDE_KEYS, where)
    if "rule_id" not in m:
        raise RuleSchemaError(where, "needs rule_id")
    rule_id = _text(m["rule_id"], f"{where}.rule_id", max_len=64)
    if not _ID.match(rule_id):
        raise RuleSchemaError(f"{where}.rule_id", "invalid rule id")
    risk = _enum(Risk, m["risk"], f"{where}.risk") if "risk" in m else None
    ds = (
        _bool(m["default_selected"], f"{where}.default_selected")
        if "default_selected" in m
        else None
    )
    enabled = _bool(m["enabled"], f"{where}.enabled") if "enabled" in m else None
    if risk is None and ds is None and enabled is None:
        raise RuleSchemaError(where, "an override must change risk, default_selected or enabled")
    return Override(rule_id=rule_id, risk=risk, default_selected=ds, enabled=enabled, origin=origin)


def rule_problem(rule: Rule) -> str | None:
    """The cross-field rule a (possibly overridden) rule breaks, or None: the checks of
    :func:`validate_document` that a user override could undo."""
    if rule.default_selected and rule.risk is not Risk.SAFE:
        return "default_selected: true is only allowed with risk: safe"
    if rule.risk is Risk.NEVER and rule.action is not FindingAction.EXPLAIN_ONLY:
        return "risk: never requires action: explain_only"
    if rule.match.kind is MatchKind.MARKER_DIR and (
        rule.action is FindingAction.TRASH or rule.risk is Risk.NEVER
    ):
        return "a marker_dir match needs action explain_only or native_command below never"
    return None


def validate_document(
    doc: object,
    *,
    origin: str = "builtin",
    where: str = "document",
    warnings: list[str] | None = None,
) -> tuple[list[Rule], list[Override]]:
    """Validate one parsed YAML document and return its rules and overrides.

    ``origin`` is ``"builtin"`` for the shipped catalog (stricter: bilingual texts, no
    overrides) or ``"user:<file>"``. Rule ids must be unique within the document.
    ``warnings`` collects the user-file combinations that are accepted with their old
    meaning instead of failing the file (``cachedir_tag`` + ``unit: child_dirs``).

    Raises:
        RuleSchemaError: on the first problem found.
    """
    m = _mapping(doc, where)
    allowed = {"schema_version", "rules"} | ({"overrides"} if origin != "builtin" else set())
    _only_keys(m, frozenset(allowed), where)
    if m.get("schema_version") != SCHEMA_VERSION:
        raise RuleSchemaError(f"{where}.schema_version", f"must be {SCHEMA_VERSION}")
    rules_raw: Sequence[object] = _list(m.get("rules", []), f"{where}.rules", max_items=500)
    rules = [_rule(r, f"{where}.rules[{i}]", origin, warnings) for i, r in enumerate(rules_raw)]
    ids = [r.id for r in rules]
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    if dupes:
        raise RuleSchemaError(f"{where}.rules", f"duplicate rule id(s): {', '.join(dupes)}")
    overrides_raw = _list(m.get("overrides", []), f"{where}.overrides", max_items=500)
    overrides = [
        _override(o, f"{where}.overrides[{i}]", origin) for i, o in enumerate(overrides_raw)
    ]
    return rules, overrides
