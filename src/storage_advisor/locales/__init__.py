"""User-facing strings in English and Korean, and language selection (DESIGN §9.1).

Language order: ``--lang`` -> ``STADV_LANG`` -> OS UI language -> English. (The config
file step of DESIGN §9.1 joins when ``config.toml`` exists.) Risk labels (SAFE, LIKELY
SAFE, REVIEW, PROTECTED) are the same in every language so output stays greppable
(DESIGN §10.2). Rule names and regeneration notes come from the rules themselves.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping

from storage_advisor.platform import win_env

__all__ = ["LANG_ENV", "SUPPORTED", "detect_lang", "normalize_lang", "tr"]

LANG_ENV = "STADV_LANG"
SUPPORTED = ("en", "ko")
_LANG_KOREAN = 0x12

#: UI language probe (module attribute so tests can replace it).
ui_language_provider: Callable[[], int | None] = win_env.ui_language_id

MESSAGES: dict[str, dict[str, str]] = {
    "en": {
        "findings": "Findings",
        "findings_title": "What can be cleaned",
        "items": "{n:,} items",
        "item": "1 item",
        "selected_by_default": "{size} selected by default",
        "structural_count": "{n:,} structural folders",
        "protected_count": "{n:,} protected items",
        "advisory_count": "{n:,} items to clean with their own tools (stadv report)",
        "notices": "Rule notices",
        "no_findings": "No findings in this scan.",
        "no_findings_filter": "No findings for the selected risks.",
        "regeneration": "Restore",
        "alternative": "Or run",
        "close_first": "Close first",
        "run_yourself": "Run these yourself (stadv never runs commands)",
        "group_unmatched": "Large folders no rule explains",
        "group_structural": "Structural folders",
        "group_protected": "Protected",
        "unmatched_note": "Not covered by any rule; check what it is before removing it.",
        "structural_note": "Drive roots, profiles, known folders, sync roots and their parents.",
        "protected_note": "Protected list: never moved by stadv.",
        "more": "... and {n:,} more (raise --top to list them)",
        "hidden_never": "{n:,} protected/structural items hidden (add --risk never to list them)",
        "judging": "Applying rules...",
        "hardlink_note": "Shares data via hard links; the space freed may be lower.",
        "handle": "Handle",
        "reclaim": "Reclaim",
        "path": "Path",
        "notes": "Notes",
        "command": "Command",
        "target": "For",
        "size": "Size",
    },
    "ko": {
        "findings": "판정 결과",
        "findings_title": "정리할 수 있는 항목",
        "items": "{n:,}개",
        "item": "1개",
        "selected_by_default": "기본 선택 {size}",
        "structural_count": "구조 폴더 {n:,}개",
        "protected_count": "보호 항목 {n:,}개",
        "advisory_count": "전용 도구로 정리할 항목 {n:,}개 (stadv report)",
        "notices": "규칙 알림",
        "no_findings": "이 스캔에는 판정 결과가 없습니다.",
        "no_findings_filter": "선택한 위험도에 해당하는 항목이 없습니다.",
        "regeneration": "복원",
        "alternative": "또는 실행",
        "close_first": "먼저 종료",
        "run_yourself": "직접 실행할 명령 (stadv는 명령을 실행하지 않습니다)",
        "group_unmatched": "규칙으로 설명되지 않는 큰 폴더",
        "group_structural": "구조 폴더",
        "group_protected": "보호",
        "unmatched_note": "어떤 규칙에도 해당하지 않습니다. 지우기 전에 무엇인지 확인하세요.",
        "structural_note": "드라이브 루트, 프로필, known folder, 동기화 루트와 그 상위 폴더입니다.",
        "protected_note": "보호 목록: stadv가 절대 옮기지 않습니다.",
        "more": "... 외 {n:,}개 (--top을 늘려 더 보기)",
        "hidden_never": "보호/구조 항목 {n:,}개 숨김 (--risk never로 보기)",
        "judging": "규칙 적용 중...",
        "hardlink_note": "하드링크로 데이터를 공유하므로 실제 확보 용량은 더 적을 수 있습니다.",
        "handle": "핸들",
        "reclaim": "확보",
        "path": "경로",
        "notes": "비고",
        "command": "명령",
        "target": "대상",
        "size": "크기",
    },
}


#: ``stadv clean`` / ``stadv history`` (DESIGN §7.3) and the executor's reason codes
#: (``reason.<code>``, see ``trash.model.Reason``).
MESSAGES["en"].update(
    {
        "clean_scan": "Scan {uid} of {root}, finished {when}",
        "clean_nothing": "Nothing can be moved from this scan.",
        "clean_group": "{label}  g{n}  {title}  {count}, {size} exclusive, {shared} shared",
        "clean_no_rule": "no rule (large folder, check it yourself)",
        "clean_selected_col": "Sel",
        "clean_excluded": "Not included",
        "clean_reason": "Reason",
        "clean_selected": "Selected: {count}, {size}",
        "clean_preview_hint": "Preview only: add --execute to move the selection to the "
        "Recycle Bin.",
        "clean_capacity": "Recycle Bin {root}: limit {cap}, {used} in use -> {fit} ({fit_size}) "
        "can move now",
        "clean_capacity_over": "; {over} ({over_size}) over the limit: empty the Recycle Bin in "
        "Explorer first or select less",
        "clean_capacity_refused": "{count} ({size}) cannot be recycled: {reason}",
        "clean_prompt": "Selection (? for help, Enter to continue)",
        "clean_confirm_title": "About to move to the Recycle Bin",
        "clean_confirm": "Move {count} ({size}) to the Recycle Bin?",
        "clean_type_yes": "This is a large batch. Type yes to move {count} ({size})",
        "clean_cancelled": "Cancelled; nothing was moved.",
        "clean_changed": "{path} changed since the scan ({detail}). Move it anyway?",
        "clean_need_select": "--yes needs explicit --select <handles> (see 'stadv report').",
        "clean_over_limit": "The selection ({count}, {size}) exceeds the limit of {max_items} "
        "items / {max_size}; raise --max-items / --max-bytes to allow it.",
        "clean_summary": "Recycled {ok} of {total} ({size}); refused {refused}, skipped "
        "{skipped}, errors {errors}.",
        "clean_alarm": "ALARM: an item was deleted permanently instead of being recycled; the "
        "rest of the batch was stopped. See 'stadv history'.",
        "clean_space_note": "Space is only freed when the Recycle Bin is emptied.",
        "history_title": "Moved by stadv clean",
        "history_empty": "No clean has been recorded yet.",
        "history_time": "Time",
        "history_outcome": "Outcome",
        "history_original": "Original path",
        "history_bin": "Recycle Bin item",
        "history_in_bin": "In bin",
        "history_storage_sense": "Storage Sense: {state}",
        "history_ss_days": "on, empties the Recycle Bin after {days} day(s)",
        "history_ss_never": "on, never empties the Recycle Bin",
        "history_ss_on": "on (Recycle Bin setting unknown)",
        "history_ss_off": "off",
        "history_ss_unknown": "unknown",
        "yes": "yes",
        "no": "no",
        "reason.bad_handle": "not a handle (expected <scan>:<id>)",
        "reason.scan_not_found": "scan not found (rescanned? use the latest report)",
        "reason.scan_not_current": "not the current scan",
        "reason.scan_too_old": "scan too old; rescan",
        "reason.finding_not_found": "no such finding in this scan",
        "reason.not_selectable": "not selectable",
        "reason.not_bulk": "needs review: --select <handle>",
        "reason.sync_root": "sync folder: needs --allow-sync-root",
        "reason.app_running": "application running",
        "reason.missing": "no longer exists",
        "reason.path_changed": "path now resolves elsewhere",
        "reason.kind_changed": "file/folder type changed",
        "reason.identity_unknown": "identity not recorded; rescan",
        "reason.identity_changed": "replaced since the scan (file ID differs)",
        "reason.reparse": "is a link or reparse point",
        "reason.ancestor_reparse": "a parent folder is a link or reparse point",
        "reason.cloud": "cloud-only file",
        "reason.drive_root": "drive root or top-level folder",
        "reason.structural": "structural folder (profile, known folder, sync root)",
        "reason.protected": "protected",
        "reason.contains_protected": "contains protected items",
        "reason.sync_root_changed": "now inside a sync folder",
        "reason.changed": "changed since the scan",
        "reason.link_inside": "contains a link or reparse point",
        "reason.placeholder_inside": "contains cloud-only files",
        "reason.git_inside": "contains a .git folder",
        "reason.path_too_long": "path too long (260+ characters): select a parent folder",
        "reason.budget_exceeded": "too large to re-check in time",
        "reason.unreadable": "cannot be listed completely",
        "reason.rule_unknown": "its rule is no longer loaded",
        "reason.too_recent": "modified too recently",
        "reason.project_active": "project used recently",
        "reason.locked": "in use by another program",
        "reason.volume_unknown": "volume cannot be examined",
        "reason.not_drive_root": "folder-mounted or SUBST volume",
        "reason.no_volume_guid": "volume has no GUID path",
        "reason.subst": "SUBST drive",
        "reason.not_fixed": "not a fixed local drive",
        "reason.unsupported_fs": "file system has no reliable Recycle Bin",
        "reason.no_recycle_policy": "Recycle Bin disabled by policy (NoRecycleFiles)",
        "reason.nuke_on_delete": "Recycle Bin set to delete immediately",
        "reason.capacity_unknown": "Recycle Bin size unknown",
        "reason.bin_capacity": "over the Recycle Bin limit",
        "reason.shell_refused": "Windows refused to recycle it (nothing changed)",
        "reason.permanent_delete": "permanent delete detected",
        "reason.batch_aborted": "batch stopped",
        "reason.executor_error": "executor error",
        "reason.policy_unknown": "Recycle Bin setting unreadable (wrong registry type)",
        "reason.interrupted": "interrupted",
        "reason.timeout": "the shell did not answer in time",
        "reason.orphaned": "interrupted - check the Recycle Bin",
        "clean_recoverable": "items stay recoverable for about {days} day(s) (Storage Sense "
        "empties the Recycle Bin)",
        "clean_interrupted": "Interrupted. The item in progress is recorded; see 'stadv history'.",
        "clean_unfinished": "The operation did not finish and the item may have left its "
        "folder: check the Recycle Bin.",
        "history_skipped": "{n:,} malformed audit lines skipped",
    }
)
MESSAGES["ko"].update(
    {
        "clean_scan": "{root} 스캔 {uid}, 완료 {when}",
        "clean_nothing": "이 스캔에서 옮길 수 있는 항목이 없습니다.",
        "clean_group": "{label}  g{n}  {title}  {count}, 배타 {size}, 공유 {shared}",
        "clean_no_rule": "규칙 없음 (큰 폴더, 직접 확인하세요)",
        "clean_selected_col": "선택",
        "clean_excluded": "제외된 항목",
        "clean_reason": "사유",
        "clean_selected": "선택: {count}, {size}",
        "clean_preview_hint": "미리보기입니다. --execute를 붙이면 선택 항목을 휴지통으로 옮깁니다.",
        "clean_capacity": "휴지통 {root}: 한도 {cap}, 사용 중 {used} -> 지금 {fit}({fit_size}) "
        "이동 가능",
        "clean_capacity_over": "; {over}({over_size})는 한도 초과: 탐색기에서 휴지통을 먼저 "
        "비우거나 선택을 줄이세요",
        "clean_capacity_refused": "{count}({size})는 휴지통으로 보낼 수 없음: {reason}",
        "clean_prompt": "선택 (?: 도움말, Enter: 계속)",
        "clean_confirm_title": "휴지통으로 옮길 항목",
        "clean_confirm": "{count}({size})를 휴지통으로 옮길까요?",
        "clean_type_yes": "큰 작업입니다. {count}({size})를 옮기려면 yes를 입력하세요",
        "clean_cancelled": "취소했습니다. 아무것도 옮기지 않았습니다.",
        "clean_changed": "{path}이(가) 스캔 후 바뀌었습니다({detail}). 그래도 옮길까요?",
        "clean_need_select": "--yes에는 --select <핸들>이 필요합니다('stadv report' 참고).",
        "clean_over_limit": "선택({count}, {size})이 한도 {max_items}개 / {max_size}를 "
        "넘습니다. 허용하려면 --max-items / --max-bytes를 지정하세요.",
        "clean_summary": "{total}개 중 {ok}개 휴지통 이동({size}). 거부 {refused}, 건너뜀 "
        "{skipped}, 오류 {errors}.",
        "clean_alarm": "경보: 휴지통 대신 영구 삭제된 항목이 있어 나머지 작업을 "
        "중단했습니다. 'stadv history'를 확인하세요.",
        "clean_space_note": "디스크 공간은 휴지통을 비워야 확보됩니다.",
        "history_title": "stadv clean 이동 기록",
        "history_empty": "기록된 정리 작업이 없습니다.",
        "history_time": "시각",
        "history_outcome": "결과",
        "history_original": "원래 경로",
        "history_bin": "휴지통 항목",
        "history_in_bin": "휴지통에 있음",
        "history_storage_sense": "저장소 센스: {state}",
        "history_ss_days": "켜짐, {days}일 후 휴지통 비움",
        "history_ss_never": "켜짐, 휴지통은 비우지 않음",
        "history_ss_on": "켜짐 (휴지통 설정 알 수 없음)",
        "history_ss_off": "꺼짐",
        "history_ss_unknown": "알 수 없음",
        "yes": "예",
        "no": "아니요",
        "reason.bad_handle": "핸들 형식이 아님 (<스캔>:<번호>)",
        "reason.scan_not_found": "스캔을 찾을 수 없음 (다시 스캔했다면 최신 report 사용)",
        "reason.scan_not_current": "현재 스캔이 아님",
        "reason.scan_too_old": "스캔이 오래됨, 다시 스캔하세요",
        "reason.finding_not_found": "이 스캔에 없는 항목",
        "reason.not_selectable": "선택할 수 없는 항목",
        "reason.not_bulk": "검토 필요: --select <핸들>",
        "reason.sync_root": "동기화 폴더: --allow-sync-root 필요",
        "reason.app_running": "앱 실행 중",
        "reason.missing": "더 이상 존재하지 않음",
        "reason.path_changed": "경로가 다른 곳을 가리킴",
        "reason.kind_changed": "파일/폴더 종류가 바뀜",
        "reason.identity_unknown": "식별 정보 없음, 다시 스캔하세요",
        "reason.identity_changed": "스캔 후 다른 항목으로 바뀜 (file ID 다름)",
        "reason.reparse": "링크 또는 reparse point임",
        "reason.ancestor_reparse": "상위 폴더가 링크 또는 reparse point임",
        "reason.cloud": "클라우드 전용 파일",
        "reason.drive_root": "드라이브 루트 또는 최상위 폴더",
        "reason.structural": "구조 폴더 (프로필, known folder, 동기화 루트)",
        "reason.protected": "보호 항목",
        "reason.contains_protected": "보호 항목을 포함함",
        "reason.sync_root_changed": "이제 동기화 폴더 안에 있음",
        "reason.changed": "스캔 후 바뀜",
        "reason.link_inside": "링크 또는 reparse point를 포함함",
        "reason.placeholder_inside": "클라우드 전용 파일을 포함함",
        "reason.git_inside": ".git 폴더를 포함함",
        "reason.path_too_long": "경로가 너무 김 (260자 이상): 상위 폴더를 선택하세요",
        "reason.budget_exceeded": "너무 커서 제한 시간 안에 다시 확인할 수 없음",
        "reason.unreadable": "전체 목록을 읽을 수 없음",
        "reason.rule_unknown": "해당 규칙이 더 이상 로드되지 않음",
        "reason.too_recent": "최근에 수정됨",
        "reason.project_active": "최근에 사용한 프로젝트",
        "reason.locked": "다른 프로그램이 사용 중",
        "reason.volume_unknown": "볼륨을 확인할 수 없음",
        "reason.not_drive_root": "폴더 마운트 또는 SUBST 볼륨",
        "reason.no_volume_guid": "볼륨 GUID 경로 없음",
        "reason.subst": "SUBST 드라이브",
        "reason.not_fixed": "로컬 고정 디스크가 아님",
        "reason.unsupported_fs": "휴지통을 신뢰할 수 없는 파일 시스템",
        "reason.no_recycle_policy": "정책으로 휴지통 비활성 (NoRecycleFiles)",
        "reason.nuke_on_delete": "휴지통이 즉시 삭제로 설정됨",
        "reason.capacity_unknown": "휴지통 크기를 알 수 없음",
        "reason.bin_capacity": "휴지통 한도 초과",
        "reason.shell_refused": "Windows가 휴지통 이동을 거부함 (변경 없음)",
        "reason.permanent_delete": "영구 삭제 감지",
        "reason.batch_aborted": "작업 중단됨",
        "reason.executor_error": "실행기 오류",
        "reason.policy_unknown": "휴지통 설정을 읽을 수 없음 (레지스트리 형식 오류)",
        "reason.interrupted": "중단됨",
        "reason.timeout": "셸이 제한 시간 안에 응답하지 않음",
        "reason.orphaned": "중단됨 - 휴지통을 확인하세요",
        "clean_recoverable": "저장소 센스가 휴지통을 비우므로 약 {days}일 동안만 복원할 수 "
        "있습니다",
        "clean_interrupted": "중단했습니다. 진행 중이던 항목은 기록됐습니다. "
        "'stadv history'를 확인하세요.",
        "clean_unfinished": "작업이 끝나지 않았고 항목이 원래 폴더를 떠났을 수 있습니다. "
        "휴지통을 확인하세요.",
        "history_skipped": "형식이 잘못된 감사 기록 {n:,}줄을 건너뜀",
    }
)


def normalize_lang(value: str | None) -> str | None:
    """``"ko"``, ``"ko-KR"``, ``"ko_KR.UTF-8"`` -> ``"ko"``; ``"en..."`` -> ``"en"``; else None."""
    if not value:
        return None
    head = value.strip().replace("-", "_").split("_")[0].split(".")[0].casefold()
    return head if head in SUPPORTED else None


def _os_lang(env: Mapping[str, str]) -> str | None:
    lang_id = ui_language_provider()
    if lang_id is not None:
        return "ko" if lang_id & 0x3FF == _LANG_KOREAN else "en"
    for name in ("LC_ALL", "LC_MESSAGES", "LANG"):
        found = normalize_lang(env.get(name))
        if found:
            return found
    return None


def detect_lang(override: str | None = None, env: Mapping[str, str] | None = None) -> str:
    """The output language (see module docstring).

    Raises:
        ValueError: ``override`` is given but not a supported language.
    """
    if override is not None:
        lang = normalize_lang(override)
        if lang is None:
            raise ValueError(
                f"unsupported language {override!r} (use one of {', '.join(SUPPORTED)})"
            )
        return lang
    env = os.environ if env is None else env
    return normalize_lang(env.get(LANG_ENV)) or _os_lang(env) or "en"


def tr(lang: str, key: str, **kwargs: object) -> str:
    """The message ``key`` in ``lang`` (English fallback), formatted with ``kwargs``."""
    table = MESSAGES.get(lang, MESSAGES["en"])
    text = table.get(key) or MESSAGES["en"][key]
    return text.format(**kwargs) if kwargs else text
