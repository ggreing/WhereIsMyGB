r"""Plain-language explanations and the three display grades (ADR-0011, DESIGN §10.6).

UI-neutral and pure: everything comes from the stored verdict (``FindingRow``), the rule
catalog and ``locales``. Nothing here decides what can be selected. The grade is a
*display* mapping of the engine verdict:

* ``SAFE`` (안전): rule findings with risk ``safe`` / ``likely_safe``;
* ``CHECK`` (확인 필요): risk ``review`` (rule or unmatched residue) and large files no
  finding covers;
* ``DANGER`` (위험): risk ``never`` and every structural or protected finding.

Structural and protected items get a category (Windows folder, installed programs,
virtual-memory file, hibernation file, virtual disk...) with a friendly title and the
"what is it / why this grade / how to clean up" texts; where Windows offers a safe
built-in way, the text names it (Disk Cleanup, Settings > Storage, ``powercfg /h off`` in
an administrator terminal). Commands are text only: Storage Advisor never runs them.

A structural folder that is only a container (a drive root, ``Users``, a profile,
``AppData``, a known user folder such as Documents, a sync-root top) has no category
(:func:`category_of` returns None): the space view does not list it, it lists what is
inside it instead.
"""

from __future__ import annotations

import enum
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from storage_advisor.core.models import FindingAction, FindingSource, Risk, ext_of
from storage_advisor.core.text import clean
from storage_advisor.locales import MESSAGES, tr
from storage_advisor.rules import keys
from storage_advisor.rules import protected as plist
from storage_advisor.rules.model import MatchKind, Rule, Unit
from storage_advisor.rules.native import NATIVE_COMMANDS
from storage_advisor.store.queries import FindingRow

__all__ = [
    "KINDS",
    "SUBTREE_CATEGORIES",
    "Explanation",
    "Grade",
    "Guidance",
    "block_text",
    "category_of",
    "explain_file",
    "explain_folder",
    "explain_finding",
    "grade_for",
    "grade_label",
    "LAUNCHERS",
    "SUBCATEGORY_SOURCES",
    "Subcategory",
    "display_grade",
    "is_launcher_game",
    "kind_label",
    "kind_of_rule",
    "subcategory_of",
    "unknown_subcategory",
    "strictest_grade",
]


class Grade(enum.StrEnum):
    SAFE = "safe"
    CHECK = "check"
    DANGER = "danger"


def grade_for(source: str, risk: str | None) -> Grade:
    """The display grade of a verdict (see module docstring); ``source="file"`` and
    ``risk=None`` stand for a large file no finding covers."""
    if source in (FindingSource.STRUCTURAL, FindingSource.PROTECTED) or risk == Risk.NEVER:
        return Grade.DANGER
    if risk in (Risk.SAFE, Risk.LIKELY_SAFE):
        return Grade.SAFE
    return Grade.CHECK


def grade_label(grade: Grade, lang: str) -> str:
    """``안전`` / ``확인 필요`` / ``위험`` (Safe / Needs a look / Don't touch)."""
    return tr(lang, f"space.grade.{grade.value}")


_GRADE_ORDER = {Grade.SAFE: 0, Grade.CHECK: 1, Grade.DANGER: 2}


def strictest_grade(grades: Iterable[Grade]) -> Grade:
    """DANGER over CHECK over SAFE (SAFE for no grades)."""
    return max(grades, key=_GRADE_ORDER.__getitem__, default=Grade.SAFE)


#: Machine-readable sub-categories shown within a grade (labels: ``space.kind.<key>``).
#: Display only, like the grade.
KINDS: tuple[str, ...] = (
    "game",
    "game_cache",
    "browser_cache",
    "app_cache",
    "dev_build",
    "dev_cache",
    "ml_model",
    "container",
    "downloads",
    "windows_cache",
    "windows",
    "program_files",
    "program_data",
    "system_file",
    "user_data",
    "unknown",
)
#: Where a sub-category came from: a rule, the structural / protected layers, or nothing
#: (unexplained items, the seam for a later advisory labeller).
SUBCATEGORY_SOURCES: tuple[str, ...] = ("rule", "protected", "none")
_CATEGORY_KIND: dict[str, str] = {
    "windows": "windows",
    "program_files": "program_files",
    "program_data": "program_data",
    "package_cache": "program_files",
    "tool": "program_files",
    "paging_file": "system_file",
    "hibernation_file": "system_file",
    "system": "system_file",
    "virtual_disk": "container",
    "mail_data": "user_data",
    "credentials": "user_data",
    "wallet": "user_data",
    "office_data": "user_data",
    "protected": "user_data",
}
#: Launcher shown next to the "game" sub-category ("게임 (Steam)").
LAUNCHERS: dict[str, str] = {
    "game.steam": "Steam",
    "game.epic": "Epic Games",
    "game.battlenet": "Battle.net",
    "game.riot": "Riot Games",
    "game.ea": "EA app",
    "game.ubisoft": "Ubisoft Connect",
    "game.gog": "GOG",
    "game.xbox": "Xbox",
}


@dataclass(frozen=True, slots=True)
class Subcategory:
    """What kind of thing an item is, within its grade (display only)."""

    key: str
    """One of :data:`KINDS`."""
    label: str
    """Localized, with the launcher for games: ``게임 (Steam)``."""
    source: str
    """One of :data:`SUBCATEGORY_SOURCES`."""


def kind_of_rule(rule: Rule) -> str:
    """The sub-category of a rule's items, from its ``category`` (and its match: a dev
    rule on project folders is build output, any other dev rule a cache)."""
    cat = rule.category.value
    if cat == "game":
        return "game" if rule.action is not FindingAction.TRASH else "game_cache"
    if cat == "dev":
        return "dev_build" if rule.match.kind is MatchKind.PROJECT_ARTIFACT else "dev_cache"
    return {
        "browser": "browser_cache",
        "app": "app_cache",
        "korea": "app_cache",
        "ml": "ml_model",
        "container": "container",
        "downloads": "downloads",
        "system": "windows_cache",
    }.get(cat, "unknown")


def kind_label(kind: str, lang: str, detail: str | None = None) -> str:
    """``게임`` / ``Game``..., with ``detail`` in brackets (``unknown`` for a key that is not
    in :data:`KINDS`)."""
    text = tr(lang, f"space.kind.{kind if kind in KINDS else 'unknown'}")
    return f"{text} ({detail})" if detail else text


def subcategory_of(f: FindingRow, key: str, rules: Mapping[str, Rule], lang: str) -> Subcategory:
    """Rule first: the primary rule's sub-category when it has one (a game under Program
    Files is still a game), else the structural / protected category, else ``unknown``
    with source ``none``."""
    rule = rules.get(f.rule_ids[0]) if f.rule_ids else None
    if rule is not None:
        kind = kind_of_rule(rule)
        return Subcategory(kind, kind_label(kind, lang, LAUNCHERS.get(rule.id)), "rule")
    category = category_of(f, key)
    if category is not None:
        kind = _CATEGORY_KIND.get(category, "user_data")
        return Subcategory(kind, kind_label(kind, lang), "protected")
    return unknown_subcategory(lang)


def unknown_subcategory(lang: str) -> Subcategory:
    """Unexplained items (unmatched residue, loose files)."""
    return Subcategory("unknown", kind_label("unknown", lang), "none")


def is_launcher_game(f: FindingRow, rules: Mapping[str, Rule]) -> bool:
    """The finding's primary rule is an explain-only launcher game rule (``game.*`` in
    :data:`LAUNCHERS`), on an explain-only finding: the only verdict whose display grade
    is remapped (to CHECK, see :func:`display_grade`)."""
    if not f.rule_ids or f.rule_ids[0] not in LAUNCHERS:
        return False
    rule = rules.get(f.rule_ids[0])
    return (
        rule is not None
        and rule.action is FindingAction.EXPLAIN_ONLY
        and f.action == FindingAction.EXPLAIN_ONLY
        and not f.selectable
    )


def display_grade(f: FindingRow, rules: Mapping[str, Rule]) -> Grade:
    """:func:`grade_for` with one display exception (owner decision, ADR-0011): a game a
    launcher installed is CHECK wherever it is, also inside Program Files where the
    protected list makes the verdict ``never``. The verdict, selectability and the plan
    are untouched: such an item is never movable or pre-selected."""
    if is_launcher_game(f, rules):
        return Grade.CHECK
    return grade_for(f.source, f.risk)


@dataclass(frozen=True, slots=True)
class Guidance:
    """A native step shown as text (``rules.native`` allowlist); never executed."""

    id: str
    command: str
    note: str


@dataclass(frozen=True, slots=True)
class Explanation:
    title: str
    """Friendly name ("Cyberpunk 2077", "Windows system folder", "Node.js dependencies ·
    web-shop")."""
    description: str
    """One line ("Steam game", the folder it is in...)."""
    what: str
    why: str
    how: str
    guidance: Guidance | None = None


#: Drive-root children that are system folders (folded name -> category).
_ROOT_SYSTEM: dict[str, str] = {
    "windows": "windows",
    "programdata": "program_data",
    "system volume information": "system",
    "$recycle.bin": "system",
}
_REASON_CATEGORY: dict[str, str] = {
    plist.SYSTEM: "system",
    plist.CREDENTIALS: "credentials",
    plist.VIRTUAL_DISK: "virtual_disk",
    plist.MAIL_DATA: "mail_data",
    plist.OFFICE_DATA: "office_data",
    plist.TOOL: "tool",
    plist.WALLET: "wallet",
    plist.PAGING: "paging_file",
    plist.HIBERNATION: "hibernation_file",
}
#: Built-in Windows tools named for a category (text only).
_CATEGORY_GUIDANCE: dict[str, str] = {"windows": "disk_cleanup"}
#: Categories whose whole subtree is protected (a file inside is part of that item).
SUBTREE_CATEGORIES: frozenset[str] = frozenset({"windows", "program_files"})


def category_of(f: FindingRow, key: str) -> str | None:
    """The explanation category of a structural or protected finding (``key`` is its path
    key), or None for a structural container (not listed) and for any other source."""
    segs = keys.split_key(key)
    depth = len(segs) - 1
    name = segs[-1]
    if f.source == FindingSource.STRUCTURAL:
        if f.target_kind == "dir" and depth == 1:
            if name.startswith("program files"):
                return "program_files"
            if name in ("windows", "programdata"):
                return _ROOT_SYSTEM[name]
        return None
    if f.source != FindingSource.PROTECTED:
        return None
    if f.target_kind == "dir" and depth == 1 and name.startswith("program files"):
        return "program_files"
    if f.target_kind == "dir" and depth == 1 and name in _ROOT_SYSTEM:
        return _ROOT_SYSTEM[name]
    if f.target_kind == "dir" and name == "package cache" and f.block_reason == plist.SYSTEM:
        return "package_cache"
    return _REASON_CATEGORY.get(f.block_reason or "", "protected")


def block_text(code: str, lang: str) -> str:
    """Localized text of an engine ``block_reason`` (``gui.block.*``) or a plan exclusion
    (``reason.*``)."""
    for key in (f"gui.block.{code}", f"reason.{code}"):
        if key in MESSAGES["en"]:
            return tr(lang, key)
    if code.startswith("protected:"):
        return tr(lang, "reason.protected")
    return clean(code.replace("_", " "))


def _guidance(native_id: str | None, lang: str) -> Guidance | None:
    if native_id is None or native_id not in NATIVE_COMMANDS:
        return None
    c = NATIVE_COMMANDS[native_id]
    return Guidance(c.id, c.command, c.note.get(lang))


def _segments(path: str) -> list[str]:
    return [s for s in path.replace("\\", "/").split("/") if s]


def _display_name(path: str) -> str:
    segs = _segments(path)
    return clean(segs[-1]) if segs else clean(path)


def _project_name(rule: Rule, path: str) -> str | None:
    """The folder holding a ``project_artifact`` target (``web-shop`` for
    ``web-shop\\node_modules``), or None."""
    segs = _segments(path)
    folded = [keys.fold(s) for s in segs]
    for dn in rule.match.dir_name:
        n = len(dn)
        tail = tuple(keys.fold(s) for s in dn)
        if len(folded) > n and tuple(folded[-n:]) == tail:
            return clean(segs[-n - 1])
    return None


def _rule_titles(rule: Rule, f: FindingRow, lang: str) -> tuple[str, str]:
    name = clean(rule.name.get(lang))
    here = _display_name(f.path)
    if rule.unit is Unit.CHILD_DIRS:
        return here, name  # one game / model per item: its own name first
    if rule.match.kind is MatchKind.PROJECT_ARTIFACT:
        project = _project_name(rule, f.path)
        if project:
            return tr(lang, "space.title.in", title=name, where=project), here
    return name, here


def _why(f: FindingRow, grade: Grade, lang: str) -> str:
    if f.source == FindingSource.PROTECTED:
        return tr(lang, "space.why.protected_area" if f.rule_ids else "space.why.protected")
    if f.source == FindingSource.STRUCTURAL:
        return tr(lang, "space.why.structural")
    if f.risk == Risk.NEVER:
        return tr(lang, "space.why.protected")
    if f.action != FindingAction.TRASH:
        return tr(lang, "space.why.advisory")
    if f.source == FindingSource.UNMATCHED:
        text = tr(lang, "space.why.unmatched")
    elif f.risk == Risk.SAFE:
        text = tr(lang, "space.why.safe")
    elif f.risk == Risk.LIKELY_SAFE:
        text = tr(lang, "space.why.likely_safe")
    else:
        text = tr(lang, "space.why.review")
    if f.sync_root:
        text += " " + tr(lang, "space.why.sync")
    return text


def _blocked(block: str | None, lang: str) -> str:
    return tr(lang, "space.blocked", reason=block) if block else ""


def explain_finding(
    f: FindingRow,
    *,
    key: str,
    rules: Mapping[str, Rule],
    lang: str,
    movable: bool,
    block: str | None,
) -> Explanation:
    """The texts for one finding. ``movable``: the item is in the clean plan's pool;
    ``block``: the localized reason it cannot be moved (None when movable or when it is
    never movable by nature, e.g. protected)."""
    grade = grade_for(f.source, f.risk)
    category = category_of(f, key)
    rule = rules.get(f.rule_ids[0]) if f.rule_ids else None
    if category is not None and not (f.source == FindingSource.PROTECTED and f.rule_ids):
        base = f"space.cat.{category}"
        how = tr(lang, f"{base}.how")
        native = plist.GUIDANCE.get(f.block_reason or "") or _CATEGORY_GUIDANCE.get(category)
        return Explanation(
            title=tr(lang, f"{base}.title"),
            description=_display_name(f.path),
            what=tr(lang, f"{base}.what"),
            why=_why(f, grade, lang),
            how=how,
            guidance=_guidance(native, lang),
        )
    if f.source == FindingSource.UNMATCHED:
        parts = [tr(lang, "space.how.move")] if movable else [_blocked(block, lang)]
        if not movable:
            parts.append(tr(lang, "space.how.yourself"))
        return Explanation(
            title=_display_name(f.path),
            description=tr(lang, "space.unmatched.description"),
            what=tr(lang, "space.unmatched.what"),
            why=_why(f, grade, lang),
            how=" ".join(p for p in parts if p),
        )
    if rule is None:
        # A rule finding whose rule is not loaded any more (or a protected item without a
        # category): never movable through the plan either.
        return Explanation(
            title=_display_name(f.path),
            description=", ".join(f.rule_ids),
            what=tr(lang, "space.cat.protected.what"),
            why=_why(f, grade, lang),
            how=tr(lang, "space.how.unknown_rule"),
        )
    title, description = _rule_titles(rule, f, lang)
    note = clean(rule.regeneration_note.get(lang))
    if f.action == FindingAction.TRASH and f.source == FindingSource.RULE:
        parts = [tr(lang, "space.how.move")] if movable else [_blocked(block, lang)]
        if note:
            parts.append(tr(lang, "space.how.regenerates", note=note))
        how = " ".join(p for p in parts if p)
    else:
        how = note
    native = rule.native_cleanup
    if native is None and f.source == FindingSource.PROTECTED:
        native = plist.GUIDANCE.get(f.block_reason or "")
    return Explanation(
        title=title,
        description=description,
        what=tr(lang, f"space.what.cat.{rule.category.value}"),
        why=_why(f, grade, lang),
        how=how,
        guidance=_guidance(native, lang),
    )


_FILE_KINDS: dict[str, str] = {
    **dict.fromkeys(("mkv", "mp4", "avi", "mov", "wmv", "m4v", "webm", "ts", "flv"), "video"),
    **dict.fromkeys(("iso", "img", "wim", "esd", "dmg"), "disk_image"),
    **dict.fromkeys(("zip", "7z", "rar", "tar", "gz", "tgz", "xz", "zst", "bz2"), "archive"),
    **dict.fromkeys(("exe", "msi", "msix", "msixbundle", "appx"), "installer"),
    **dict.fromkeys(("bak", "old", "backup"), "backup"),
    **dict.fromkeys(("dmp", "mdmp", "hdmp"), "dump"),
}


def explain_file(path: str, lang: str) -> Explanation:
    """The texts for a large file no finding covers (grade CHECK, never movable)."""
    kind = _FILE_KINDS.get(ext_of(_display_name(path)) or "", "other")
    segs = _segments(path)
    where = clean(segs[-2]) if len(segs) >= 2 else clean(path)
    return Explanation(
        title=_display_name(path),
        description=tr(lang, f"space.file.kind.{kind}"),
        what=tr(lang, "space.file.what", where=where),
        why=tr(lang, "space.why.file"),
        how=tr(lang, "space.how.yourself"),
    )


def explain_folder(path: str, lang: str) -> Explanation:
    """The texts for an unexplained folder above the listing floor that is not an engine
    finding (grade CHECK, never movable)."""
    segs = _segments(path)
    where = clean(segs[-2]) if len(segs) >= 2 else clean(path)
    return Explanation(
        title=_display_name(path),
        description=tr(lang, "space.folder.description"),
        what=tr(lang, "space.folder.what", where=where),
        why=tr(lang, "space.why.folder"),
        how=tr(lang, "space.how.yourself"),
    )
