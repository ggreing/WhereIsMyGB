r"""Path templates in rules: parsing, resolution and validation (DESIGN §6.3 rules 1-6).

Pattern syntax (``/`` or ``\`` separate segments)::

    ${KNOWN:LocalAppData}/pip/Cache          known folder via SHGetKnownFolderPath
    ${LOCALAPPDATA}/Google/Chrome/User Data/*/Cache/Cache_Data
                                             alias of a known folder (ALIASES)
    ${TEMP}                                  TEMP from HKCU\Environment (rule 1)
    ${SYSTEMDRIVE}/Windows.old               drive of the Windows known folder
    ${env:PIP_CACHE_DIR|${LOCALAPPDATA}/pip/Cache}
                                             process environment value, else the default
    **/resources/app                         exclude_ancestors only: any folder ending so

* A pattern starts with exactly one template segment (``**/`` only where allowed).
* Other segments are literal names or globs using only ``*`` and ``?`` within one segment.
  ``**`` (any number of segments) is allowed only in ``exclude_ancestors``. No regex, no
  ``[...]``, ``{...}``, ``..``, ``.``, empty segments or drive letters after the template.

Resolution (:func:`resolve`) is pure: every system value comes from a
:class:`TemplateContext` built by ``rules.context``. Values from the environment or the
registry (``${TEMP}``, ``${env:...}``) are untrusted and must pass :func:`check_untrusted`:
absolute, local, not a drive root, at least two segments deep, and not a profile / known
folder / sync root / whereismygb folder or an ancestor of one (nor inside a sync root or a
whereismygb folder). An empty value counts as unset (rule 5); an unset ``${TEMP}`` or ``${env:X}``
without default fails, it is never replaced by a guess (rule 3). A ``${env:...}`` value that
differs from its default is *relocated* (rule 4: the engine caps the risk at
``likely_safe`` and the schema requires ``contains_any`` markers for such rules).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from whereismygb.core import paths
from whereismygb.platform.known_folders import KNOWN_FOLDER_IDS
from whereismygb.rules import keys

__all__ = [
    "ALIASES",
    "PathPattern",
    "PatternError",
    "ResolvedPattern",
    "Template",
    "TemplateContext",
    "TemplateFailure",
    "check_temp",
    "check_untrusted",
    "has_short_name",
    "parse_pattern",
    "resolve",
]

#: Short template names -> known folder names (``${LOCALAPPDATA}`` == ``${KNOWN:LocalAppData}``).
ALIASES: dict[str, str] = {
    "USERPROFILE": "Profile",
    "APPDATA": "RoamingAppData",
    "LOCALAPPDATA": "LocalAppData",
    "LOCALAPPDATALOW": "LocalAppDataLow",
    "PROGRAMFILES": "ProgramFiles",
    "PROGRAMFILESX86": "ProgramFilesX86",
    "PROGRAMDATA": "ProgramData",
    "WINDIR": "Windows",
    "DOWNLOADS": "Downloads",
    "DOCUMENTS": "Documents",
    "PUBLIC": "Public",
}
_USER_ENV_TEMPLATES = frozenset({"TEMP", "TMP"})
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_FORBIDDEN_SEGMENT_CHARS = frozenset('[]{}<>|":$\\') | frozenset(chr(c) for c in range(32))
_GLOB_CHARS = frozenset("*?")
_MAX_PATTERN = 400


class PatternError(ValueError):
    """A pattern does not follow the template syntax."""


@dataclass(frozen=True, slots=True)
class Template:
    kind: str
    """``"known"``, ``"user_env"``, ``"env"``, ``"systemdrive"`` or ``"any"`` (``**``)."""
    name: str
    """Known folder name, ``TEMP``/``TMP`` or the environment variable name."""
    default: PathPattern | None = None
    """``${env:NAME|default}``: a known-folder pattern used when NAME is unset or empty."""

    @property
    def text(self) -> str:
        if self.kind == "known":
            return f"${{KNOWN:{self.name}}}"
        if self.kind == "env":
            return f"${{env:{self.name}}}"
        if self.kind == "any":
            return "**"
        return f"${{{self.name}}}"


@dataclass(frozen=True, slots=True)
class PathPattern:
    raw: str
    template: Template
    segments: tuple[str, ...]
    """Segments after the template, as written (not folded)."""

    @property
    def is_env_based(self) -> bool:
        return self.template.kind == "env"

    def has_glob(self) -> bool:
        return any(_has_glob(s) for s in self.segments)


@dataclass(frozen=True, slots=True)
class TemplateContext:
    """System values needed to resolve templates (``rules.context.gather_context``)."""

    known: Mapping[str, str] = field(default_factory=dict)
    """Known folder name -> path (from ``SHGetKnownFolderPath``)."""
    user_env: Mapping[str, str] = field(default_factory=dict)
    r"""``HKCU\Environment`` values for TEMP/TMP (missing key = not set, ``""`` = blank)."""
    env: Mapping[str, str] = field(default_factory=dict)
    """Process environment for ``${env:...}`` (names compared case-insensitively)."""
    sync_root_keys: tuple[str, ...] = ()
    """Already remapped (canonical form)."""
    tool_dir_keys: tuple[str, ...] = ()
    """Already canonical."""
    prefix_map: tuple[tuple[str, str], ...] = ()
    """``(string key, canonical key)`` of folders whose canonical form differs from the
    configured path (e.g. ``C:\\Users`` is a junction to ``D:\\Users``). Every key derived
    from a configured path goes through :meth:`remap_key`, so it compares equal to the
    scan tree's canonical keys. Longest prefix first."""

    def remap_key(self, key: str | None) -> str | None:
        """``key`` with the longest matching ``prefix_map`` source replaced (pure)."""
        if key is None:
            return None
        for src, dst in self.prefix_map:
            if paths.is_same_or_ancestor(src, key):
                return dst + key[len(src) :] if len(key) > len(src) else dst
        return key

    def path_key(self, value: str) -> str | None:
        """Remapped key of a configured path string."""
        return self.remap_key(keys.string_key(value))

    def known_key(self, name: str) -> str | None:
        value = self.known.get(name)
        return self.path_key(value) if value else None

    def known_keys(self) -> tuple[str, ...]:
        found = (self.path_key(v) for v in self.known.values() if v)
        return tuple(dict.fromkeys(k for k in found if k))

    def env_value(self, name: str) -> str:
        if name in self.env:
            return self.env[name].strip()
        folded = name.casefold()
        for k, v in self.env.items():
            if k.casefold() == folded:
                return v.strip()
        return ""


@dataclass(frozen=True, slots=True)
class TemplateFailure:
    """A template that could not be used for this run (the rule is disabled)."""

    template: str
    code: str
    """``unavailable``, ``unset``, ``not_absolute``, ``not_local``, ``drive_root``,
    ``too_shallow``, ``protected_location``, ``sync_root``, ``tool_dir``, ``bad_default``,
    ``short_name``, ``user_folder``."""
    value: str
    message: str


@dataclass(frozen=True, slots=True)
class ResolvedPattern:
    pattern: PathPattern
    base_key: str
    """Key of the expanded template value."""
    segments: tuple[str, ...]
    """Folded segments after the template (literals and globs)."""
    relocated: bool = False

    @property
    def literal_segments(self) -> tuple[str, ...]:
        """Leading segments without glob characters."""
        out: list[str] = []
        for s in self.segments:
            if _has_glob(s):
                break
            out.append(s)
        return tuple(out)

    @property
    def glob_segments(self) -> tuple[str, ...]:
        return self.segments[len(self.literal_segments) :]

    @property
    def literal_root_key(self) -> str:
        """Key of the template value plus the leading literal segments."""
        return keys.join_key(keys.split_key(self.base_key) + self.literal_segments)


def _has_glob(segment: str) -> bool:
    return any(c in _GLOB_CHARS for c in segment)


def _check_segment(seg: str, *, allow_double_star: bool, raw: str) -> None:
    if not seg:
        raise PatternError(f"empty path segment in {raw!r}")
    if seg in (".", ".."):
        raise PatternError(f"'.' and '..' segments are not allowed: {raw!r}")
    if seg == "**":
        if not allow_double_star:
            raise PatternError(f"'**' is only allowed in exclude_ancestors: {raw!r}")
        return
    if "**" in seg:
        raise PatternError(f"'**' must be a whole segment: {raw!r}")
    bad = sorted(set(seg) & _FORBIDDEN_SEGMENT_CHARS)
    if bad:
        raise PatternError(f"forbidden character(s) {''.join(bad)!r} in {raw!r}")
    if seg != seg.strip() or seg.endswith("."):
        raise PatternError(f"segment with leading/trailing blank or trailing dot in {raw!r}")


def _split_template(text: str) -> tuple[str, str]:
    """``"${...}/rest"`` -> (``"..."``, ``"rest"``), matching nested braces."""
    if not text.startswith("${"):
        raise PatternError(f"a path pattern must start with a ${{...}} template: {text!r}")
    level = 0
    for i, ch in enumerate(text):
        if ch == "{":
            level += 1
        elif ch == "}":
            level -= 1
            if level == 0:
                inner = text[2:i]
                rest = text[i + 1 :]
                if rest and rest[0] not in "/\\":
                    raise PatternError(f"the template must be a whole segment: {text!r}")
                return inner, rest[1:]
    raise PatternError(f"unbalanced braces in {text!r}")


def _parse_template(inner: str, raw: str) -> Template:
    if inner.startswith("KNOWN:"):
        name = inner[len("KNOWN:") :]
        if name not in KNOWN_FOLDER_IDS:
            raise PatternError(f"unknown known folder {name!r} in {raw!r}")
        return Template("known", name)
    if inner.startswith("env:"):
        body = inner[len("env:") :]
        name, sep, default_text = body.partition("|")
        if not _ENV_NAME.match(name):
            raise PatternError(f"bad environment variable name {name!r} in {raw!r}")
        default: PathPattern | None = None
        if sep:
            default = parse_pattern(default_text)
            if default.template.kind not in ("known", "systemdrive") or default.has_glob():
                raise PatternError(
                    f"the default of ${{env:{name}|...}} must be a known folder path "
                    f"without globs: {raw!r}"
                )
        return Template("env", name, default)
    if inner in ALIASES:
        return Template("known", ALIASES[inner])
    if inner in _USER_ENV_TEMPLATES:
        return Template("user_env", inner)
    if inner == "SYSTEMDRIVE":
        return Template("systemdrive", inner)
    raise PatternError(f"unknown template ${{{inner}}} in {raw!r}")


def parse_pattern(
    text: str, *, allow_double_star: bool = False, allow_any_prefix: bool = False
) -> PathPattern:
    """Parse one pattern (see module docstring).

    ``allow_any_prefix`` accepts ``**/name/...`` (exclude_ancestors) in place of a template.

    Raises:
        PatternError: the pattern does not follow the syntax.
    """
    if not isinstance(text, str) or not text.strip():
        raise PatternError("a path pattern must be a non-empty string")
    if len(text) > _MAX_PATTERN:
        raise PatternError(f"pattern longer than {_MAX_PATTERN} characters")
    raw = text.strip()
    if allow_any_prefix and (raw.startswith(("**/", "**\\")) or raw == "**"):
        template = Template("any", "**")
        rest = raw[3:]
    else:
        inner, rest = _split_template(raw)
        template = _parse_template(inner, raw)
    segments = tuple(s for s in rest.replace("\\", "/").split("/")) if rest else ()
    if rest.endswith(("/", "\\")):
        segments = segments[:-1]
    for seg in segments:
        _check_segment(seg, allow_double_star=allow_double_star, raw=raw)
    if template.kind == "any" and not segments:
        raise PatternError(f"'**' needs at least one name after it: {raw!r}")
    return PathPattern(raw=raw, template=template, segments=segments)


# --- resolution -------------------------------------------------------------------------------


def _fail(t: Template, code: str, value: str, why: str) -> TemplateFailure:
    return TemplateFailure(t.text, code, value, f"{t.text} = {value or '(empty)'}: {why}")


#: Known folders that hold the user's own files: a TEMP inside one of them is refused.
USER_KNOWN_FOLDERS = (
    "Desktop",
    "Documents",
    "Downloads",
    "Music",
    "Pictures",
    "Videos",
    "SavedGames",
    "Favorites",
    "Contacts",
    "Links",
    "Searches",
    "OneDrive",
    "Public",
)
_SHORT_NAME = re.compile(r"^[^~]{1,6}~[0-9]{1,6}(\.[^.]{0,3})?$")


def has_short_name(text: str) -> bool:
    """True if a segment looks like an 8.3 short name (``USER~1``, ``PROGRA~2.X``)."""
    return any(_SHORT_NAME.match(seg) for seg in text.replace("/", "\\").split("\\"))


def check_temp(key: str, raw: str, ctx: TemplateContext) -> tuple[str, str] | None:
    """Extra refusals for TEMP/TMP (DESIGN §6.6): an 8.3 short name (it cannot be compared
    with tree keys without touching the disk), a location inside a user known folder, or
    inside the profile but outside its ``AppData`` folder. Returns ``(code, why)`` or None.
    """
    if has_short_name(raw):
        return "short_name", "holds an 8.3 short name; set the long path"
    for name in USER_KNOWN_FOLDERS:
        folder = ctx.known_key(name)
        if folder and paths.is_same_or_ancestor(folder, key):
            return "user_folder", f"inside the {name} folder (user files)"
    profile = ctx.known_key("Profile")
    if profile and paths.is_same_or_ancestor(profile, key):
        appdata = keys.join_key(keys.split_key(profile) + ("appdata",))
        if not paths.is_same_or_ancestor(appdata, key):
            return "user_folder", "inside the profile but outside AppData (user files)"
    return None


def check_untrusted(value: str, ctx: TemplateContext) -> tuple[str | None, str, str]:
    """Validate a path that came from the environment or the registry.

    Returns ``(key, code, why)``: ``key`` is set when the value is acceptable (``code`` is
    then ``""``); otherwise ``key`` is None and ``code``/``why`` explain the refusal.
    """
    text = value.strip()
    if not text:
        return None, "unset", "empty value counts as unset"
    if paths.is_unc(text) or text.startswith(("\\\\", "//")):
        return None, "not_local", "network and device paths are not allowed"
    key = ctx.remap_key(keys.string_key(text))
    if key is None:
        return None, "not_absolute", "not an absolute local path"
    if keys.is_drive_root_key(key):
        return None, "drive_root", "a drive root"
    if keys.depth(key) < 2:
        return None, "too_shallow", "must be at least two folders below the drive root"
    for known in ctx.known_keys():
        if paths.is_same_or_ancestor(key, known):
            return None, "protected_location", "a profile/known folder or one of its parents"
    for sync in ctx.sync_root_keys:
        if paths.is_same_or_ancestor(key, sync) or paths.is_same_or_ancestor(sync, key):
            return None, "sync_root", "a cloud sync folder, inside one or one of its parents"
    for tool in ctx.tool_dir_keys:
        if paths.is_same_or_ancestor(key, tool) or paths.is_same_or_ancestor(tool, key):
            return None, "tool_dir", "whereismygb's own folder, inside it or one of its parents"
    return key, "", ""


def _known_base(t: Template, ctx: TemplateContext) -> str | TemplateFailure:
    if t.kind == "systemdrive":
        win = ctx.known_key("Windows")
        if win is None:
            return _fail(t, "unavailable", "", "the Windows folder is unknown")
        return keys.join_key(keys.split_key(win)[:1])
    value = ctx.known.get(t.name, "")
    if not value:
        return _fail(t, "unavailable", "", "known folder is not defined on this system")
    key = ctx.path_key(value)
    if key is None:
        return _fail(t, "not_local", value, "known folder is not a local absolute path")
    return key


def _extend(base: str, segments: tuple[str, ...]) -> str:
    return keys.join_key(keys.split_key(base) + tuple(keys.fold(s) for s in segments))


def resolve(pattern: PathPattern, ctx: TemplateContext) -> ResolvedPattern | TemplateFailure:
    """Expand ``pattern`` with ``ctx`` (pure). See the module docstring for the checks."""
    t = pattern.template
    folded = tuple(keys.fold(s) for s in pattern.segments)
    if t.kind == "any":
        return ResolvedPattern(pattern, "", folded)
    if t.kind in ("known", "systemdrive"):
        base = _known_base(t, ctx)
        if isinstance(base, TemplateFailure):
            return base
        return ResolvedPattern(pattern, base, folded)
    if t.kind == "user_env":
        raw = ctx.user_env.get(t.name)
        if raw is None or not raw.strip():
            return _fail(t, "unset", raw or "", "not set (no fallback is used)")
        key, code, why = check_untrusted(raw, ctx)
        if key is None:
            return _fail(t, code, raw, why)
        temp_bad = check_temp(key, raw, ctx)
        if temp_bad is not None:
            return _fail(t, temp_bad[0], raw, temp_bad[1])
        default = ctx.known_key("LocalAppData")
        default_temp = _extend(default, ("Temp",)) if default else None
        return ResolvedPattern(pattern, key, folded, relocated=key != default_temp)
    # env
    raw = ctx.env_value(t.name)
    default_key: str | None = None
    if t.default is not None:
        d = resolve(t.default, ctx)
        if isinstance(d, TemplateFailure):
            return _fail(t, "bad_default", raw, f"the default cannot be used ({d.message})")
        default_key = _extend(d.base_key, t.default.segments)
    if not raw:
        if default_key is None:
            return _fail(t, "unset", "", "not set and no default")
        return ResolvedPattern(pattern, default_key, folded)
    key, code, why = check_untrusted(raw, ctx)
    if key is None:
        return _fail(t, code, raw, why)
    return ResolvedPattern(pattern, key, folded, relocated=key != default_key)
