"""Display grades and explanation texts (``session.explain``) and small ``session.space``
helpers. Pure: findings are built by hand."""

from __future__ import annotations

import dataclasses
import sqlite3
import sys
import types
from pathlib import Path

import pytest

from fixtures.drive_db import write_tree
from fixtures.system import make_ctx
from fixtures.trees import TreeBuilder
from storage_advisor.rules.loader import load_builtin_rules
from storage_advisor.rules.model import Localized
from storage_advisor.session import drives as session_drives
from storage_advisor.session import space as space_mod
from storage_advisor.session.explain import (
    Grade,
    block_text,
    category_of,
    explain_file,
    explain_finding,
    grade_for,
    grade_label,
)
from storage_advisor.store.queries import FindingRow
from storage_advisor.trash.model import Reason
from storage_advisor.trash.service import Excluded

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows paths and catalog")

RULES = {r.id: r for r in load_builtin_rules() if "windows" in r.platforms}


def row(path: str, **kw: object) -> FindingRow:
    base: dict[str, object] = {
        "id": 1,
        "target_kind": "dir",
        "target_id": 1,
        "path": path,
        "source": "rule",
        "rule_ids": (),
        "risk": "review",
        "action": "trash",
        "selectable": True,
        "default_selected": False,
        "sync_root": False,
        "bulk_ok": False,
        "reclaim_alloc": 1,
        "shared_alloc": 0,
        "block_reason": None,
    }
    base.update(kw)
    return FindingRow(**base)  # type: ignore[arg-type]


def key(path: str) -> str:
    return path.casefold()


@pytest.mark.parametrize(
    ("source", "risk", "grade"),
    [
        ("structural", "never", Grade.DANGER),
        ("protected", "never", Grade.DANGER),
        ("rule", "never", Grade.DANGER),
        ("rule", "safe", Grade.SAFE),
        ("rule", "likely_safe", Grade.SAFE),
        ("rule", "review", Grade.CHECK),
        ("unmatched", "review", Grade.CHECK),
        ("file", None, Grade.CHECK),
    ],
)
def test_grade_mapping(source: str, risk: str | None, grade: Grade) -> None:
    assert grade_for(source, risk) is grade


def test_grade_labels() -> None:
    assert [grade_label(g, "ko") for g in Grade] == ["안전", "확인 필요", "위험"]
    assert [grade_label(g, "en") for g in Grade] == ["Safe", "Needs a look", "Don't touch"]


def test_categories() -> None:
    s = {"source": "structural", "risk": "never", "action": "explain_only"}
    p = {"source": "protected", "risk": "never", "action": "explain_only"}
    assert category_of(row("C:\\ProgramData", **s), "c:\\programdata") == "program_data"
    assert category_of(row("C:\\Windows", **s), "c:\\windows") == "windows"
    assert category_of(row("C:\\Program Files", **s), "c:\\program files") == "program_files"
    assert category_of(row("C:\\Users", **s), "c:\\users") is None
    assert category_of(row("C:\\", **s), "c:\\") is None
    assert category_of(row("D:\\x\\y", **s), "d:\\x\\y") is None
    assert category_of(row("D:\\Program Files", **p), "d:\\program files") == "program_files"
    assert category_of(row("D:\\$Recycle.Bin", **p), "d:\\$recycle.bin") == "system"
    pc = row(r"C:\ProgramData\Package Cache", block_reason="protected:system", **p)
    assert category_of(pc, key(pc.path)) == "package_cache"
    vault = row(r"C:\x\NPKI", block_reason="protected:credentials", **p)
    assert category_of(vault, key(vault.path)) == "credentials"
    never = row(r"C:\x\vault", block_reason="rule:never", **p)
    assert category_of(never, key(never.path)) == "protected"
    assert category_of(row(r"C:\x\y"), "c:\\x\\y") is None


def test_block_texts() -> None:
    assert block_text("drive_root_child", "en") == "directly at the top of a drive"
    assert block_text("app_running", "en") == "application running"
    assert block_text("protected:whatever", "en") == "protected"
    assert block_text("brand_new_code", "en") == "brand new code"


def test_rule_texts_and_whys() -> None:
    nm = row(
        r"C:\work\shop\node_modules",
        rule_ids=("dev.node_modules",),
        risk="likely_safe",
        sync_root=True,
    )
    e = explain_finding(nm, key=key(nm.path), rules=RULES, lang="en", movable=True, block=None)
    assert e.title.endswith("· shop")
    assert "can be recreated" in e.why and "cloud sync folder" in e.why
    # A project folder that is not where the rule's names say: the plain rule name.
    odd = dataclasses.replace(nm, path=r"C:\node_modules_copy")
    e2 = explain_finding(odd, key=key(odd.path), rules=RULES, lang="en", movable=False, block="x")
    assert e2.title == RULES["dev.node_modules"].name.en
    assert "can't move it now: x" in e2.how
    review = row(r"C:\Users\a\Downloads\setup.exe", rule_ids=("downloads.installers",))
    e3 = explain_finding(review, key="k", rules=RULES, lang="en", movable=True, block=None)
    assert "may hold something you still need" in e3.why
    never = row(r"C:\x\v", rule_ids=("me.never",), risk="never", action="explain_only")
    rules = {**RULES, "me.never": dataclasses.replace(RULES["dev.pycache"], id="me.never")}
    e4 = explain_finding(never, key="k", rules=rules, lang="en", movable=False, block=None)
    assert "protected list" in e4.why


def test_rule_without_note_and_unknown_rules() -> None:
    bare = dataclasses.replace(RULES["dev.pycache"], regeneration_note=Localized(""))
    f = row(r"C:\p\__pycache__", rule_ids=("dev.pycache",), risk="safe")
    e = explain_finding(
        f, key="k", rules={"dev.pycache": bare}, lang="en", movable=True, block=None
    )
    assert e.how.startswith("Check it to move it") and "Afterwards" not in e.how
    gone = row(r"C:\p\thing", rule_ids=("gone.rule",))
    e2 = explain_finding(gone, key="k", rules=RULES, lang="ko", movable=False, block=None)
    assert e2.description == "gone.rule" and "다시 스캔" in e2.how
    unmatched = row(r"C:\data\big", source="unmatched", block_reason="incomplete_listing")
    e3 = explain_finding(unmatched, key="k", rules=RULES, lang="en", movable=False, block="y")
    assert "can't move it now: y" in e3.how and "File Explorer" in e3.how


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("a.MKV", "Video file"),
        ("w.iso", "Disk image"),
        ("b.7z", "Compressed archive"),
        ("s.msi", "Installer"),
        ("x.bak", "Backup file"),
        ("m.dmp", "Memory dump"),
        ("noext", "Large file"),
    ],
)
def test_file_kinds(name: str, kind: str) -> None:
    e = explain_file(rf"D:\stuff\{name}", "en")
    assert (e.title, e.description) == (name, kind)
    assert "stuff" in e.what


def test_file_without_folder() -> None:
    assert explain_file("x.bin", "en").title == "x.bin"


# --- small space helpers ----------------------------------------------------------------------


def test_drive_label_of_a_folder_without_a_letter() -> None:
    fake = types.SimpleNamespace(root="/home/me")
    assert space_mod._drive_of(fake) == "/home/me"  # type: ignore[arg-type]


def test_exclusions_ignore_other_scans_and_bad_handles() -> None:
    plan = types.SimpleNamespace(
        scan=types.SimpleNamespace(scan_uid="abcdef0123"),
        excluded=[
            Excluded("abcdef:7", None, Reason.APP_RUNNING),
            Excluded("abcdef:x", None, Reason.BAD_HANDLE),
            Excluded("zzzzzz:1", None, Reason.SCAN_NOT_CURRENT),
        ],
    )
    got = space_mod._exclusions(plan)  # type: ignore[arg-type]
    assert list(got) == [7]


def test_file_findings_cover_no_subtree() -> None:
    f = row(r"C:\x\a.vhdx", target_kind="file", source="protected")
    assert space_mod._covers_subtree(f, "c:\\x\\a.vhdx") is False
    assert space_mod._relative(r"C:\a", r"D:\b") == r"D:\b"


def test_current_drive_scans_query_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = tmp_path / "scan.db"
    b = TreeBuilder("C:\\")
    b.f("x.bin")
    write_tree(db, b.build(), make_ctx(r"C:\Users\alice", scan_root="C:\\"), [])

    def broken(*_a: object) -> object:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(session_drives.queries, "current_scan", broken)
    assert session_drives.current_drive_scans(db, ["C:\\"]) == {}
