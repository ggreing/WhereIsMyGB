"""GUI view models and folder suggestions, without Qt (DESIGN §10.5).

The safety rules of the results page live in ``gui.presenter.ResultsModel``: only items
of the ``clean`` pool are checkable, the default selection is the plan's (SAFE
default-selected ``bulk_ok`` items), a group click only adds ``bulk_ok`` items, REVIEW
items need an explicit click, and nothing excluded or protected can ever be checked.
"""

from __future__ import annotations

import dataclasses
import sys
from pathlib import Path

import pytest

from fixtures.gui import ROOT, UID, FakeBackend, finding, results_data
from fixtures.trash import NOW_S
from storage_advisor.core.models import DriveType, ScanProgress
from storage_advisor.doctor.checks import Check, DoctorReport, Status
from storage_advisor.gui import backend as gui_backend
from storage_advisor.gui.backend import CleanStatus, ExecutionReport, Suggestion
from storage_advisor.gui.presenter import (
    BLOCKED_ROWS_SHOWN,
    ExecutionView,
    ResultsModel,
    RowKind,
    block_text,
    capacity_line,
    count_text,
    diagnostics_rows,
    diagnostics_summary,
    history_rows,
    outcome_label,
    progress_lines,
    storage_sense_line,
    suggestion_label,
    warning_text,
)
from storage_advisor.platform.recycle import StorageSense
from storage_advisor.session.clean import CleanSummary
from storage_advisor.trash.history import History, HistoryEntry
from storage_advisor.trash.model import ItemResult, Outcome, Reason
from storage_advisor.trash.service import Excluded, VolumePlan

OK = CleanStatus(platform_ok=True, elevated=False)


def model(lang: str = "en", status: CleanStatus = OK, **kw: object) -> ResultsModel:
    return ResultsModel(results_data(**kw), lang, status)  # type: ignore[arg-type]


# --- what may be checked ------------------------------------------------------------------------


def test_default_selection_is_the_plans_safe_items_only() -> None:
    m = model()
    assert m.selected == frozenset({1, 2})
    rows = {r.finding_id: r for g in m.groups for r in g.rows if r.finding_id is not None}
    assert rows[4].risk == "review" and not m.is_checked(4)
    assert rows[5].risk == "review" and not m.is_checked(5)
    assert not m.is_checked(3)  # LIKELY SAFE but not default-selected


def test_excluded_and_protected_rows_are_never_checkable() -> None:
    m = model()
    kinds = {g.key: {r.kind for r in g.rows} for g in m.groups}
    assert kinds["excluded"] == {RowKind.EXCLUDED}
    assert kinds["blocked"] == {RowKind.BLOCKED}
    for g in m.groups:
        for r in g.rows:
            assert r.checkable is (r.kind is RowKind.ITEM)
    blocked = {r.key for r in m.group("blocked").rows}  # type: ignore[union-attr]
    assert f"{UID[:6]}:7" in blocked and f"{UID[:6]}:8" in blocked and f"{UID[:6]}:9" in blocked
    # native-command findings go to the commands list, admin-only ones to the exclusions
    assert f"{UID[:6]}:10" not in blocked and f"{UID[:6]}:11" not in blocked
    excluded = {r.key: r for r in m.group("excluded").rows}  # type: ignore[union-attr]
    assert "application running" in excluded[f"{UID[:6]}:6"].reason
    assert "cleanmgr" in excluded[f"{UID[:6]}:11"].reason
    # finding ids outside the pool (excluded 6, protected 7, structural 8) cannot be set
    for fid in (6, 7, 8, 9, 10, 11, 999):
        assert m.set_checked(fid, True) is False
        assert not m.is_checked(fid)
    assert m.selected == frozenset({1, 2})


def test_group_click_adds_bulk_items_only_then_clears_everything() -> None:
    m = model()
    m.clear()
    m.toggle_group("g2")  # LIKELY SAFE (bulk) + REVIEW (not bulk)
    assert m.selected == frozenset({3})
    assert m.group_state("g2") == "some"
    assert m.set_checked(4, True)  # an explicit click on the REVIEW item
    assert m.group_state("g2") == "all"
    m.toggle_group("g2")  # bulk items all checked: the click clears the whole group
    assert m.selected == frozenset()
    m.toggle_group("g3")  # REVIEW only: no group checkbox, nothing happens
    m.toggle_group("nope")
    assert m.selected == frozenset()
    assert not m.group("g3").checkable  # type: ignore[union-attr]
    assert m.group_state("g3") == "none" and m.group_state("nope") == "none"


def test_reset_clear_and_selection_order() -> None:
    m = model()
    m.set_checked(5, True)
    m.set_checked(3, True)
    assert m.selected_handles() == [f"{UID[:6]}:{i}" for i in (1, 2, 3, 5)]
    m.set_checked(1, False)
    assert 1 not in m.selected
    m.reset()
    assert m.selected == frozenset({1, 2})
    m.clear()
    assert m.selected_items() == [] and m.selected_bytes == 0


def test_verdicts_are_shown_as_given() -> None:
    m = model()
    badges = {r.finding_id: r.badge for g in m.groups for r in g.rows if r.finding_id}
    assert badges == {1: "SAFE", 2: "SAFE", 3: "LIKELY SAFE", 4: "REVIEW", 5: "REVIEW"}
    assert m.groups[0].title == "SAFE · Python bytecode cache (__pycache__) (g1)"
    assert m.groups[0].rows[0].path == "a\\__pycache__"  # relative to the scan root
    assert m.groups[0].rows[0].full_path == f"{ROOT}\\a\\__pycache__"


def test_summary_and_selection_text_en_ko() -> None:
    m = model()
    assert m.summary_text() == "4.9 KB can be cleaned: 3 safe, 2 to review"
    assert m.selection_text() == "Selected: 2 items, about 2.0 KB freed"
    k = model("ko")
    assert k.summary_text() == "정리 가능 4.9 KB — 안전 3개, 검토 필요 2개"
    assert k.selection_text() == "선택: 2개, 확보 예상 2.0 KB"
    assert "C:\\work" in k.scan_text()
    empty = dataclasses.replace(
        results_data(), plan=dataclasses.replace(results_data().plan, groups=[])
    )
    assert (
        ResultsModel(empty, "ko", OK).summary_text() == "휴지통으로 옮길 수 있는 항목이 없습니다."
    )


def test_commands_are_text_only() -> None:
    m = model()
    assert [c.command for c in m.commands] == ["docker system prune"]
    assert m.commands[0].size == 7000


def test_untrusted_names_are_cleaned() -> None:
    data = results_data()
    bad = finding(
        7,
        f"{ROOT}\\evil\u202egpj.exe",
        source="protected",
        rule_ids=(),
        risk="never",
        selectable=False,
        block_reason="protected:credentials",
    )
    data = dataclasses.replace(data, findings=[bad, *data.findings[1:]])
    m = ResultsModel(data, "en", OK)
    row = next(r for r in m.group("blocked").rows if r.key.endswith(":7"))  # type: ignore[union-attr]
    assert "\u202e" not in row.path and "?" in row.path


# --- banners and the confirmation -----------------------------------------------------------


def test_banners_disable_moving() -> None:
    assert model().can_clean
    assert model().banners() == []
    elevated = model(status=CleanStatus(True, True))
    assert not elevated.can_clean
    assert [b.level for b in elevated.banners()] == ["error"]
    assert "administrator" in elevated.banners()[0].text
    other = model(status=CleanStatus(False, False))
    assert not other.can_clean and "Windows only" in other.banners()[0].text
    stale = model(stale=True)
    assert not stale.can_clean and "30 h old" in stale.banners()[0].text
    notes = dataclasses.replace(results_data(), partial=True, warnings=("data\u0007 folder",))
    texts = [b.text for b in ResultsModel(notes, "en", OK).banners(recoverable_days=1)]
    assert "Some folders could not be read" in texts[0]
    assert texts[1] == "data? folder"
    assert "after 1 day(s)" in texts[2]


def test_confirm_content() -> None:
    m = model()
    m.set_checked(4, True)  # one REVIEW item, checked explicitly
    content = m.confirm([VolumePlan("C:\\", 1024**3, 0, 3, 3000)], recoverable_days=1)
    assert content.title == "Move to the Recycle Bin?"
    assert content.headline == "3 items will be moved to the Recycle Bin."
    # Two labelled quantities: the Recycle Bin size (max of logical and allocated, as
    # stadv clean's confirmation; big batch and capacity use it) and the space expected to
    # be freed, which is the results page's "Selected" figure.
    assert m.selection_text() == "Selected: 3 items, about 2.9 KB freed"
    bin_size, freed = content.sizes
    assert bin_size.startswith("Size in the Recycle Bin: 12.0 KB (counts against its size")
    assert freed.startswith('Expected to free: about 2.9 KB (the "Selected" total')
    assert any("dev.pycache" in line and "2 items, 8.0 KB" in line for line in content.lines)
    assert any("REVIEW  dev.node_modules" in line for line in content.lines)
    assert content.volumes == (
        "Recycle Bin C:\\: limit 1.0 GB, 0 B in use -> 3 items (2.9 KB) can move now",
    )
    notes = " ".join(content.notes)
    assert "restore them from the Recycle Bin" in notes
    assert "1 REVIEW item(s)" in notes
    assert "Storage Sense empties the Recycle Bin after 1 day(s)" in notes
    assert not content.big_batch
    assert content.cancel_label == "Cancel"
    plain = model("ko").confirm([], None)
    assert "저장소 센스" not in " ".join(plain.notes) and "REVIEW" not in " ".join(plain.notes)
    assert plain.headline == "2개를 휴지통으로 옮깁니다."
    assert plain.sizes[0].startswith("휴지통에 들어갈 크기: 8.0 KB")
    assert plain.sizes[1].startswith("확보 예상: 약 2.0 KB")
    assert model("ko").selection_text() == "선택: 2개, 확보 예상 2.0 KB"


def test_big_batch_needs_acknowledgement() -> None:
    content = model(big=True).confirm([], None)
    assert content.big_batch and "large batch" in content.acknowledge


def test_capacity_lines() -> None:
    over = VolumePlan("C:\\", 1000, 900, 1, 50, 2, 500, Reason.BIN_CAPACITY)
    assert "over the limit" in capacity_line(over, "en")
    refused = VolumePlan(None, over_items=2, over_bytes=10, reason=Reason.SUBST)
    assert "cannot be recycled: SUBST drive" in capacity_line(refused, "en")


def test_block_texts() -> None:
    f = finding(
        1,
        "C:\\x",
        source="protected",
        risk="never",
        selectable=False,
        block_reason="protected:wallet",
    )
    assert block_text(f, "ko") == "보호 항목 (지갑 또는 비밀번호 관리자)"
    odd = dataclasses.replace(f, block_reason="protected:new_kind")
    assert block_text(odd, "en") == "protected (new kind)"
    assert block_text(dataclasses.replace(f, block_reason="cloud_placeholder"), "en") == (
        "cloud-only file"
    )
    assert block_text(dataclasses.replace(f, block_reason=None), "en") == "protected"
    s = dataclasses.replace(f, source="structural", block_reason=None)
    assert "structural" in block_text(s, "en")
    explain = finding(2, "C:\\y", risk="review", action="explain_only", selectable=False)
    assert "explained only" in block_text(explain, "en")
    other = finding(3, "C:\\z", risk="review", selectable=False, block_reason="weird")
    assert block_text(other, "en") == "not selectable"


def test_blocked_rows_are_capped() -> None:
    data = results_data()
    many = [
        finding(
            1000 + i,
            f"{ROOT}\\p{i}",
            source="protected",
            rule_ids=(),
            risk="never",
            selectable=False,
            block_reason="protected:system",
        )
        for i in range(BLOCKED_ROWS_SHOWN + 5)
    ]
    m = ResultsModel(dataclasses.replace(data, findings=data.findings + many), "en", OK)
    blocked = m.group("blocked")
    assert blocked is not None and len(blocked.rows) == BLOCKED_ROWS_SHOWN
    assert blocked.hidden == 5 + 3  # the three of the fixture are counted too


def test_sync_root_items_are_not_opened() -> None:
    data = results_data()
    g = data.plan.groups[0]
    p = g.items[0]
    f = dataclasses.replace(p.item.target.finding, sync_root=True)
    t = dataclasses.replace(p.item.target, finding=f)
    g.items[0] = dataclasses.replace(p, item=dataclasses.replace(p.item, target=t))
    m = ResultsModel(data, "en", OK)
    row = m.groups[0].rows[0]
    assert row.raw_path is None and "sync folder" in row.reason


# --- progress, execution, history, diagnostics -----------------------------------------------


def test_progress_lines() -> None:
    p = ScanProgress(1200, 34000, 0, 5 * 1024**2, 0, 2.0, current="C:\\" + "x" * 200)
    counts, speed, current = progress_lines(p, "en")
    assert counts == "1,200 folders, 34,000 files, 5.0 MB"
    assert speed == "17,600 entries/s, 2 s"
    assert len(current) <= 90 and "..." in current
    assert progress_lines(ScanProgress(0, 0, 0, 0, 0, 0.0), "ko")[1] == "초당 0개, 0초 경과"


def test_execution_view() -> None:
    data = results_data()
    it = data.plan.groups[0].items[0].item
    view = ExecutionView("en", total=3)
    row = view.add(ItemResult(it, Outcome.RECYCLED, recycle_path="C:\\$Recycle.Bin\\S\\$R1"))
    assert row.ok and row.label == "Moved" and not row.alarm and not row.unfinished
    bad = view.add(ItemResult(it, Outcome.REFUSED, Reason.IDENTITY_CHANGED, "x"))
    assert not bad.ok and "file ID differs" in bad.reason
    assert view.progress_text() == "2 of 3 done" and view.done == 2
    summary = CleanSummary(
        (
            ItemResult(it, Outcome.RECYCLED),
            ItemResult(it, Outcome.REFUSED, Reason.IDENTITY_CHANGED),
        )
    )
    report = ExecutionReport(summary, [Excluded("abcdef:9", "C:\\x", Reason.APP_RUNNING, "a")])
    extra = view.finish(report)
    assert [r.label for r in extra] == ["Not included"]
    lines = view.summary_lines(report)
    assert lines[0].startswith("Moved 1 of 3 to the Recycle Bin")
    assert "2 item(s) were not moved" in lines[1]
    assert "restore them from the Recycle Bin" in lines[2]
    assert not view.alarm and not view.unfinished and view.banners() == []
    assert view.stopped_lines() == [
        "The move stopped after 2 of 3 item(s).",
        "To undo, restore them from the Recycle Bin.",
    ]
    assert view.summary_lines(ExecutionReport(CleanSummary(()))) == [
        "Moved 0 of 0 to the Recycle Bin (0 B)."
    ]
    assert outcome_label("weird", "en") == "WEIRD"
    assert outcome_label("permanent", "ko") == "영구 삭제됨"


def test_unfinished_items_are_not_called_permanent_deletes() -> None:
    it = results_data().plan.groups[0].items[0].item
    view = ExecutionView("en", total=4)
    gone = view.add(
        ItemResult(it, Outcome.TIMEOUT, Reason.TIMEOUT, "no answer", target_present=False)
    )
    assert gone.unfinished and not gone.alarm and gone.label == "Timed out"
    assert "check the Recycle Bin" in gone.reason
    assert view.unfinished and not view.alarm
    assert [b.text for b in view.banners()] == [
        "The operation did not finish and the item may have left its folder: check the Recycle Bin."
    ]
    still = view.add(ItemResult(it, Outcome.INTERRUPTED, Reason.INTERRUPTED, target_present=True))
    assert not still.unfinished and not still.alarm  # the target is still in place
    unknown = view.add(ItemResult(it, Outcome.INTERRUPTED))
    assert (
        unknown.unfinished and unknown.reason == "may have left its folder: check the Recycle Bin"
    )
    perm = view.add(ItemResult(it, Outcome.PERMANENT, Reason.PERMANENT_DELETE))
    assert perm.alarm and view.alarm
    assert [b.level for b in view.banners()] == ["error", "error"]
    assert "deleted permanently" in view.banners()[0].text
    # the summary used by the CLI order of checks agrees
    timeout = ItemResult(it, Outcome.TIMEOUT, target_present=False)
    s = CleanSummary((timeout,))
    assert s.unfinished and not s.alarm


def test_warning_texts() -> None:
    assert warning_text("subst_drive", "X: is a SUBST drive", "ko") == (
        "SUBST 드라이브입니다. 실제 폴더를 스캔했습니다."
    )
    assert warning_text("new_code", "bad\u0007 thing", "ko") == "bad? thing"


def test_history_and_storage_sense_rows() -> None:
    e = HistoryEntry(NOW_S, "abcdef:1", "C:\\a", "refused", "changed", 10, (), None, None)
    o = HistoryEntry(NOW_S, "abcdef:2", "C:\\b", "interrupted", "orphaned", 0, (), None, None)
    u = HistoryEntry(NOW_S, "abcdef:3", "C:\\c", "recycled", "custom", 0, (), "C:\\$R", False)
    rows = history_rows(History([e, o, u], 0), "en")
    assert rows[0].outcome == "Refused (changed since the scan)"
    assert rows[1].outcome == "Interrupted (interrupted - check the Recycle Bin)"
    assert rows[2].outcome == "Moved (custom)" and rows[2].in_bin == "no"
    assert rows[0].in_bin == "-" and rows[0].bin_path == "-"
    assert storage_sense_line(None, "en") == "Storage Sense: unknown"
    assert (
        storage_sense_line(StorageSense(True, 1), "ko") == "저장소 센스: 켜짐, 1일 후 휴지통 비움"
    )


def test_diagnostics_rows() -> None:
    report = DoctorReport(
        [
            Check("os", "system", Status.OK, "OS", "Windows"),
            Check("lock", "data", Status.WARN, "Lock", "busy", "wait"),
        ]
    )
    rows = diagnostics_rows(report, "en")
    assert [r[0] for r in rows] == ["System", "stadv data"]
    assert rows[1][1] == [("WARN", "Lock", "busy", "wait")]
    assert diagnostics_summary(report, "en") == "1 OK, 1 WARN, 0 FAIL, 0 INFO"


def test_small_texts() -> None:
    assert count_text("en", 1) == "1 item" and count_text("ko", 4) == "4개"
    assert (
        suggestion_label(Suggestion("profile", "C:\\x"), "ko") == "내 프로필 전체 (OneDrive 제외)"
    )


# --- folder suggestions -------------------------------------------------------------------------


def _fixed(root: str) -> DriveType:
    return DriveType.FIXED


@pytest.mark.skipif(sys.platform != "win32", reason="Windows paths")
def test_suggestions_skip_sync_roots_without_touching_them(monkeypatch: pytest.MonkeyPatch) -> None:
    profile = "C:\\Users\\me"
    monkeypatch.setenv("USERPROFILE", profile)
    monkeypatch.setattr(gui_backend.context, "sync_roots_provider", list)  # no registry roots
    env = {"OneDrive": f"{profile}\\OneDrive", "SystemDrive": "C:"}
    known = {"Downloads": f"{profile}\\OneDrive\\Downloads"}  # Known Folder Move
    seen: list[str] = []

    def isdir(path: str) -> bool:
        seen.append(path)
        return path != f"{profile}\\projects"

    out = gui_backend.suggest_folders(env, known=known, isdir=isdir, drive_type=_fixed)
    assert [s.key for s in out] == ["dev", "repos", "dev", "profile"]
    assert all("OneDrive" not in p for p in seen)  # never stat'ed
    assert [s.path for s in out][0] == "C:\\dev"
    # a registered sync root (registry) is honoured as well, and duplicates are dropped
    monkeypatch.setattr(gui_backend.context, "sync_roots_provider", lambda: ["C:\\dev"])
    out = gui_backend.suggest_folders(
        env, known={"Downloads": "C:\\dev"}, isdir=lambda p: True, drive_type=_fixed
    )
    assert "C:\\dev" not in [s.path for s in out]

    def broken(path: str) -> bool:
        raise OSError("denied")

    assert gui_backend.suggest_folders(env, known={}, isdir=broken, drive_type=_fixed) == []


@pytest.mark.skipif(sys.platform != "win32", reason="Windows paths")
def test_suggestions_skip_network_drives_and_the_onedrive_known_folder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    profile = "C:\\Users\\me"
    monkeypatch.setenv("USERPROFILE", profile)
    monkeypatch.setattr(gui_backend.context, "sync_roots_provider", list)
    known = {"Downloads": "Z:\\Downloads", "OneDrive": f"{profile}\\OD"}
    seen: list[str] = []
    types: list[str] = []

    def drive_type(root: str) -> DriveType:
        types.append(root)
        return DriveType.REMOTE if root.upper().startswith("Z") else DriveType.FIXED

    def isdir(path: str) -> bool:
        seen.append(path)
        return True

    out = gui_backend.suggest_folders({}, known=known, isdir=isdir, drive_type=drive_type)
    assert "Z:\\Downloads" not in seen and "Z:\\" in types  # dropped before any stat
    assert all(s.path != "Z:\\Downloads" for s in out)
    assert gui_backend.is_in_sync_root(f"{profile}\\OD\\x", gui_backend.sync_root_keys({}, known))
    removable = gui_backend.suggest_folders(
        {}, known={}, isdir=isdir, drive_type=lambda r: DriveType.REMOVABLE
    )
    assert removable == []


@pytest.mark.skipif(sys.platform != "win32", reason="Windows paths")
def test_location_problems() -> None:
    keys = ("c:\\users\\me\\onedrive",)
    lp = gui_backend.location_problem
    assert lp("\\\\server\\share\\x", sync_keys=keys, drive_type=_fixed) == "remote"
    assert lp("//server/share", sync_keys=keys, drive_type=_fixed) == "remote"
    assert lp("\\\\.\\C:\\x", sync_keys=keys, drive_type=_fixed) == "remote"
    mapped = lp("Z:\\work", sync_keys=keys, drive_type=lambda r: DriveType.REMOTE)
    assert mapped == "remote"
    assert lp("C:\\Users\\me\\OneDrive\\Docs", sync_keys=keys, drive_type=_fixed) == "sync_root"
    assert lp("C:\\dev", sync_keys=keys, drive_type=_fixed) is None


@pytest.mark.skipif(sys.platform != "win32", reason="Windows paths")
def test_is_in_sync_root() -> None:
    keys = gui_backend.sync_root_keys({"OneDrive": "C:\\Users\\me\\OneDrive"}, {})
    assert gui_backend.is_in_sync_root("C:\\Users\\me\\OneDrive\\Docs", keys)
    assert gui_backend.is_in_sync_root("c:\\users\\ME\\onedrive", keys)
    assert not gui_backend.is_in_sync_root("C:\\Users\\me\\OneDriveX", keys)
    assert not gui_backend.is_in_sync_root("C:\\dev", keys)
    assert gui_backend.is_in_sync_root("\\\\server\\share", keys)
    assert gui_backend.is_in_sync_root("relative\\path", keys)


def test_sync_root_keys_survive_a_registry_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken() -> list[str]:
        raise OSError("registry")

    monkeypatch.setattr(gui_backend.context, "sync_roots_provider", broken)
    assert gui_backend.sync_root_keys({}, {}) == ()


def test_known_folder_errors_are_tolerated(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken() -> dict[str, str]:
        raise OSError("shell")

    monkeypatch.setattr(gui_backend.context, "known_folders_provider", broken)
    monkeypatch.setattr(gui_backend.context, "sync_roots_provider", list)
    out = gui_backend.suggest_folders({}, isdir=lambda p: False, drive_type=_fixed)
    assert out == []


def test_document_locations(tmp_path: Path) -> None:
    from storage_advisor import __version__

    url = gui_backend.document_location("lgpl", frozen=False)
    assert url == (
        f"https://github.com/ggreing/storage-advisor/blob/v{__version__}/"
        "packaging/licenses/LGPL-3.0.txt"
    )
    assert "/blob/main/" not in gui_backend.document_location("notices")
    (tmp_path / "_internal" / "licenses").mkdir(parents=True)
    lgpl = tmp_path / "_internal" / "licenses" / "LGPL-3.0.txt"
    lgpl.write_text("LGPL", encoding="utf-8")
    roots = [tmp_path, tmp_path / "_internal"]
    assert gui_backend.document_location("lgpl", frozen=True, roots=roots) == str(lgpl)
    missing = gui_backend.document_location("notices", frozen=True, roots=roots, version="9.9")
    assert missing.endswith("/blob/v9.9/THIRD_PARTY_NOTICES.md")
    assert gui_backend.document_location("license", frozen=True).startswith("https://")


def test_fake_backend_matches_the_protocol() -> None:
    backend: gui_backend.Backend = FakeBackend()
    assert backend.clean_status().can_clean


def test_shutdown_block_registers_and_removes_one_reason() -> None:
    from storage_advisor.gui.shutdown import ShutdownBlock

    calls: list[tuple[object, ...]] = []
    block = ShutdownBlock(
        lambda hwnd, reason: calls.append(("create", hwnd, reason)) or 1,
        lambda hwnd: calls.append(("destroy", hwnd)) or 1,
    )
    assert block.enabled and not block.active
    block.stop()  # nothing registered: nothing called
    assert block.start(5, "moving") and block.active
    assert block.start(6, "again")  # replaces the first reason
    block.stop()
    block.stop()
    assert calls == [
        ("create", 5, "moving"),
        ("destroy", 5),
        ("create", 6, "again"),
        ("destroy", 6),
    ]
    calls.clear()
    refused = ShutdownBlock(lambda hwnd, reason: 0, lambda hwnd: calls.append(("x",)) or 0)
    assert not refused.start(5, "moving") and not refused.active
    refused.stop()
    assert calls == []
    off = ShutdownBlock.disabled()
    assert not off.enabled and not off.start(1, "moving") and not off.active
    assert not ShutdownBlock.load("offscreen").enabled
    # Only loaded, never called here.
    assert ShutdownBlock.load("windows").enabled is (sys.platform == "win32")


def test_move_mutex_creates_and_closes_one_named_mutex() -> None:
    from storage_advisor.gui.shutdown import MOVE_MUTEX_NAME, MoveMutex

    assert MOVE_MUTEX_NAME == "StorageAdvisor.MoveInProgress"  # the .iss uses it too
    calls: list[tuple[object, ...]] = []
    handles = iter((41, 42))
    mutex = MoveMutex(
        lambda name: calls.append(("create", name)) or next(handles),
        lambda handle: calls.append(("close", handle)) or 1,
    )
    assert mutex.enabled and not mutex.active and mutex.name == MOVE_MUTEX_NAME
    mutex.release()  # nothing held: nothing called
    assert mutex.acquire() and mutex.active
    assert mutex.acquire()  # a second acquire closes the first handle
    mutex.release()
    mutex.release()
    assert calls == [
        ("create", MOVE_MUTEX_NAME),
        ("close", 41),
        ("create", MOVE_MUTEX_NAME),
        ("close", 42),
    ]
    calls.clear()
    refused = MoveMutex(lambda name: 0, lambda handle: calls.append(("x",)) or 0)
    assert not refused.acquire() and not refused.active
    refused.release()
    assert calls == []
    off = MoveMutex.disabled()
    assert not off.enabled and not off.acquire() and not off.active
    assert not MoveMutex.load("offscreen").enabled
    # Only loaded, never called here.
    assert MoveMutex.load("windows").enabled is (sys.platform == "win32")


def test_query_end_session_is_refused_only_while_moving() -> None:
    import ctypes

    from storage_advisor.gui.shutdown import (
        NATIVE_WINDOW_MESSAGE,
        WM_QUERYENDSESSION,
        blocks_query_end_session,
        message_id,
    )

    reads: list[int] = []

    def read(address: int) -> int:
        reads.append(address)
        return WM_QUERYENDSESSION if address == 100 else 0x0010

    assert blocks_query_end_session(NATIVE_WINDOW_MESSAGE, 100, moving=True, read=read)
    assert not blocks_query_end_session(NATIVE_WINDOW_MESSAGE, 200, moving=True, read=read)
    assert not blocks_query_end_session(NATIVE_WINDOW_MESSAGE, 100, moving=False, read=read)
    assert not blocks_query_end_session(b"windows_dispatcher_MSG", 100, moving=True, read=read)
    assert not blocks_query_end_session(NATIVE_WINDOW_MESSAGE, 0, moving=True, read=read)
    assert reads == [100, 200]  # nothing is read unless a move runs
    # message_id reads MSG.message after the HWND, as laid out by Windows
    raw = (ctypes.c_size_t * 2)(0xDEAD, WM_QUERYENDSESSION)
    assert message_id(ctypes.addressof(raw)) == WM_QUERYENDSESSION
