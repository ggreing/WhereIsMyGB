"""GUI view models, theme, icons and folder suggestions, without Qt (DESIGN §10.5).

The safety rules of the results page live in ``gui.presenter.ResultsModel``: only movable
items (the scan's ``clean`` pool) can be checked, the default selection is the plan's
(pre-selected items), a CHECK item is only ever checked by its own click, bulk actions
(a grouped row, "select all safe") only add ``bulk_ok`` items, and nothing DANGER or
locked can ever be checked.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

from fixtures.gui import GB, UID_C, UID_D, FakeBackend, drive_choices, space_data
from fixtures.trash import NOW_S, item
from whereismygb.core.errors import WhereIsMyGBError
from whereismygb.core.models import DriveType, ScanProgress
from whereismygb.core.sizes import format_size
from whereismygb.doctor.checks import Check, DoctorReport, Status
from whereismygb.gui import backend as gui_backend
from whereismygb.gui import icons, theme
from whereismygb.gui.backend import CleanStatus, MoveReport, Suggestion
from whereismygb.gui.presenter import (
    LOW_SPACE_RATIO,
    ExecutionView,
    ResultsModel,
    ScanRunView,
    basename,
    capacity_problem,
    check_title,
    count_text,
    diagnostics_rows,
    diagnostics_summary,
    drive_cards,
    error_text,
    folder_target,
    history_rows,
    item_labels,
    outcome_label,
    reason_label,
    scan_targets,
    start_label,
    state_text,
    status_banners,
    storage_sense_line,
    suggestion_label,
    warning_text,
)
from whereismygb.platform.recycle import StorageSense
from whereismygb.session.clean import CleanSummary, MultiSummary, ScanRun
from whereismygb.session.explain import Grade
from whereismygb.session.space import Inside, InsideEntry
from whereismygb.trash.history import History, HistoryEntry
from whereismygb.trash.model import ItemResult, Outcome, Reason
from whereismygb.trash.service import Excluded, VolumePlan

OK = CleanStatus(platform_ok=True, elevated=False)


def model(lang: str = "en", status: CleanStatus = OK, **kw: object) -> ResultsModel:
    return ResultsModel(space_data(**kw), lang, status)  # type: ignore[arg-type]


def ids(*fids: int, uid: str = UID_C) -> set[str]:
    return {f"{uid}:{f}" for f in fids}


def row_key(m: ResultsModel, title: str) -> str:
    return next(r.key for r in m.rows if r.title == title)


# --- what may be checked ------------------------------------------------------------------------


def test_default_selection_is_the_plans_preselected_items_only() -> None:
    m = model()
    assert m.selected == m.initial == frozenset(ids(7, 8, 9))
    assert all(i.preselected and i.movable for i in m.selected_items())
    assert m.selected_bytes == 2 * 300 * 1024**2 + GB


def test_locked_rows_can_never_be_checked() -> None:
    m = model()
    for title in ("Cyberpunk 2077", "Windows system folder", "Hibernation file", "old-builds"):
        key = row_key(m, title)
        assert m.row_state(key) == "locked"
        assert m.toggle_row(key) is False
    sync = next(r for r in m.rows if r.items[0].block_code == "sync_root")
    assert m.row_state(sync.key) == "locked" and not m.toggle_row(sync.key)
    for i in m.view.items:
        if not i.movable:
            assert m.set_item(i.id, True) is False
    assert m.selected == m.initial
    # DANGER is never movable in the view, so nothing DANGER is ever selected
    assert not any(i.grade is Grade.DANGER for i in m.selected_items())


def test_check_items_are_checked_one_by_one() -> None:
    m = model()
    venv = row_key(m, "Python virtual environment · old-script")
    assert m.row_state(venv) == "none"
    assert m.toggle_row(venv) and m.is_checked(f"{UID_C}:5")
    assert m.row_state(venv) == "all"
    assert m.toggle_row(venv) and not m.is_checked(f"{UID_C}:5")
    # a grouped row of CHECK items: no bulk add (no dead check box: "pick"), members are
    # chosen one by one
    tox = row_key(m, "Tox environments")
    assert m.toggle_row(tox) is False and m.row_state(tox) == "pick"
    assert m.set_item(f"{UID_C}:10", True) and m.row_state(tox) == "some"
    assert m.toggle_row(tox) and m.row_state(tox) == "pick"  # clears the row
    detail = m.detail(tox)
    assert detail is not None and len(detail.members) == 2
    assert detail.group_hint.startswith("These items can't be picked all at once")


def test_a_group_with_one_remaining_check_member_is_not_toggled_in_bulk() -> None:
    m = model()
    tox = row_key(m, "Tox environments")
    m.mark_moved({f"{UID_C}:11"})  # one member left, a CHECK item (not bulk_ok)
    assert [i.id for i in m.movable(m.row(tox))] == [f"{UID_C}:10"]  # type: ignore[arg-type]
    assert m.toggle_row(tox) is False and not m.is_checked(f"{UID_C}:10")
    assert m.row_state(tox) == "pick"
    assert m.set_item(f"{UID_C}:10", True)  # still possible one by one


def test_safe_items_that_are_not_bulk_ok_are_picked_one_by_one() -> None:
    """SAFE grade but not ``bulk_ok`` (e.g. a likely-safe CACHEDIR.TAG folder): wording and
    bulk behaviour follow ``bulk_ok``, never the display grade (grades are unchanged)."""
    import dataclasses

    data = space_data()
    items = tuple(
        dataclasses.replace(i, bulk_ok=False, preselected=False) if i.id in ids(6, 7, 8) else i
        for i in data.view.items
    )
    m = ResultsModel(gui_backend.SpaceData(dataclasses.replace(data.view, items=items)), "en", OK)
    temp = row_key(m, "Temporary files")
    assert m.row(temp).grade is Grade.SAFE  # type: ignore[union-attr]
    assert m.row_state(temp) == "pick" and m.toggle_row(temp) is False
    detail = m.detail(temp)
    assert detail is not None and "need a look" not in detail.group_hint
    assert detail.group_hint.startswith("These items can't be picked all at once")
    m.clear()
    assert m.select_safe() == 1  # only the Chrome cache (bulk_ok)
    m.set_item(f"{UID_C}:6", True)  # SAFE, not bulk_ok: by hand
    content = m.confirm([], None)
    assert content.review_note == "Includes 1 item(s) you picked one by one."
    assert content.lead.startswith("Make sure you no longer need the items you picked one")
    ko = ResultsModel(gui_backend.SpaceData(dataclasses.replace(data.view, items=items)), "ko", OK)
    ko.set_item(f"{UID_C}:6", True)
    assert ko.confirm([], None).review_note == "하나씩 직접 고른 항목 1개가 들어 있어요."


def test_grouped_safe_row_adds_bulk_items_then_clears() -> None:
    m = model()
    temp = row_key(m, "Temporary files")
    assert m.row_state(temp) == "all"
    assert m.toggle_row(temp) and m.row_state(temp) == "none"
    assert m.toggle_row(temp) and m.row_state(temp) == "all"


def test_select_safe_never_adds_check_items() -> None:
    m = model()
    m.clear()
    assert m.select_safe() == 4  # node_modules, two temp children, Chrome cache
    assert m.selected == frozenset(ids(6, 7, 8, 9))
    assert all(i.bulk_ok for i in m.selected_items())
    assert m.select_safe() == 0
    m.set_drive("D:")
    m.clear()
    assert m.select_safe() == 0  # nothing movable on D:
    m.reset()
    assert m.selected == m.initial


def test_filters_by_grade_and_drive() -> None:
    m = model()
    assert len(m.visible_rows()) == len(m.rows) == 10
    m.set_grade(Grade.SAFE)
    assert {r.grade for r in m.visible_rows()} == {Grade.SAFE}
    assert m.list_header() == "Safe · 3 items"
    m.set_grade(Grade.SAFE)  # again: every grade
    assert m.grade_filter is None
    m.set_drive("D:")
    assert {r.drive for r in m.visible_rows()} == {"D:"}
    bins = {b.grade: b for b in m.bins()}
    assert bins[Grade.CHECK].count == "2 items" and bins[Grade.SAFE].count == "0 items"
    m.set_drive("X:")
    assert m.drive_filter == ""
    m.set_grade(Grade.DANGER)
    m.set_drive("C:")
    assert [r.title for r in m.visible_rows()] == ["Windows system folder", "Hibernation file"]
    m.set_grade(Grade.CHECK)
    m.set_drive("D:")
    m.set_grade(Grade.SAFE)
    assert m.visible_rows() == [] and m.empty_text() == "Nothing in this view."


def test_bins_show_text_icon_and_meaning() -> None:
    bins = model("ko").bins()
    assert [b.label for b in bins] == ["안전", "확인 필요", "위험"]
    assert [b.icon for b in bins] == ["safe", "check", "danger"]
    assert bins[0].meaning == "옮겨도 다시 생기거나 다시 받을 수 있어요"
    assert bins[2].size == "40.0 GB" and bins[2].count == "2개"


def test_rows_show_grade_and_subcategory_text() -> None:
    m = model()
    game = next(r for r in m.rows if r.title == "Cyberpunk 2077")
    assert game.chip == "Needs a look · Game (Steam)" and game.icon == "game"
    folder = next(r for r in m.rows if r.title == "old-builds")
    assert folder.chip == "Needs a look · Unknown" and folder.icon == "folder"
    hib = next(r for r in m.rows if r.title == "Hibernation file")
    assert hib.icon == "file" and hib.size_text == "12.0 GB"
    ko = model("ko")
    assert next(r for r in ko.rows if r.title == "old-builds").chip == "확인 필요 · Unknown"
    assert [r.size for r in m.rows] == sorted((r.size for r in m.rows), reverse=True)


def test_titles_and_selection_text() -> None:
    m = model()
    # dry facts, not narration: "items · total size", then "where · pre-checked · when"
    assert m.title() == "10 items · 129.8 GB"
    assert m.title() == f"10 items · {format_size(sum(m.grade_bytes()))}"
    sub = m.subtitle()
    assert sub.startswith("C:, D: · 3 safe pre-checked · scanned ")
    assert m.selection_text() == ("3 selected", "about 1.6 GB to free")
    ko = model("ko")
    assert ko.title() == "10개 · 129.8 GB"
    assert ko.subtitle().startswith("C:, D: · 안전 3개 미리 선택 · ")
    assert ko.selection_text() == ("3개 선택", "확보 예상 1.6 GB")
    single = model(single=True)
    assert single.chips() == [] and len(model().chips()) == 3
    assert [c.label for c in model().chips({"C:": "14.6 GB"})] == [
        "All drives",
        "C: · 14.6 GB free",
        "D:",
    ]
    m.clear()
    assert m.selection_text()[0] == "0 selected"


def test_banners_disable_moving() -> None:
    m = model()
    assert m.can_clean and m.banners() == []
    elevated = model(status=CleanStatus(True, True))
    assert not elevated.can_clean
    assert "administrator" in elevated.banners()[0].text
    other = model(status=CleanStatus(False, False))
    assert not other.can_clean and other.banners()[0].level == "error"
    stale = model(age_s=30 * 3600)
    assert stale.stale and not stale.can_clean
    assert "30 hours old" in stale.banners()[0].text
    assert status_banners(OK, "en") == []
    assert m.banners(["<b>note</b>\x07"])[0].text == "<b>note</b>?"


def test_notices() -> None:
    m = model()
    assert m.notices() == ["C:: 3 folders could not be read; their size is not counted."]
    import dataclasses

    from whereismygb.session.space import SpaceNotice

    view = dataclasses.replace(
        m.view,
        notices=(
            SpaceNotice(UID_D, "not_listed", "12 more items not listed"),
            SpaceNotice("x" * 32, "scan_not_found", "xxxxxx"),
            SpaceNotice("y" * 32, "odd_code", "y"),
        ),
    )
    texts = ResultsModel(gui_backend.SpaceData(view), "en", OK).notices()
    assert texts[1:] == [
        "D: 12 more items not listed",
        "One scan is gone. Scan again.",
        "One scan could not be shown. Scan again.",
    ]


def test_detail_pane_texts() -> None:
    m = model()
    game = m.detail(row_key(m, "Cyberpunk 2077"))
    assert game is not None
    assert game.why_title == "Why does it need a look?" and game.note.startswith("Games are")
    assert game.open_path is not None and game.inside is not None
    assert ("Rule", "game.steam") in game.details and ("Rule verdict", "REVIEW") in game.details
    win = m.detail(row_key(m, "Windows system folder"))
    assert win is not None and win.open_path is None  # structural: not offered
    assert win.command == "cleanmgr" and win.note == "WhereIsMyGB never moves this."
    hib = m.detail(row_key(m, "Hibernation file"))
    assert hib is not None and hib.inside is None and hib.command == "powercfg /h off"
    sync = next(r for r in m.rows if r.items[0].block_code == "sync_root")
    sd = m.detail(sync.key)
    assert sd is not None and sd.open_path is None
    assert ("Not movable because", "inside a cloud sync folder") in sd.details
    safe = m.detail(row_key(m, "Chrome cache"))
    assert safe is not None and safe.note == "" and safe.why_title == "Why is it safe?"
    assert m.detail("nope") is None
    folder = m.detail(row_key(m, "old-builds"))
    assert folder is not None and folder.note.startswith("WhereIsMyGB does not move")
    assert ("Sorted by", "nothing yet (unknown)") in folder.details


def test_moved_items_cannot_be_checked_again() -> None:
    m = model()
    chrome = row_key(m, "Chrome cache")
    safe_before = m.bins()[0].size
    m.mark_moved({f"{UID_C}:9", "zzzzzz:1"})
    assert m.row_state(chrome) == "locked" and not m.is_checked(f"{UID_C}:9")
    assert m.moved == frozenset({f"{UID_C}:9"})
    detail = m.detail(chrome)
    assert detail is not None and detail.note == "Already moved to the Recycle Bin."
    assert f"{UID_C}:9" not in {i.id for i in m.selected_items()}
    m.reset()
    assert f"{UID_C}:9" in m.initial and not m.is_checked(f"{UID_C}:9")
    assert safe_before == "5.6 GB" and m.bins()[0].size == "4.6 GB"  # out of the totals
    assert m.select_safe() == 1 and not m.is_checked(f"{UID_C}:9")  # node_modules only


def test_moved_items_stay_moved_when_the_results_are_opened_again() -> None:
    m = ResultsModel(space_data(), "en", OK, moved={f"{UID_C}:9", f"{UID_C}:7"})
    assert m.initial == frozenset(ids(8)) and m.selected == frozenset(ids(8))
    assert m.row_state(row_key(m, "Chrome cache")) == "locked"
    assert m.set_item(f"{UID_C}:9", True) is False
    assert m.subtitle().startswith("C:, D: · 1 safe pre-checked")


def test_stale_results_are_recomputed() -> None:
    m = model()
    assert not m.stale and m.can_clean
    m.clock = lambda: time.time() + 25 * 3600  # left open for a day
    assert m.stale and not m.can_clean
    assert "hours old" in m.banners()[0].text


def test_same_titled_items_are_told_apart() -> None:
    m = model()
    m.clear()
    for i in ids(7, 8, 9):
        m.set_item(i, True)
    rows = m.confirm([], None).rows
    labels = [r.title for r in rows]
    assert labels == ["Chrome cache", "Temporary files · a", "Temporary files · b"]
    assert rows[1].path == "C:\\Users\\me\\AppData\\Local\\Temp\\a"
    assert m.titles()[f"{UID_C[:6]}:8"] == "Temporary files · b"
    detail = m.detail(row_key(m, "Temporary files"))
    assert detail is not None
    assert [x.title for x in detail.members] == ["Temporary files · a", "Temporary files · b"]
    assert item_labels([]) == {} and basename("C:\\x\\") == "x"


def test_untrusted_names_are_cleaned() -> None:
    import dataclasses

    data = space_data()
    first = data.view.items[0]
    odd = dataclasses.replace(
        first,
        explanation=dataclasses.replace(first.explanation, title="bad\u0007<b>name</b>"),
    )
    view = dataclasses.replace(data.view, items=(odd, *data.view.items[1:]))
    m = ResultsModel(gui_backend.SpaceData(view), "en", OK)
    assert m.rows[0].title == "bad?<b>name</b>"


# --- confirmation ------------------------------------------------------------------------------


def test_confirm_content() -> None:
    m = model()
    m.set_item(f"{UID_C}:5", True)  # one CHECK item, by hand
    content = m.confirm(
        [
            VolumePlan("C:\\", 1024**4, 0, 4, 1),
            VolumePlan("C:\\", 10, 0, 1, 1, over_items=2, over_bytes=GB),
            VolumePlan(None, 0, 0, 0, 0, over_items=1, over_bytes=GB, reason=Reason.UNSUPPORTED_FS),
        ],
        7,
    )
    assert content.title == "Move 4 items to the Recycle Bin?"
    assert content.lead.startswith("Make sure you no longer need the items you picked one")
    assert [r.title for r in content.rows][0] == "Python virtual environment · old-script"
    assert content.rows[0].grade_label == "Needs a look"
    assert content.freed == ("Expected to free", "6.6 GB")
    assert content.bin_size[0] == "Size in the Recycle Bin"
    assert any("Storage Sense empties the Recycle Bin after 7 day(s)" in f for f in content.facts)
    assert any("Space on C: is freed" in f for f in content.facts)
    assert content.problems[0].startswith("The Recycle Bin on C: is too small for 2 items")
    assert content.problems[1].startswith("1 item (1.0 GB) cannot go to a Recycle Bin")
    assert content.review_note == "Includes 1 item(s) you picked one by one."
    assert not content.big_batch and content.cancel_label == "Cancel"
    ko = model("ko")
    k = ko.confirm([], None)
    assert k.title == "3개를 휴지통으로 옮길까요?" and k.lead.startswith("모두 안전 등급이에요.")
    assert k.facts[0] == "휴지통을 비우기 전까지 언제든 되돌릴 수 있어요."
    assert k.review_note == "" and len(k.facts) == 2
    ko.clear()
    ko.set_item(f"{UID_C}:9", True)
    assert ko.confirm([], None).title == "1개를 휴지통으로 옮길까요?"


def test_big_batch_needs_acknowledgement() -> None:
    m = model(big=True)
    assert m.confirm([], None).big_batch
    assert capacity_problem(VolumePlan("D:\\", 1, 0, 1, 1), "en") == ""


def test_confirmed_hand_over_and_titles() -> None:
    m = model()
    confirmed = m.confirmed()
    assert {c.handle for c in confirmed} == {f"{UID_C[:6]}:{n}" for n in (7, 8, 9)}
    assert all(c.scan_uid == UID_C for c in confirmed)
    assert m.titles()[f"{UID_C[:6]}:9"] == "Chrome cache"
    assert len(m.selected_pool()) == 3


# --- drives and scanning -----------------------------------------------------------------------


def test_drive_cards() -> None:
    cards = drive_cards(drive_choices(last=True), "en")
    c, d, e, z = cards
    assert c.name == "Local Disk (C:)" and c.meta == "SSD · Windows drive"
    assert c.free == "14.6 GB" and c.low and c.ratio is not None and c.ratio >= LOW_SPACE_RATIO
    assert c.usage == "461.4 GB of 476.0 GB used" and c.percent == "97%"
    assert c.last_scan.startswith("Last scanned ") and c.last_scan_uid == UID_C
    assert c.preselect and not d.preselect  # the Windows drive (and full drives) start checked
    assert d.meta == "HDD" and not d.low and d.last_scan == ""
    assert not e.scannable and e.reason.startswith("Not scanned") and not e.preselect
    assert e.meta == "exFAT" and e.free == "" and e.ratio is None
    assert not z.scannable and "did not answer" in z.reason
    assert "free" in c.accessible("en") and z.reason in z.accessible("en")
    ko = drive_cards(drive_choices(), "ko")[0]
    assert ko.usage == "476.0 GB 중 461.4 GB 사용" and ko.meta == "SSD · Windows 설치 드라이브"
    assert start_label(0, "ko") == "검사할 드라이브를 골라 주세요"
    assert start_label(1, "ko") == "드라이브 1개 검사"
    assert start_label(2, "ko") == "드라이브 2개 검사"
    assert start_label(2, "en") == "Scan 2 drives" and start_label(1, "en") == "Scan 1 drive"


def test_scan_run_view() -> None:
    targets = scan_targets(drive_cards(drive_choices(), "ko")[:2])
    v = ScanRunView("ko", targets)
    assert v.title() == "검사 중"
    assert v.state(0) == ("대기 중", "wait") and v.state(1) == ("C: 다음에 검사", "wait")
    v.begin(0)
    v.update(0, ScanProgress(218_904, 1_042_317, 0, 312 * GB, 0, 1.0, current="C:\\Users\\x"))
    assert v.state(0) == ("검사 중", "run")
    assert v.stats(0)[0] == ("218,904", "확인한 폴더")
    assert v.stats(0)[2][1] == "확인한 크기 (사용 중 461.4 GB)"
    assert v.current(0) == "C:\\Users\\x" and v.steps(0) == ("cur", "todo")
    v.phase(0, "judging")
    assert v.steps(0) == ("done", "cur") and v.current(0) == ""
    assert v.state(0)[0] == "등급 매기는 중"
    v.done(0, UID_C)
    assert v.state(0) == ("완료", "done") and v.steps(0) == ("done", "done")
    v.begin(1)
    v.fail(1, "잠겨 있어요")
    v.finished = True
    assert v.title() == "일부 검사 실패" and v.failures == [1]
    assert v.subtitle().startswith("실패 1곳 · 완료 1곳")
    assert v.state(1) == ("검사하지 못했어요", "failed") and v.scanned == [UID_C]
    assert v.steps(1) == ("todo", "todo")
    w = ScanRunView("en", [folder_target("C:\\dev\\proj\\")])
    assert w.title() == "Scanning folder" and w.targets[0].short == "proj"
    assert w.stats(0)[2] == ("0 B", "size checked")
    w.cancel_from(0)
    assert w.state(0) == ("Cancelled", "wait")
    long = ScanRunView("en", targets)
    long.begin(0)
    long.update(0, ScanProgress(1, 1, 0, 1, 0, 1.0, current="C:\\" + "x" * 300))
    assert "..." in long.current(0) and len(long.current(0)) <= 120


# --- moving ------------------------------------------------------------------------------------


def test_execution_view_rows_and_finish() -> None:
    a = item("C:\\x\\a", fid=1, scan_uid=UID_C)
    b = item("C:\\x\\b", fid=2, scan_uid=UID_C)
    v = ExecutionView("en", total=3, titles={a.handle: "Chrome cache"})
    ok = v.add(ItemResult(a, Outcome.RECYCLED, recycle_path="C:\\$R\\1"))
    assert ok.tone == "ok" and ok.title == "Chrome cache" and ok.label == "Moved"
    refused = v.add(ItemResult(b, Outcome.REFUSED, Reason.SYNC_ROOT, "x"))
    assert refused.tone == "warn" and refused.title == "b"
    assert refused.reason == "inside a cloud sync folder" and refused.detail == "x"
    ex = v.add_excluded(Excluded(f"{UID_C[:6]}:3", "C:\\x\\c", Reason.APP_RUNNING, "msedge.exe"))
    assert ex.label == "Not moved" and ex.reason == "the app that uses it is running"
    assert v.progress_text() == "3 of 3 done"
    run = ScanRun(UID_C, CleanSummary(tuple(v.results)), tuple(v.excluded))
    done = v.finish(MoveReport(MultiSummary((run,))))
    assert done.title == "Some not moved"
    assert done.tiles == (("Moved", "1 item · about 4.0 KB to free"), ("Not moved", "2 items"))
    assert "To undo, restore them from the Recycle Bin." in done.lines
    assert v.finish(None).title == "Not finished"
    assert v.finish(MoveReport(MultiSummary(()), RuntimeError("x"))).title == "Not finished"
    all_ok = ExecutionView("ko", total=1)
    all_ok.add(ItemResult(a, Outcome.RECYCLED))
    assert all_ok.finish(MoveReport(MultiSummary(()))).title == "모두 휴지통으로 옮김"
    none = ExecutionView("en", total=1)
    none.add_excluded(Excluded("h:1", None, Reason.SCAN_TOO_OLD))
    assert none.finish(MoveReport(MultiSummary(()))).title == "Nothing moved"
    assert none.rows[0].title == "h:1"


def test_unfinished_items_are_not_called_permanent_deletes() -> None:
    a = item("C:\\x\\a", fid=1)
    v = ExecutionView("en", total=2)
    row = v.add(
        ItemResult(
            a, Outcome.INTERRUPTED, Reason.INTERRUPTED, "KeyboardInterrupt", target_present=False
        )
    )
    assert row.unfinished and not row.alarm and row.tone == "bad"
    assert row.reason.endswith("check the Recycle Bin")
    texts = [b.text for b in v.banners()]
    assert texts and all("deleted permanently" not in t for t in texts)
    gone = ExecutionView("en", total=1)
    gone.add(ItemResult(a, Outcome.TIMEOUT, target_present=False))
    assert gone.rows[0].reason == "check the Recycle Bin"
    alarm = ExecutionView("en", total=1)
    alarm.add(ItemResult(a, Outcome.PERMANENT, Reason.PERMANENT_DELETE))
    assert alarm.alarm and alarm.banners()[0].text.startswith("Alarm")


def test_finish_counts_every_item_that_did_not_move() -> None:
    """ "Not moved" is the total minus what moved, also for items nothing was reported
    for: the lock was busy (no report), the run was refused, the executor stopped."""
    a = item("C:\\x\\a", fid=1, scan_uid=UID_C, alloc=8192, logical=8192)
    busy = ExecutionView("en", total=3)
    done = busy.finish(None)
    assert done.title == "Not finished"
    assert done.tiles == (("Moved", "0 items · about 0 B to free"), ("Not moved", "3 items"))
    assert done.lines == ("3 item(s) were not reached before the move stopped.",)
    refused = ExecutionView("en", total=2)
    r = refused.finish(MoveReport(MultiSummary(()), WhereIsMyGBError("x", code="elevated")))
    assert r.title == "Not finished" and r.tiles[1] == ("Not moved", "2 items")
    died = ExecutionView("ko", total=3, sizes={a.handle: 4096})
    died.add(ItemResult(a, Outcome.RECYCLED))
    d = died.finish(MoveReport(MultiSummary(()), RuntimeError("executor died")))
    # the moved tile uses the confirmation's measure (allocated, freed when emptied)
    assert d.tiles == (("옮긴 항목", "1개 · 확보 예상 4.0 KB"), ("옮기지 않은 항목", "2개"))
    assert d.lines[-1] == "옮기기가 멈춰서 2개는 차례가 오지 않았어요."


# --- small texts -------------------------------------------------------------------------------


def test_error_texts() -> None:
    assert error_text(WhereIsMyGBError("x", code="remote"), "en").startswith("Network")
    assert error_text(WhereIsMyGBError("x", code="not_one_scan"), "ko").startswith("선택한 항목이")
    assert error_text(WhereIsMyGBError("bad\u0007 thing", code="other"), "en") == "bad? thing"
    assert error_text(OSError(5, "Access is denied"), "en") == "Access is denied"
    assert error_text(RuntimeError(), "en") == "RuntimeError"
    assert reason_label("en", "app_running") == "the app that uses it is running"
    assert reason_label("en", "missing") == "no longer exists"


def test_warning_texts() -> None:
    expected = "저장 장치 종류를 알 수 없어 폴더를 하나씩 검사했어요."
    assert warning_text("media_unknown", "x", "ko") == expected
    assert warning_text("unknown_code", "raw\u0007 text", "en") == "raw? text"


def test_history_and_storage_sense_rows() -> None:
    entries = [
        HistoryEntry(NOW_S, "h:1", "C:\\a", "recycled", None, 4096, (), "C:\\$R\\1", True),
        HistoryEntry(NOW_S, "h:2", "C:\\b", "refused", "app_running", 10, (), None, None),
        HistoryEntry(NOW_S, "h:3", "C:\\c", "orphaned", "weird_reason", 10, (), None, False),
    ]
    rows = history_rows(History(entries, 0), "en")
    assert [r.tone for r in rows] == ["ok", "warn", "bad"]
    assert rows[0].outcome == "Moved" and rows[0].in_bin == "yes"
    assert rows[1].outcome == "Refused · the app that uses it is running"
    assert rows[2].in_bin == "no" and rows[2].outcome.startswith("Interrupted · ")
    assert len(rows[0].when) == 16  # YYYY-MM-DD HH:MM
    assert "30" in storage_sense_line(StorageSense(True, 30), "en")
    assert storage_sense_line(None, "en")


def test_diagnostics_titles_are_plain() -> None:
    report = DoctorReport(
        [
            Check("long_paths", "system", Status.OK, "LongPathsEnabled", "on"),
            Check("vc_runtime", "system", Status.OK, "VC++ runtime", "v14"),
            Check("recycle_volume", "recycle", Status.OK, "Recycle Bin C:\\", "10 GB"),
        ]
    )
    sections = diagnostics_rows(report, "ko")
    assert [c.title for c in sections[0][1]] == ["긴 경로 지원", "Visual C++ 런타임"]
    assert sections[1][1][0].title == "Recycle Bin C:\\"  # no GUI title: the doctor's
    assert check_title("elevation", "Elevation (admin)", "en") == "Running as administrator"


def test_diagnostics_rows() -> None:
    report = DoctorReport(
        [
            Check("os", "system", Status.OK, "OS", "Windows"),
            Check("bin", "recycle", Status.FAIL, "Bin", "off", "turn it on"),
        ]
    )
    sections = diagnostics_rows(report, "ko")
    assert [len(c) for _t, c in sections] == [1, 1]
    assert sections[0][1][0].status == "정상" and sections[1][1][0].tone == "bad"
    assert sections[1][1][0].hint == "turn it on"
    assert diagnostics_summary(report, "ko") == "정상 1 · 주의 0 · 문제 1 · 정보 0"


def test_state_texts() -> None:
    assert state_text("all", "ko") == "선택됨" and state_text("locked", "en") == "cannot be moved"


def test_small_texts() -> None:
    assert count_text("en", 1) == "1 item" and count_text("ko", 4) == "4개"
    assert suggestion_label(Suggestion("profile", "C:\\x"), "ko") == "내 프로필 전체(OneDrive 제외)"
    assert outcome_label("recycled", "ko") == "옮김" and outcome_label("weird", "en") == "WEIRD"


def test_inside_view() -> None:
    m = model()
    inside = Inside(
        "C:\\data",
        9 * GB,
        (InsideEntry("C:\\data\\x", "x", True, GB, 3, item_id=f"{UID_C}:4"),),
        (InsideEntry("C:\\data\\big.iso", "big.iso", False, 2 * GB, 1),),
    )
    v = m.inside_view(inside)
    assert v.title == "Inside C:\\data · 9.0 GB"
    assert [e.name for e in v.entries] == ["big.iso", "x"]
    assert v.entries[1].listed and v.entries[1].is_dir
    assert m.inside_view(None).empty == "This folder is no longer in the scan."
    assert m.inside_view(Inside("C:\\e", 0, (), ())).entries == ()


# --- theme and icons ---------------------------------------------------------------------------


def test_theme_tokens_and_stylesheet() -> None:
    assert theme.LIGHT.tokens().keys() == theme.DARK.tokens().keys()
    for t in (theme.LIGHT, theme.DARK):
        for name, value in t.tokens().items():
            if name != "name":
                assert value.startswith(("#", "rgba(")), name
        css = theme.stylesheet(t)
        assert t.accent in css and t.bg in css and "Malgun Gothic" in css
    assert theme.LIGHT.bg == "#F3F4F2" and theme.DARK.bg == "#111312"  # DESIGN.md board
    assert theme.LIGHT.accent == "#C9962F" and theme.DARK.accent == "#D4A84B"  # gold
    assert theme.scheme_name(True) == "dark" and theme.scheme_name(None) == "light"
    assert theme.scheme_name(False, "DARK ") == "dark" and theme.scheme_name(True, "x") == "dark"
    assert theme.grade_colors(theme.LIGHT, "danger") == ("#B42318", "#F7E4E1")
    assert theme.grade_colors(theme.DARK, "safe")[0] == "#4CC985"
    assert theme.points(14) == 10.5


def test_status_text_meets_wcag_aa_on_every_surface() -> None:
    """Grade and status text is drawn straight on the surface (no chip background): every
    text token reaches 4.5:1 on each surface it can sit on, in both themes."""
    for t in (theme.LIGHT, theme.DARK):
        surfaces = [t.panel, t.panel2, t.accent_soft, t.bg]
        for name in ("safe_text", "check_text", "risk_text", "info_text", "ink", "ink2", "ink3"):
            for surface in surfaces:
                assert theme.contrast(getattr(t, name), surface) >= 4.5, (t.name, name, surface)
        for grade in ("safe", "check", "danger"):
            text, tint = theme.grade_colors(t, grade)
            assert theme.contrast(text, tint) >= 4.5, (t.name, grade)  # grade summaries
        assert {theme.tone_color(t, k) for k in ("ok", "warn", "bad", "info")} == {
            t.safe_text,
            t.check_text,
            t.risk_text,
            t.info_text,
        }
    assert round(theme.contrast("#000000", "#FFFFFF"), 1) == 21.0


def test_no_capsule_shapes_in_the_style_sheet() -> None:
    import re

    for t in (theme.LIGHT, theme.DARK):
        css = theme.stylesheet(t)
        assert 'kind="chip"' not in css and 'kind="tab"' in css
        radii = [int(r) for r in re.findall(r"border-radius: (\d+)px", css)]
        assert max(radii) <= 2  # silkscreen: square footprints, 2-px solder pads only


def test_the_board_is_flat_and_the_sparkle_is_gone() -> None:
    """ADR-0015: no drop shadows, no sparkle icon; gold only marks pressable things."""
    gui = Path(theme.__file__).parent
    for source in gui.glob("*.py"):
        text = source.read_text(encoding="utf-8")
        assert "QGraphicsDropShadowEffect" not in text and "IconTile" not in text, source.name
    assert "ai" not in icons.ICONS
    for t in (theme.LIGHT, theme.DARK):
        assert theme.contrast(t.accent, t.accent_ink) >= 4.5  # text on the gold button
        assert theme.contrast(t.link, t.bg) >= 4.5 and theme.contrast(t.link, t.panel) >= 4.5


def test_icon_paths_parse() -> None:
    for name, shapes in icons.ICONS.items():
        for shape in shapes:
            if shape.kind == "path":
                assert icons.polylines(shape.d), name
    lines = icons.polylines("M3 7h18M5 7l1 13h12l1-13M9 7V4h6v3")
    assert lines[0] == ([(3.0, 7.0), (21.0, 7.0)], False)
    assert lines[1][0][-1] == (19.0, 7.0)
    closed = icons.polylines("M12 3l9 16H3z")
    assert closed[0][1] is True and closed[0][0][-1] == (3.0, 19.0)
    arc = icons.polylines("M8 11V8a4 4 0 0 1 8 0v3")[0][0]
    assert arc[2] != (16.0, 8.0) and (16.0, 8.0) in arc and arc[-1] == (16.0, 11.0)
    top = min(y for _x, y in arc)
    assert 3.9 < top < 4.1  # the shackle's top is 4 units above y=8
    rel = icons.polylines("m1 1 2 2a0 0 0 0 1 1 1z")
    assert rel[0][0] == [(1.0, 1.0), (3.0, 3.0), (4.0, 4.0)]
    big = icons.polylines("M0 0A1 1 0 0 1 10 0")[0][0]  # radius too small: scaled up
    assert big[-1] == (10.0, 0.0) and min(y for _x, y in big) < -4
    with pytest.raises(ValueError, match="without a command"):
        icons.polylines("1 2")
    with pytest.raises(ValueError, match="missing numbers"):
        icons.polylines("M1")
    assert icons.icon_for("game", "dir") == "game"
    assert icons.icon_for("unknown", "file") == "file" and icons.icon_for("x", "dir") == "folder"
    assert icons.polylines("M1 1z")[0][1] is True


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
    from whereismygb import __version__

    url = gui_backend.document_location("lgpl", frozen=False)
    assert url == (
        f"https://github.com/ggreing/WhereIsMyGB/blob/v{__version__}/"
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
    from whereismygb.gui.shutdown import ShutdownBlock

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
    from whereismygb.gui.shutdown import MOVE_MUTEX_NAME, MoveMutex

    assert MOVE_MUTEX_NAME == "WhereIsMyGB.MoveInProgress"  # the .iss uses it too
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

    from whereismygb.gui.shutdown import (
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
