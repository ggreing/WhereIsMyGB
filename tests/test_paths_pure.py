"""Pure string helpers of ``core.paths`` (no filesystem access; run on every OS)."""

from __future__ import annotations

import sys

import pytest

from storage_advisor.core import paths
from storage_advisor.core.paths import (
    _posix_is_same_or_ancestor,
    _posix_join,
    _posix_to_extended,
    _win_from_extended,
    _win_is_same_or_ancestor,
    _win_is_unc,
    _win_join,
    _win_strip_trailing,
    _win_to_extended,
)
from storage_advisor.platform._win32 import api_path


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        ("c:\\temp", "c:\\temp", True),
        ("c:\\temp", "c:\\temp\\x", True),
        ("c:\\temp\\", "c:\\temp\\x\\y", True),
        ("c:\\temp", "c:\\temp2", False),
        ("c:\\temp\\x", "c:\\temp", False),
        ("c:\\", "c:\\anything\\deep", True),
        ("c:\\", "c:\\", True),
        ("c:\\a", "d:\\a", False),
        ("c:/a", "c:\\a\\b", True),
        ("\\\\srv\\share", "\\\\srv\\share\\x", True),
        ("\\\\srv\\share", "\\\\srv\\share2", False),
        ("", "c:\\a", False),
        ("c:\\a", "", False),
    ],
)
def test_win_is_same_or_ancestor(a: str, b: str, expected: bool) -> None:
    assert _win_is_same_or_ancestor(a, b) is expected


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        ("/", "/usr", True),
        ("/", "/", True),
        ("/usr", "/usr/lib", True),
        ("/usr/", "/usr/lib", True),
        ("/usr", "/usr2", False),
        ("/usr/lib", "/usr", False),
        ("", "/usr", False),
    ],
)
def test_posix_is_same_or_ancestor(a: str, b: str, expected: bool) -> None:
    assert _posix_is_same_or_ancestor(a, b) is expected


def test_win_join() -> None:
    assert _win_join("C:\\", "Users") == "C:\\Users"
    assert _win_join("C:\\Users", "a") == "C:\\Users\\a"
    assert _win_join("\\\\srv\\share", "x") == "\\\\srv\\share\\x"
    assert _win_join("", "x") == "x"


def test_posix_join() -> None:
    assert _posix_join("/", "usr") == "/usr"
    assert _posix_join("/usr", "lib") == "/usr/lib"
    assert _posix_join("", "x") == "x"


@pytest.mark.parametrize(
    ("p", "expected"),
    [
        ("\\\\server\\share", True),
        ("//server/share", True),
        ("\\\\?\\UNC\\server\\share", True),
        ("\\\\?\\unc\\server\\share", True),
        ("\\\\?\\C:\\x", False),
        ("\\\\.\\C:", False),
        ("C:\\x", False),
        ("\\x", False),
        ("\\\\", False),
    ],
)
def test_win_is_unc(p: str, expected: bool) -> None:
    assert _win_is_unc(p) is expected


def test_win_extended_round_trip() -> None:
    assert _win_to_extended("C:\\a") == "\\\\?\\C:\\a"
    assert _win_to_extended("C:/a/b") == "\\\\?\\C:\\a\\b"
    assert _win_to_extended("\\\\srv\\share\\a") == "\\\\?\\UNC\\srv\\share\\a"
    assert _win_to_extended("\\\\?\\C:\\a") == "\\\\?\\C:\\a"
    assert _win_to_extended("\\\\.\\C:") == "\\\\.\\C:"
    for p in ("C:\\a", "C:\\", "\\\\srv\\share\\a"):
        assert _win_from_extended(_win_to_extended(p)) == p
    assert _win_from_extended("C:\\plain") == "C:\\plain"


@pytest.mark.parametrize("p", ["a\\b", "C:a", "\\a", ""])
def test_win_to_extended_rejects_relative(p: str) -> None:
    with pytest.raises(ValueError, match="not an absolute path"):
        _win_to_extended(p)


def test_posix_to_extended() -> None:
    assert _posix_to_extended("/a") == "/a"
    with pytest.raises(ValueError, match="not an absolute path"):
        _posix_to_extended("a")


@pytest.mark.parametrize(
    ("p", "expected"),
    [
        ("C:\\", "C:\\"),
        ("C:/", "C:\\"),
        ("C:", "C:\\"),
        ("C:\\a\\", "C:\\a"),
        ("C:\\a\\\\", "C:\\a"),
        ("\\\\srv\\share\\", "\\\\srv\\share"),
        ("C:\\a", "C:\\a"),
    ],
)
def test_win_strip_trailing(p: str, expected: str) -> None:
    assert _win_strip_trailing(p) == expected


def test_api_path_keeps_extended_and_device_prefixes() -> None:
    assert api_path("\\\\?\\C:\\a") == "\\\\?\\C:\\a"
    assert api_path("//?/C:/a") == "\\\\?\\C:\\a"
    assert api_path("\\\\.\\PhysicalDrive0") == "\\\\.\\PhysicalDrive0"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows path semantics")
def test_api_path_prefixes_absolute_paths() -> None:
    assert api_path("C:\\a\\..\\b") == "\\\\?\\C:\\b"
    assert api_path("C:/a/b") == "\\\\?\\C:\\a\\b"
    assert api_path("\\\\srv\\share\\x") == "\\\\?\\UNC\\srv\\share\\x"


def test_key_from_canonical_matches_platform() -> None:
    key = paths.key_from_canonical("C:\\Users\\ÄBC")
    if sys.platform == "linux":
        assert key == "C:\\Users\\ÄBC"
    else:
        assert key == "c:\\users\\äbc"


def test_public_dispatch_is_consistent() -> None:
    if sys.platform == "win32":
        assert paths.join("C:\\", "x") == "C:\\x"
        assert paths.is_unc("\\\\srv\\share")
        assert paths.to_extended("C:\\x") == "\\\\?\\C:\\x"
        assert paths.from_extended("\\\\?\\UNC\\srv\\s") == "\\\\srv\\s"
        assert paths.is_same_or_ancestor("c:\\a", "c:\\a\\b")
    else:
        assert paths.join("/", "x") == "/x"
        assert not paths.is_unc("\\\\srv\\share")
        assert paths.to_extended("/x") == "/x"
        assert paths.from_extended("\\\\?\\C:\\x") == "\\\\?\\C:\\x"
        assert paths.is_same_or_ancestor("/a", "/a/b")
        assert not paths.is_same_or_ancestor("/a", "/ab")
