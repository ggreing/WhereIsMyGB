"""Template parsing and resolution (DESIGN §6.3 rules 1-5). Pure string work."""

from __future__ import annotations

import sys

import pytest

from fixtures.system import make_ctx
from whereismygb.rules import keys
from whereismygb.rules.templates import (
    PatternError,
    ResolvedPattern,
    TemplateFailure,
    check_untrusted,
    parse_pattern,
    resolve,
)

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows paths")

PROFILE = r"C:\Users\alice"


def ok(text: str, **ctx_kw: object) -> ResolvedPattern:
    out = resolve(parse_pattern(text), make_ctx(PROFILE, **ctx_kw).templates)  # type: ignore[arg-type]
    assert isinstance(out, ResolvedPattern), out
    return out


def fail(text: str, **ctx_kw: object) -> TemplateFailure:
    out = resolve(parse_pattern(text), make_ctx(PROFILE, **ctx_kw).templates)  # type: ignore[arg-type]
    assert isinstance(out, TemplateFailure), out
    return out


def test_known_and_alias_templates() -> None:
    a = ok("${KNOWN:LocalAppData}/pip/Cache")
    b = ok("${LOCALAPPDATA}/pip/Cache")
    assert a.base_key == b.base_key == r"c:\users\alice\appdata\local"
    assert a.literal_root_key == r"c:\users\alice\appdata\local\pip\cache"
    c = ok("${LOCALAPPDATA}/Google/Chrome/User Data/*/Cache")
    assert c.literal_segments == ("google", "chrome", "user data")
    assert c.glob_segments == ("*", "cache")
    assert ok("${SYSTEMDRIVE}/Windows.old").literal_root_key == r"c:\windows.old"


def test_temp_from_user_environment() -> None:
    r = ok("${TEMP}")
    assert r.base_key == r"c:\users\alice\appdata\local\temp"
    assert not r.relocated
    moved = ok("${TEMP}", temp=r"C:\Scratch\Temp")
    assert moved.relocated


def test_env_template_default_relocation_and_empty() -> None:
    default = ok("${env:PIP_CACHE_DIR|${LOCALAPPDATA}/pip/Cache}")
    assert default.base_key == r"c:\users\alice\appdata\local\pip\cache"
    assert not default.relocated
    empty = ok("${env:PIP_CACHE_DIR|${LOCALAPPDATA}/pip/Cache}", env={"PIP_CACHE_DIR": "  "})
    assert empty.base_key == default.base_key and not empty.relocated
    moved = ok("${env:PIP_CACHE_DIR|${LOCALAPPDATA}/pip/Cache}", env={"pip_cache_dir": r"D:\c\pip"})
    assert moved.base_key == r"d:\c\pip" and moved.relocated
    same = ok(
        "${env:PIP_CACHE_DIR|${LOCALAPPDATA}/pip/Cache}",
        env={"PIP_CACHE_DIR": PROFILE + r"\AppData\Local\pip\Cache\\"},
    )
    assert not same.relocated
    assert fail("${env:NO_DEFAULT}").code == "unset"


@pytest.mark.parametrize(
    ("value", "code"),
    [
        ("C:\\", "drive_root"),
        ("C:", "not_absolute"),
        (r"C:\Temp", "too_shallow"),
        (PROFILE, "protected_location"),
        (r"C:\Users", "too_shallow"),
        (PROFILE + r"\Documents", "protected_location"),
        (r"\\server\share\x\y", "not_local"),
        (r"%USERPROFILE%\Temp", "not_absolute"),
        (r"C:\Sync\One\cache", "sync_root"),
        (r"C:\Sync\One", "sync_root"),
        (r"C:\Sync\Parent", "sync_root"),
        (r"C:\tools\whereismygb-data\cache", "tool_dir"),
        (r"C:\tools", "too_shallow"),
    ],
)
def test_untrusted_values_are_refused(value: str, code: str) -> None:
    ctx = make_ctx(
        PROFILE,
        sync=(r"C:\Sync\One", r"C:\Sync\Parent\Child"),
        tool=(r"C:\tools\whereismygb-data",),
    )
    key, got, _why = check_untrusted(value, ctx.templates)
    assert key is None
    assert got == code


def test_untrusted_value_accepted() -> None:
    key, code, _ = check_untrusted(r"D:\build\cache", make_ctx(PROFILE).templates)
    assert key == r"d:\build\cache" and code == ""


def test_unavailable_known_folder_fails() -> None:
    ctx = make_ctx(PROFILE)
    known = dict(ctx.templates.known)
    del known["LocalAppData"]
    from dataclasses import replace

    tctx = replace(ctx.templates, known=known)
    out = resolve(parse_pattern("${LOCALAPPDATA}/x"), tctx)
    assert isinstance(out, TemplateFailure) and out.code == "unavailable"


def test_any_prefix_patterns() -> None:
    p = parse_pattern("**/resources/app", allow_double_star=True, allow_any_prefix=True)
    assert p.template.kind == "any" and p.segments == ("resources", "app")
    with pytest.raises(PatternError):
        parse_pattern("**", allow_any_prefix=True)
    with pytest.raises(PatternError):
        parse_pattern("**/x")  # not allowed outside exclude_ancestors


def test_string_key_never_touches_the_file_system() -> None:
    assert (
        keys.string_key(r"C:\Users\Alice\OneDrive\바탕 화면")
        == r"c:\users\alice\onedrive\바탕 화면"
    )
    assert keys.string_key("c:/a/b/../c/") == r"c:\a\c"
    assert keys.string_key("C:") is None
    assert keys.string_key(r"\\?\C:\x") is None
    assert keys.ancestor_keys(r"c:\a\b") is not None
    assert list(keys.ancestor_keys(r"c:\a\b")) == [r"c:\a", "c:\\"]


def test_gather_context_uses_the_providers(monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    from whereismygb.core import appdirs
    from whereismygb.rules import context

    monkeypatch.setattr(context, "sync_roots_provider", lambda: [r"C:\Sync\Drop", "relative"])
    dirs = appdirs.resolve_dirs()
    ctx = context.gather_context(dirs=dirs, now_ns=123)
    profile = keys.string_key(os.environ["USERPROFILE"])
    assert ctx.profile_key == profile
    assert ctx.profiles_dir_key == keys.parent_key(profile or "")
    assert ctx.now_ns == 123
    assert r"c:\sync\drop" in ctx.sync_root_keys
    # Mixed case on purpose: os.environ is case-insensitive on Windows, a dict copy is not.
    assert keys.string_key(os.environ["OneDrive"]) in ctx.sync_root_keys  # noqa: SIM112
    assert keys.string_key(str(dirs.data)) in ctx.tool_dir_keys
    assert ctx.templates.user_env["TEMP"].endswith(r"AppData\Local\Temp")
