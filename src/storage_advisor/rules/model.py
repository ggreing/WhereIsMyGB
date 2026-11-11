"""Validated rule objects (DESIGN §6.3). Built only by ``rules.schema``; immutable.

Field meanings follow the YAML format. Decisions taken while implementing M2 (also noted
in DESIGN §6.3):

* ``target`` has a third value ``file`` (used by ``file_pattern`` rules, whose targets are
  single files).
* ``match.markers_any`` / ``confidence_boost_if`` are looked up in the *project* folder (the
  folder that holds the artifact); ``match.contains_any`` is looked up inside the target.
  When ``confidence_boost_if`` is declared and none of its names is present, the match is
  raised to ``review`` ("unconfirmed": e.g. a ``.venv`` without a lock file).
* ``enabled: false`` ships a rule disabled (low-confidence rules); a user override can
  enable it.
* ``native_cleanup`` is an id from ``rules.native.NATIVE_COMMANDS``; the YAML never holds
  command text.
* ``unit: child_dirs`` also works with ``project_artifact`` (each child folder of the
  matched folder is an item, e.g. one game in ``steamapps/common``); ``contains_any`` is
  then looked up inside each child (the item), like it is inside the target otherwise.
* ``marker_dir`` (ADR-0011) recognises an install by a marker entry directly inside it
  (``.egstore``, ``.build.info``...). It only serves ``explain_only`` / ``native_command``
  rules below ``never``: it never makes anything selectable.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field

from storage_advisor.core.models import FindingAction, Risk

__all__ = [
    "Category",
    "Conditions",
    "HardlinkRole",
    "Localized",
    "Match",
    "MatchKind",
    "Override",
    "Rule",
    "Target",
    "Unit",
]


class Category(enum.StrEnum):
    SYSTEM = "system"
    BROWSER = "browser"
    APP = "app"
    DEV = "dev"
    ML = "ml"
    CONTAINER = "container"
    DOWNLOADS = "downloads"
    KOREA = "korea"
    GAME = "game"


class Target(enum.StrEnum):
    DIR = "dir"
    """The matched folder is one item."""
    CONTENTS = "contents"
    """Each child (folder or file) of the matched folder is an item; the folder itself never."""
    FILE = "file"
    """Single files (``file_pattern``)."""


class Unit(enum.StrEnum):
    SELF = "self"
    CHILD_DIRS = "child_dirs"
    """Each child folder of the matched folder is an item (e.g. one Hugging Face model)."""


class HardlinkRole(enum.StrEnum):
    NONE = "none"
    STORE = "store"
    CONSUMER = "consumer"


class MatchKind(enum.StrEnum):
    PATH = "path"
    PROJECT_ARTIFACT = "project_artifact"
    FILE_PATTERN = "file_pattern"
    CACHEDIR_TAG = "cachedir_tag"
    MARKER_DIR = "marker_dir"
    """A folder that directly holds one of ``contains_any`` (e.g. a game install with
    ``.egstore``); advisory rules only (``rules.schema``)."""


@dataclass(frozen=True, slots=True)
class Localized:
    """A text in English and (optionally) Korean."""

    en: str
    ko: str | None = None

    def get(self, lang: str) -> str:
        """The text for ``lang`` (``"ko"`` or ``"en"``), falling back to English."""
        if lang == "ko" and self.ko:
            return self.ko
        return self.en


@dataclass(frozen=True, slots=True)
class Match:
    """``match:`` block. Unused fields keep their empty defaults for each kind."""

    kind: MatchKind
    paths: tuple[str, ...] = ()
    """``path``: target patterns; ``file_pattern``: folders (``in``) holding the files."""
    names: tuple[str, ...] = ()
    """``file_pattern``: file name globs (the extension is always literal)."""
    dir_name: tuple[tuple[str, ...], ...] = ()
    """``project_artifact`` / ``cachedir_tag``: literal names, each 1-2 segments
    (``node_modules``, ``.yarn/cache``)."""
    markers_any: tuple[str, ...] = ()
    contains_any: tuple[str, ...] = ()
    confidence_boost_if: tuple[str, ...] = ()
    outermost_only: bool = False
    exclude_ancestors: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Conditions:
    project_idle_days: int | None = None
    min_size_mb: int | None = None
    min_age_hours: int | None = None
    """Items modified (newest mtime in the subtree for folders) within this many hours
    are not matched."""


@dataclass(frozen=True, slots=True)
class Rule:
    id: str
    name: Localized
    category: Category
    platforms: frozenset[str]
    risk: Risk
    default_selected: bool
    target: Target
    unit: Unit
    requires_admin: bool
    requires_closed: tuple[str, ...]
    hardlink_role: HardlinkRole
    match: Match
    conditions: Conditions
    regenerates: bool
    regeneration_note: Localized
    native_cleanup: str | None
    action: FindingAction
    llm_hint: str | None
    references: tuple[str, ...]
    added_in: str
    verified_on: tuple[str, ...]
    enabled: bool = True
    origin: str = "builtin"
    """``"builtin"`` or ``"user:<file name>"``."""

    @property
    def is_generic(self) -> bool:
        """A catch-all ``cachedir_tag`` rule without a folder name: it yields to every
        specific rule match on, above or below the same folder (``rules.engine``)."""
        return self.match.kind is MatchKind.CACHEDIR_TAG and not self.match.dir_name

    @property
    def is_builtin(self) -> bool:
        return self.origin == "builtin"


@dataclass(frozen=True, slots=True)
class Override:
    """A user override of one built-in rule (``overrides:`` in ``rules.d/*.yaml``)."""

    rule_id: str
    risk: Risk | None = None
    default_selected: bool | None = None
    enabled: bool | None = None
    origin: str = field(default="user")
