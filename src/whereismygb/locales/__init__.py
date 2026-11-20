"""User-facing strings in English and Korean, and language selection (DESIGN §9.1).

Language order: ``--lang`` -> ``WHEREISMYGB_LANG`` -> OS UI language -> English. (The config
file step of DESIGN §9.1 joins when ``config.toml`` exists.) Risk labels (SAFE, LIKELY
SAFE, REVIEW, PROTECTED) are the same in every language so output stays greppable
(DESIGN §10.2). Rule names and regeneration notes come from the rules themselves.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping

from whereismygb.platform import win_env

__all__ = ["LANG_ENV", "SUPPORTED", "detect_lang", "normalize_lang", "tr"]

LANG_ENV = "WHEREISMYGB_LANG"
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
        "advisory_count": "{n:,} items to clean with their own tools (whereismygb report)",
        "notices": "Rule notices",
        "no_findings": "No findings in this scan.",
        "no_findings_filter": "No findings for the selected risks.",
        "regeneration": "Restore",
        "alternative": "Or run",
        "close_first": "Close first",
        "run_yourself": "Run these yourself (whereismygb never runs commands)",
        "group_unmatched": "Large folders no rule explains",
        "group_structural": "Structural folders",
        "group_protected": "Protected",
        "unmatched_note": "Not covered by any rule; check what it is before removing it.",
        "structural_note": "Drive roots, profiles, known folders, sync roots and their parents.",
        "protected_note": "Protected list: never moved by whereismygb.",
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
        "advisory_count": "전용 도구로 정리할 항목 {n:,}개 (whereismygb report)",
        "notices": "규칙 알림",
        "no_findings": "이 스캔에는 판정 결과가 없습니다.",
        "no_findings_filter": "선택한 위험도에 해당하는 항목이 없습니다.",
        "regeneration": "복원",
        "alternative": "또는 실행",
        "close_first": "먼저 종료",
        "run_yourself": "직접 실행할 명령 (whereismygb는 명령을 실행하지 않습니다)",
        "group_unmatched": "규칙으로 설명되지 않는 큰 폴더",
        "group_structural": "구조 폴더",
        "group_protected": "보호",
        "unmatched_note": "어떤 규칙에도 해당하지 않습니다. 지우기 전에 무엇인지 확인하세요.",
        "structural_note": "드라이브 루트, 프로필, known folder, 동기화 루트와 그 상위 폴더입니다.",
        "protected_note": "보호 목록: whereismygb가 절대 옮기지 않습니다.",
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


#: ``whereismygb clean`` / ``whereismygb history`` (DESIGN §7.3) and the executor's reason codes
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
        "clean_need_select": "--yes needs explicit --select <handles> (see 'whereismygb report').",
        "clean_over_limit": "The selection ({count}, {size}) exceeds the limit of {max_items} "
        "items / {max_size}; raise --max-items / --max-bytes to allow it.",
        "clean_summary": "Recycled {ok} of {total} ({size}); refused {refused}, skipped "
        "{skipped}, errors {errors}.",
        "clean_alarm": "ALARM: an item was deleted permanently instead of being recycled; the "
        "rest of the batch was stopped. See 'whereismygb history'.",
        "clean_space_note": "Space is only freed when the Recycle Bin is emptied.",
        "history_title": "Moved by whereismygb clean",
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
        "reason.not_confirmed": "not the item that was confirmed (the scan changed); "
        "load the results again",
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
        "clean_interrupted": "Interrupted. The item in progress is recorded; see 'whereismygb "
        "history'.",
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
        "clean_need_select": "--yes에는 --select <핸들>이 필요합니다('whereismygb report' 참고).",
        "clean_over_limit": "선택({count}, {size})이 한도 {max_items}개 / {max_size}를 "
        "넘습니다. 허용하려면 --max-items / --max-bytes를 지정하세요.",
        "clean_summary": "{total}개 중 {ok}개 휴지통 이동({size}). 거부 {refused}, 건너뜀 "
        "{skipped}, 오류 {errors}.",
        "clean_alarm": "경보: 휴지통 대신 영구 삭제된 항목이 있어 나머지 작업을 "
        "중단했습니다. 'whereismygb history'를 확인하세요.",
        "clean_space_note": "디스크 공간은 휴지통을 비워야 확보됩니다.",
        "history_title": "whereismygb clean 이동 기록",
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
        "reason.not_confirmed": "확인한 항목이 아님(스캔이 바뀜). 결과를 다시 여세요",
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
        "'whereismygb history'를 확인하세요.",
        "clean_unfinished": "작업이 끝나지 않았고 항목이 원래 폴더를 떠났을 수 있습니다. "
        "휴지통을 확인하세요.",
        "history_skipped": "형식이 잘못된 감사 기록 {n:,}줄을 건너뜀",
    }
)

#: ``whereismygb report --plan`` (DESIGN §10.3).
MESSAGES["en"].update(
    {
        "plan_title": "Execution plan for scan {uid} of {root}, finished {when}",
        "plan_stale": "This scan is {hours} h old; whereismygb clean refuses scans older than "
        "24 h. "
        "Run 'whereismygb scan' again before cleaning.",
        "plan_reclaim": "Est. reclaim",
        "plan_method": "Method",
        "plan_label": "Risk",
        "plan_method_recycle": "Recycle Bin (g{group}: {title} x{count})",
        "plan_method_command": "Command: {command}",
        "plan_text_only": "TEXT ONLY",
        "plan_default": "{n:,} selected by default",
        "plan_pick_by_handle": "needs review, pick by handle: --select {handles}",
        "plan_row_excluded": "{size} of this rule not included (see below)",
        "plan_hardlink": "hard-linked data: may free less",
        "plan_empty": "Nothing to plan: no item can go to the Recycle Bin and no command applies.",
        "plan_bin_usage": "Recycle Bin {root} holds {size} now: empty it in Explorer to reclaim "
        "that space now.",
        "plan_bin_empty": "Recycle Bin {root} is empty.",
        "plan_budget": "Recycle Bin {root}: limit {cap}, {used} in use -> {fit} ({fit_size}) can "
        "move now",
        "plan_budget_over": "; {over} ({over_size}) exceed the limit",
        "plan_storage_sense": "Storage Sense empties the Recycle Bin after {days} day(s): recycled "
        "items stay recoverable for about {days} day(s) only.",
        "plan_next": "Next: 'whereismygb clean' (preview), then "
        "'whereismygb clean --select <handles> "
        "--execute' (or g<n> at its prompt).",
        "plan_commands_note": "whereismygb never runs the commands above (TEXT ONLY); run them "
        "yourself.",
        "plan_reason.requires_admin": "administrator required",
    }
)
MESSAGES["ko"].update(
    {
        "plan_title": "{root} 스캔 {uid}의 실행 계획 (완료 {when})",
        "plan_stale": "이 스캔은 {hours}시간 전 것입니다. whereismygb clean은 24시간이 지난 스캔을 "
        "거부합니다. 정리 전에 'whereismygb scan'을 다시 실행하세요.",
        "plan_reclaim": "예상 확보",
        "plan_method": "방법",
        "plan_label": "위험도",
        "plan_method_recycle": "휴지통 (g{group}: {title} ×{count})",
        "plan_method_command": "명령: {command}",
        "plan_text_only": "TEXT ONLY",
        "plan_default": "기본 선택 {n:,}개",
        "plan_pick_by_handle": "검토 필요, 핸들로 선택: --select {handles}",
        "plan_row_excluded": "이 규칙의 {size} 제외 (아래 참고)",
        "plan_hardlink": "하드링크 공유: 실제 확보량이 적을 수 있음",
        "plan_empty": "계획할 항목이 없습니다. 휴지통으로 옮길 항목도, 해당하는 명령도 없습니다.",
        "plan_bin_usage": "휴지통 {root}에 지금 {size}가 있습니다. 탐색기에서 비우면 바로 "
        "확보됩니다.",
        "plan_bin_empty": "휴지통 {root}은(는) 비어 있습니다.",
        "plan_budget": "휴지통 {root}: 한도 {cap}, 사용 중 {used} -> 지금 {fit}({fit_size}) "
        "이동 가능",
        "plan_budget_over": "; {over}({over_size})는 한도 초과",
        "plan_storage_sense": "저장소 센스가 {days}일 후 휴지통을 비웁니다. 휴지통으로 옮긴 "
        "항목은 약 {days}일 동안만 복원할 수 있습니다.",
        "plan_next": "다음: 'whereismygb clean'(미리보기) 후 'whereismygb clean --select <핸들> "
        "--execute' (프롬프트에서는 g<번호>).",
        "plan_commands_note": "위 명령(TEXT ONLY)은 whereismygb가 실행하지 않습니다. 직접 "
        "실행하세요.",
        "plan_reason.requires_admin": "관리자 권한 필요",
    }
)

#: ``whereismygb doctor`` (DESIGN §10.1).
MESSAGES["en"].update(
    {
        "doctor_section.system": "System",
        "doctor_section.recycle": "Recycle Bin",
        "doctor_section.rules": "Rules and sync folders",
        "doctor_section.data": "whereismygb data",
        "doctor_section.engine": "Local AI",
        "doctor.os": "Operating system",
        "doctor.python": "Runtime",
        "doctor.elevation": "Elevation (admin)",
        "doctor.long_paths": "LongPathsEnabled",
        "doctor.vc_runtime": "VC++ runtime",
        "doctor.cpu": "CPU instruction sets",
        "doctor.recycle_policy": "Recycle Bin policies",
        "doctor.recycle_volume": "Recycle Bin {root}",
        "doctor.storage_sense": "Storage Sense",
        "doctor.sync_roots": "Sync folders",
        "doctor.temp": "TEMP / TMP",
        "doctor.templates": "Rule templates",
        "doctor.user_rules": "User rules (rules.d)",
        "doctor.data_dirs": "Data folders",
        "doctor.lock": "Data-folder lock",
        "doctor.scan_db": "scan.db",
        "doctor.scans": "Last scan per folder",
        "doctor.engine": "Engine and models",
        "doctor_na": "not applicable on this platform",
        "doctor_unknown": "unknown",
        "doctor_on": "on",
        "doctor_off": "off",
        "doctor_none": "none",
        "doctor_none_found": "none found",
        "doctor_not_set": "not set",
        "doctor_not_found": "not found",
        "doctor_unreadable": "unreadable",
        "doctor_not_created": "not created yet",
        "doctor_frozen": "frozen executable",
        "doctor_not_frozen": "Python install (not frozen)",
        "doctor_elevated": "elevated (administrator)",
        "doctor_not_elevated": "not elevated",
        "doctor_percent": "{n}%",
        "doctor_policy_value": "NoRecycleFiles {no_recycle}, RecycleBinSize {size}",
        "doctor_not_fixed": "not a fixed local drive ({kind})",
        "doctor_bin_value": "limit {cap}, {used} in use",
        "doctor_sync_value": "{n} found (first: {first})",
        "doctor_temp_differs": "{names} differs between your user environment and this process",
        "doctor_templates_value": "{usable} of {enabled} enabled rules usable",
        "doctor_user_rules_value": "{files} file(s), {rules} rule(s)",
        "doctor_lock_free": "free",
        "doctor_lock_busy": "held by another whereismygb process",
        "doctor_scan_db_value": "schema v{version}, {size}, {n} completed scan(s)",
        "doctor_scan_db_bad": "{size}, cannot be used ({code})",
        "doctor_engine_value": "not available in v0.1",
        "doctor_check_failed": "check failed: {error}",
        "doctor_summary": "{ok} OK, {warn} WARN, {fail} FAIL, {info} INFO",
        "doctor_exported": "Diagnostics written to {path} (user name, profile path, SIDs and "
        "computer name masked).",
        "doctor_hint_tier2": "whereismygb clean is disabled on this platform (Windows only); scan "
        "and report work.",
        "doctor_hint_old_windows": "whereismygb supports Windows 10 22H2 (build 19045) and later.",
        "doctor_hint_elevated": "whereismygb clean refuses to run elevated. Use a normal terminal, "
        'or: runas /trustlevel:0x20000 "whereismygb clean ..."',
        "doctor_hint_elevation_unknown": "The token could not be queried; whereismygb clean treats "
        "this as elevated and refuses.",
        "doctor_hint_long_paths": "Paths of 260+ characters are never recycled by whereismygb "
        "anyway; turning this on only helps other tools.",
        "doctor_hint_vc_runtime": "Not needed in v0.1; the local AI engine (v0.2) will need the "
        "Visual C++ 2015-2022 runtime.",
        "doctor_hint_cpu": "Informational: the local AI engine (v0.2) picks its build from these.",
        "doctor_hint_policy_unknown": "A Recycle Bin policy has an unexpected registry type; "
        "whereismygb clean refuses every volume until it is fixed.",
        "doctor_hint_no_recycle": "Windows deletes instead of recycling; whereismygb clean refuses "
        "everything while this policy is set.",
        "doctor_hint_not_fixed": "whereismygb never recycles on this drive.",
        "doctor_hint_bin_full": "The Recycle Bin is nearly full: empty it in Explorer so "
        "whereismygb "
        "clean can move more without pushing older items out.",
        "doctor_hint_bin_refused": "whereismygb clean refuses items on this volume.",
        "doctor_hint_bin.nuke_on_delete": "Recycle Bin properties: choose 'Custom size' instead "
        "of 'Don't move files to the Recycle Bin'.",
        "doctor_hint_bin.capacity_unknown": "Open the Recycle Bin properties in Explorer and press "
        "OK once so Windows records the size; until then whereismygb clean refuses this volume.",
        "doctor_hint_bin.no_recycle_policy": "Windows deletes instead of recycling; whereismygb "
        "clean refuses everything while this policy is set.",
        "doctor_hint_bin.unsupported_fs": "Only NTFS and ReFS volumes are used by "
        "whereismygb clean.",
        "doctor_hint_storage_sense": "Recycled items stay recoverable for about {days} day(s); "
        "'whereismygb history' shows where they went.",
        "doctor_hint_sync": "Not scanned by default; deletions there sync to every device "
        "(--include-sync-roots, --allow-sync-root).",
        "doctor_hint_temp_unset": "HKCU\\Environment has no TEMP/TMP; the TEMP rules are disabled.",
        "doctor_hint_temp_differs": "whereismygb's TEMP rules use your user environment "
        "(HKCU\\Environment), not this process.",
        "doctor_hint_not_reconciled": "Your profile could not be matched with scanned paths; "
        "only protected items are shown (fail closed).",
        "doctor_hint_templates": "Disabled for this run: {ids} (see the notices of 'whereismygb "
        "report').",
        "doctor_hint_user_rules_none": "Put your own YAML rules in {folder}.",
        "doctor_hint_user_rules_errors": "{n} problem(s); see the doctor --json output or the "
        "notices of 'whereismygb report'.",
        "doctor_hint_home_refused": "Fix or unset WHEREISMYGB_HOME.",
        "doctor_hint_foreign": "A folder exists without the {marker} marker; whereismygb will not "
        "use it. Move it away or choose another WHEREISMYGB_HOME.",
        "doctor_hint_not_created": "Created by the first 'whereismygb scan'.",
        "doctor_hint_lock_busy": "Another whereismygb command is running; wait for it to finish.",
        "doctor_hint_no_scan": "Run 'whereismygb scan' first.",
        "doctor_hint_scan_db": "The next 'whereismygb scan' rebuilds it.",
        "doctor_hint_scan_old": "whereismygb clean needs a scan from the last 24 hours.",
        "doctor_hint_engine": "Local AI analysis arrives in v0.2; v0.1 decides by rules only.",
    }
)
MESSAGES["ko"].update(
    {
        "doctor_section.system": "시스템",
        "doctor_section.recycle": "휴지통",
        "doctor_section.rules": "규칙과 동기화 폴더",
        "doctor_section.data": "whereismygb 데이터",
        "doctor_section.engine": "로컬 AI",
        "doctor.os": "운영체제",
        "doctor.python": "런타임",
        "doctor.elevation": "권한 상승(관리자)",
        "doctor.long_paths": "LongPathsEnabled",
        "doctor.vc_runtime": "VC++ 런타임",
        "doctor.cpu": "CPU 명령어 셋",
        "doctor.recycle_policy": "휴지통 정책",
        "doctor.recycle_volume": "휴지통 {root}",
        "doctor.storage_sense": "저장소 센스",
        "doctor.sync_roots": "동기화 폴더",
        "doctor.temp": "TEMP / TMP",
        "doctor.templates": "규칙 템플릿",
        "doctor.user_rules": "사용자 규칙 (rules.d)",
        "doctor.data_dirs": "데이터 폴더",
        "doctor.lock": "데이터 폴더 잠금",
        "doctor.scan_db": "scan.db",
        "doctor.scans": "폴더별 마지막 스캔",
        "doctor.engine": "엔진과 모델",
        "doctor_na": "이 플랫폼에는 해당 없음",
        "doctor_unknown": "알 수 없음",
        "doctor_on": "켜짐",
        "doctor_off": "꺼짐",
        "doctor_none": "없음",
        "doctor_none_found": "찾지 못함",
        "doctor_not_set": "설정 안 됨",
        "doctor_not_found": "찾지 못함",
        "doctor_unreadable": "읽을 수 없음",
        "doctor_not_created": "아직 만들어지지 않음",
        "doctor_frozen": "실행 파일(frozen)",
        "doctor_not_frozen": "Python 설치본(frozen 아님)",
        "doctor_elevated": "관리자 권한으로 실행 중",
        "doctor_not_elevated": "일반 권한",
        "doctor_percent": "{n}%",
        "doctor_policy_value": "NoRecycleFiles {no_recycle}, RecycleBinSize {size}",
        "doctor_not_fixed": "로컬 고정 디스크가 아님 ({kind})",
        "doctor_bin_value": "한도 {cap}, 사용 중 {used}",
        "doctor_sync_value": "{n}개 발견 (첫 번째: {first})",
        "doctor_temp_differs": "{names} 값이 사용자 환경과 이 프로세스에서 다름",
        "doctor_templates_value": "활성 규칙 {enabled}개 중 {usable}개 사용 가능",
        "doctor_user_rules_value": "파일 {files}개, 규칙 {rules}개",
        "doctor_lock_free": "사용 가능",
        "doctor_lock_busy": "다른 whereismygb 프로세스가 사용 중",
        "doctor_scan_db_value": "스키마 v{version}, {size}, 완료된 스캔 {n}개",
        "doctor_scan_db_bad": "{size}, 사용할 수 없음 ({code})",
        "doctor_engine_value": "v0.1에서는 제공하지 않음",
        "doctor_check_failed": "검사 실패: {error}",
        "doctor_summary": "OK {ok}, WARN {warn}, FAIL {fail}, INFO {info}",
        "doctor_exported": "진단 정보를 {path}에 저장했습니다 (사용자 이름, 프로필 경로, SID, "
        "컴퓨터 이름은 가림).",
        "doctor_hint_tier2": "이 플랫폼에서는 whereismygb clean을 쓸 수 없습니다(Windows 전용). "
        "scan과 report는 동작합니다.",
        "doctor_hint_old_windows": "whereismygb는 Windows 10 22H2(빌드 19045) 이상을 지원합니다.",
        "doctor_hint_elevated": "whereismygb clean은 관리자 권한에서 실행을 거부합니다. 일반 "
        '터미널을  쓰거나 runas /trustlevel:0x20000 "whereismygb clean ..."을 사용하세요.',
        "doctor_hint_elevation_unknown": "토큰을 조회하지 못했습니다. whereismygb clean은 이를 "
        "관리자 권한으로 보고 거부합니다.",
        "doctor_hint_long_paths": "260자 이상 경로는 어차피 whereismygb가 휴지통으로 옮기지 "
        "않습니다. 켜면 다른 도구에만 도움이 됩니다.",
        "doctor_hint_vc_runtime": "v0.1에는 필요 없습니다. 로컬 AI 엔진(v0.2)에는 Visual C++ "
        "2015-2022 런타임이 필요합니다.",
        "doctor_hint_cpu": "참고용: 로컬 AI 엔진(v0.2)이 이 정보로 빌드를 고릅니다.",
        "doctor_hint_policy_unknown": "휴지통 정책의 레지스트리 형식이 예상과 다릅니다. 고칠 "
        "때까지 whereismygb clean은 모든 볼륨을 거부합니다.",
        "doctor_hint_no_recycle": "Windows가 휴지통 대신 바로 삭제합니다. 이 정책이 켜져 있는 "
        "동안 whereismygb clean은 모두 거부합니다.",
        "doctor_hint_not_fixed": "whereismygb는 이 드라이브에서 휴지통 이동을 하지 않습니다.",
        "doctor_hint_bin_full": "휴지통이 거의 찼습니다. 탐색기에서 비워야 오래된 항목을 밀어내지 "
        "않고 더 옮길 수 있습니다.",
        "doctor_hint_bin_refused": "whereismygb clean은 이 볼륨의 항목을 거부합니다.",
        "doctor_hint_bin.nuke_on_delete": "휴지통 속성에서 '파일을 휴지통에 버리지 않고 바로 "
        "제거' 대신 '사용자 지정 크기'를 선택하세요.",
        "doctor_hint_bin.capacity_unknown": "탐색기에서 휴지통 속성을 열고 확인을 한 번 누르면 "
        "Windows가 크기를 기록합니다. 그 전까지 whereismygb clean은 이 볼륨을 거부합니다.",
        "doctor_hint_bin.no_recycle_policy": "Windows가 휴지통 대신 바로 삭제합니다. 이 정책이 "
        "켜져 있는 동안 whereismygb clean은 모두 거부합니다.",
        "doctor_hint_bin.unsupported_fs": "whereismygb clean은 NTFS와 ReFS 볼륨만 사용합니다.",
        "doctor_hint_storage_sense": "휴지통으로 옮긴 항목은 약 {days}일 동안만 복원할 수 "
        "있습니다. 위치는 'whereismygb history'에서 볼 수 있습니다.",
        "doctor_hint_sync": "기본적으로 스캔하지 않습니다. 이곳의 삭제는 모든 기기에 동기화됩니다 "
        "(--include-sync-roots, --allow-sync-root).",
        "doctor_hint_temp_unset": "HKCU\\Environment에 TEMP/TMP가 없어 TEMP 규칙이 꺼집니다.",
        "doctor_hint_temp_differs": "whereismygb의 TEMP 규칙은 이 프로세스가 아니라 사용자 환경 "
        "(HKCU\\Environment) 값을 씁니다.",
        "doctor_hint_not_reconciled": "프로필을 스캔 경로와 맞추지 못해 보호 항목만 "
        "표시합니다(fail closed).",
        "doctor_hint_templates": "이번 실행에서 비활성: {ids} ('whereismygb report'의 규칙 알림 "
        "참고).",
        "doctor_hint_user_rules_none": "직접 만든 YAML 규칙은 {folder}에 두세요.",
        "doctor_hint_user_rules_errors": "문제 {n}건. doctor --json 출력이나 "
        "'whereismygb report'의 "
        "규칙 알림을 확인하세요.",
        "doctor_hint_home_refused": "WHEREISMYGB_HOME을 고치거나 해제하세요.",
        "doctor_hint_foreign": "{marker} 마커 없는 폴더가 있어 whereismygb가 쓰지 않습니다. "
        "옮기거나 "
        "다른 WHEREISMYGB_HOME을 고르세요.",
        "doctor_hint_not_created": "첫 'whereismygb scan' 때 만들어집니다.",
        "doctor_hint_lock_busy": "다른 whereismygb 명령이 실행 중입니다. 끝날 때까지 기다리세요.",
        "doctor_hint_no_scan": "먼저 'whereismygb scan'을 실행하세요.",
        "doctor_hint_scan_db": "다음 'whereismygb scan'이 다시 만듭니다.",
        "doctor_hint_scan_old": "whereismygb clean에는 24시간 이내의 스캔이 필요합니다.",
        "doctor_hint_engine": "로컬 AI 분석은 v0.2에서 제공합니다. v0.1은 규칙으로만 판정합니다.",
    }
)

#: Desktop GUI (``whereismygb.gui``, DESIGN §10.5, docs/UI-DESIGN.md). Plain words
#: (Korean 해요체); rule ids, verdict labels and paths only appear under "Details".
MESSAGES["en"].update(
    {
        "gui.nav.drives": "Scan drives",
        "gui.a11y.all": "checked",
        "gui.a11y.some": "partly checked",
        "gui.a11y.none": "not checked",
        "gui.a11y.locked": "cannot be moved",
        "gui.a11y.pick": "pick its items one by one",
        "gui.a11y.drive_on": "selected",
        "gui.a11y.drive_off": "not selected",
        "gui.result.freed": "about {size} to free",
        "gui.result.unreported": "{n:,} item(s) were not reached before the move stopped.",
        "gui.results.select_safe_tip": "Checks only the items the rules allow to pick all at "
        "once; items that need a look are always picked one by one.",
        "gui.doctor.python": "Runtime",
        "gui.doctor.elevation": "Running as administrator",
        "gui.doctor.long_paths": "Long path support",
        "gui.doctor.vc_runtime": "Visual C++ runtime",
        "gui.doctor.cpu": "Processor features (for local AI)",
        "gui.doctor.recycle_policy": "Recycle Bin settings",
        "gui.doctor.temp": "Temporary folder",
        "gui.doctor.templates": "Folders the rules know",
        "gui.doctor.user_rules": "Your own rules",
        "gui.doctor.data_dirs": "WhereIsMyGB's data folder",
        "gui.doctor.lock": "Another WhereIsMyGB running",
        "gui.doctor.scan_db": "Scan database",
        "gui.doctor.scans": "Last scan per place",
        "gui.doctor.engine": "AI engine and models",
        "gui.nav.results": "Results",
        "gui.nav.history": "Cleanup history",
        "gui.nav.about": "Diagnostics & about",
        "gui.nav.trust": "Only items you confirm go to the Recycle Bin. Nothing is deleted "
        "permanently.",
        "gui.drives.title": "Which drives should we scan?",
        "gui.drives.subtitle": "WhereIsMyGB lists the folders and files that use the most "
        "space, largest first, and tells you what they are and whether you can remove them. "
        "File contents are never opened.",
        "gui.drives.loading": "Looking at your drives...",
        "gui.drives.none": "No drive can be listed on this PC. Scan a folder instead.",
        "gui.drives.error": "The drives could not be listed: {message}",
        "gui.drives.system": "Windows drive",
        "gui.drives.free": "{size} free",
        "gui.drives.free_label": "free",
        "gui.drives.low": "Low on space",
        "gui.drives.usage": "{used} of {total} used",
        "gui.drives.last_scan": "Last scanned {when}",
        "gui.drives.hint": "Scanning a whole drive can take a few minutes. OneDrive and other "
        "sync folders, USB drives and network drives are not scanned.",
        "gui.drives.folder": "Scan a folder only...",
        "gui.drives.browse": "Choose a folder...",
        "gui.drives.browse_title": "Folder to scan",
        "gui.drives.last": "Open the last results",
        "gui.drives.start": "Scan {n} drives",
        "gui.drives.start_one": "Scan 1 drive",
        "gui.drives.pick": "Choose a drive to scan",
        "gui.suggest.downloads": "Downloads",
        "gui.suggest.dev": "Development folder",
        "gui.suggest.repos": "Visual Studio projects",
        "gui.suggest.projects": "Projects",
        "gui.suggest.profile": "My whole profile (OneDrive excluded)",
        "gui.scan.title": "Scanning your drives",
        "gui.scan.title_folder": "Scanning the folder",
        "gui.scan.subtitle": "Only names and sizes are read. You can keep using your PC meanwhile.",
        "gui.scan.title_failed": "Some places could not be scanned",
        "gui.scan.subtitle_failed": "{n} could not be scanned and {ok} finished. The reason is "
        "on each card.",
        "gui.scan.state.running": "Scanning",
        "gui.scan.state.judging": "Grading",
        "gui.scan.state.done": "Done",
        "gui.scan.state.failed": "Could not scan",
        "gui.scan.state.cancelled": "Cancelled",
        "gui.scan.state.waiting": "Next, after {before}",
        "gui.scan.state.queued": "Waiting",
        "gui.scan.stat.dirs": "folders checked",
        "gui.scan.stat.files": "files checked",
        "gui.scan.stat.size": "size checked",
        "gui.scan.stat.size_of": "size checked ({used} in use)",
        "gui.scan.step.read": "Read the file list",
        "gui.scan.step.grade": "Grade with the rules",
        "gui.scan.cancel_note": "If you cancel, the drive being scanned is not saved.",
        "gui.scan.cancel": "Cancel scan",
        "gui.scan.cancelling": "Cancelling...",
        "gui.scan.cancelled": "The scan was cancelled. The drive that was being scanned was "
        "not saved.",
        "gui.scan.back": "Back to drives",
        "gui.scan.open_results": "Show what was scanned",
        "gui.results.title": "Found {n:,} items that use a lot of space",
        "gui.results.title_one": "Found 1 item that uses a lot of space",
        "gui.results.title_none": "Nothing large was found",
        "gui.results.where_drives": "Drives {drives}, largest first.",
        "gui.results.where_folder": "{folder}, largest first.",
        "gui.results.where_many": "{n} places, largest first.",
        "gui.results.preselected": "{n:,} safe items are already checked for you.",
        "gui.results.preselected_one": "1 safe item is already checked for you.",
        "gui.results.preselected_none": "Nothing is checked yet.",
        "gui.results.scanned_at": "Scanned {when}.",
        "gui.results.all_drives": "All drives",
        "gui.results.chip_free": "{drive} · {free} free",
        "gui.results.list_all": "Largest first · {n:,} items",
        "gui.results.list_grade": "{grade} · {n:,} items",
        "gui.results.select_safe": "Select all safe",
        "gui.results.defaults": "Default selection",
        "gui.results.clear": "Clear",
        "gui.results.group_desc": "{n:,} items · pick one to see each",
        "gui.results.empty": "Nothing here uses enough space to list.",
        "gui.results.empty_filter": "Nothing in this view.",
        "gui.results.selected": "{n:,} selected",
        "gui.results.freed": "about {size} to free",
        "gui.results.fine": "They go to the Recycle Bin. Space is freed when you empty it.",
        "gui.results.move": "Move to Recycle Bin",
        "gui.grade.meaning.safe": "Recreated or downloaded again when needed",
        "gui.grade.meaning.check": "Check that you no longer use it, then pick it yourself",
        "gui.grade.meaning.danger": "Used by Windows or apps. It can't be selected",
        "gui.detail.pick": "Pick an item to see what it is.",
        "gui.detail.what": "What is it?",
        "gui.detail.why.safe": "Why is it safe?",
        "gui.detail.why.check": "Why does it need a look?",
        "gui.detail.why.danger": "Why can't I select it?",
        "gui.detail.how": "How to clean it up",
        "gui.detail.copy": "Copy",
        "gui.detail.copied": "Copied. Run it yourself: WhereIsMyGB never runs commands.",
        "gui.detail.note.game": "Games are managed by their launcher, so this app does not "
        "move them to the Recycle Bin.",
        "gui.detail.note.danger": "WhereIsMyGB never moves this.",
        "gui.detail.note.check": "WhereIsMyGB does not move this. Clean it up as described above.",
        "gui.detail.note.moved": "Already moved to the Recycle Bin.",
        "gui.detail.members": "Items in this row",
        "gui.detail.one_by_one": "These items can't be picked all at once. Pick them one "
        "by one below.",
        "gui.detail.open": "Open folder",
        "gui.detail.inside": "What's inside",
        "gui.detail.more": "Details",
        "gui.detail.drive": "Drive",
        "gui.detail.rule": "Rule",
        "gui.detail.verdict": "Rule verdict",
        "gui.detail.source": "Sorted by",
        "gui.detail.source.rule": "a rule",
        "gui.detail.source.protected": "the protected list",
        "gui.detail.source.none": "nothing yet (unknown)",
        "gui.detail.block": "Not movable because",
        "gui.detail.scan": "Scan",
        "gui.inside.title": "What's inside",
        "gui.inside.of": "Inside {path} · {size}",
        "gui.inside.empty": "Nothing large inside.",
        "gui.inside.gone": "This folder is no longer in the scan.",
        "gui.inside.up": "Up",
        "gui.notice.denied": "{drive}: {n:,} folders could not be read; their size is not counted.",
        "gui.notice.unusable": "One scan could not be shown. Scan again.",
        "gui.notice.scan_not_found": "One scan is gone. Scan again.",
        "gui.notice.not_completed": "One scan did not finish. Scan again.",
        "gui.notice.scan_not_current": "A newer scan replaced one of these. Scan again.",
        "gui.banner.platform": "Moving to the Recycle Bin works on Windows only. You can still "
        "scan and look at the results.",
        "gui.banner.elevated": "WhereIsMyGB is running as administrator, so it won't move "
        "anything. Close it and open it again normally.",
        "gui.banner.stale": "These results are {hours} hours old. Scan again before moving "
        "anything (results older than 24 hours are not used).",
        "gui.confirm.window": "Move to the Recycle Bin",
        "gui.confirm.title": "Move {n:,} items to the Recycle Bin?",
        "gui.confirm.title_one": "Move 1 item to the Recycle Bin?",
        "gui.confirm.lead_safe": "All of them are Safe.",
        "gui.confirm.lead_mixed": "Make sure you no longer need the items you picked one by one.",
        "gui.confirm.recheck": "Each item is checked once more right before it moves.",
        "gui.confirm.freed": "Expected to free",
        "gui.confirm.bin_size": "Size in the Recycle Bin",
        "gui.confirm.restore": "You can restore them any time until the Recycle Bin is emptied.",
        "gui.confirm.space": "Space on {drives} is freed when you empty the Recycle Bin.",
        "gui.confirm.storage_sense": "Storage Sense empties the Recycle Bin after {days} day(s).",
        "gui.confirm.review": "Includes {n:,} item(s) you picked one by one.",
        "gui.confirm.capacity_over": "The Recycle Bin on {drive} is too small for {count} "
        "({size}); those will not be moved.",
        "gui.confirm.capacity_refused": "{count} ({size}) cannot go to a Recycle Bin: {reason}.",
        "gui.confirm.big_batch": "This is a big batch (over 10 GB or 1,000 items). I have "
        "checked the list.",
        "gui.confirm.move": "Move to Recycle Bin",
        "gui.cancel": "Cancel",
        "gui.execute.title": "Moving to the Recycle Bin...",
        "gui.execute.note": "Each item is checked once more right before it moves.",
        "gui.execute.progress": "{done:,} of {total:,} done",
        "gui.execute.busy_close": "Items are being moved. Please wait until it finishes.",
        "gui.execute.shutdown_reason": "WhereIsMyGB is moving items to the Recycle Bin. "
        "Wait until it finishes.",
        "gui.result.done": "Everything was moved to the Recycle Bin",
        "gui.result.partial": "Some items were not moved",
        "gui.result.none": "Nothing was moved",
        "gui.result.not_completed": "Not finished",
        "gui.result.moved": "Moved",
        "gui.result.not_moved": "Not moved",
        "gui.result.restore": "To undo, restore them from the Recycle Bin.",
        "gui.result.space": "Space is freed when you empty the Recycle Bin.",
        "gui.result.see_reasons": "Each item that was not moved says why in the list.",
        "gui.result.alarm": "Alarm: an item was deleted permanently instead of going to the "
        "Recycle Bin, so the rest was stopped. Check the cleanup history.",
        "gui.result.unfinished": "An item may have left its folder without a known result. "
        "Check the Recycle Bin.",
        "gui.result.check_bin": "check the Recycle Bin",
        "gui.result.history": "See cleanup history",
        "gui.result.home": "Back to drives",
        "gui.outcome.recycled": "Moved",
        "gui.outcome.refused": "Refused",
        "gui.outcome.skipped": "Skipped",
        "gui.outcome.permanent": "DELETED PERMANENTLY",
        "gui.outcome.error": "Error",
        "gui.outcome.interrupted": "Interrupted",
        "gui.outcome.timeout": "Timed out",
        "gui.outcome.not_included": "Not moved",
        "gui.outcome.orphaned": "Interrupted",
        "gui.reason.sync_root": "inside a cloud sync folder",
        "gui.reason.not_bulk": "needs a look: pick it yourself",
        "gui.reason.reparse": "it is a link or junction",
        "gui.reason.ancestor_reparse": "it is inside a link or junction",
        "gui.reason.identity_changed": "replaced by another item since the scan",
        "gui.reason.identity_unknown": "it cannot be identified; scan again",
        "gui.reason.scan_not_found": "the scan is gone; scan again",
        "gui.reason.scan_too_old": "the results are older than 24 hours; scan again",
        "gui.reason.scan_not_current": "a newer scan exists; scan again",
        "gui.reason.not_confirmed": "not the item you confirmed (the scan changed)",
        "gui.reason.path_too_long": "the path is too long (260 characters or more)",
        "gui.reason.link_inside": "it contains a link or junction",
        "gui.reason.batch_aborted": "stopped before its turn",
        "gui.reason.executor_error": "the Recycle Bin mover failed",
        "gui.reason.timeout": "Windows did not answer in time",
        "gui.reason.shell_refused": "Windows refused to move it (nothing changed)",
        "gui.reason.policy_unknown": "the Recycle Bin settings cannot be read",
        "gui.reason.permanent_delete": "deleted permanently instead of recycled",
        "gui.reason.orphaned": "interrupted: check the Recycle Bin",
        "gui.reason.bin_capacity": "the Recycle Bin is too small",
        "gui.reason.app_running": "the app that uses it is running",
        "gui.reason.budget_exceeded": "too big to check again in time",
        "gui.history.title": "Cleanup history",
        "gui.history.subtitle": "What WhereIsMyGB moved to the Recycle Bin. You can "
        "restore it from there.",
        "gui.history.empty": "Nothing has been moved yet.",
        "gui.history.col.when": "Time",
        "gui.history.col.outcome": "Result",
        "gui.history.col.size": "Size",
        "gui.history.col.path": "Original location",
        "gui.history.col.in_bin": "In the Recycle Bin",
        "gui.about.title": "Diagnostics & about",
        "gui.about.subtitle": "Checks that WhereIsMyGB can work safely on this PC.",
        "gui.about.version": "WhereIsMyGB {version} (preview, MIT licence)",
        "gui.about.qt": "Uses Qt {qt} through PySide6 {pyside} under the LGPL-3.0.",
        "gui.about.notices": "Third-party licences",
        "gui.about.license": "Licence",
        "gui.about.lgpl": "LGPL-3.0 (Qt)",
        "gui.about.run": "Run diagnostics",
        "gui.about.running": "Checking...",
        "gui.about.hint": "Nothing is changed while it checks.",
        "gui.about.summary": "{ok} OK · {warn} to look at · {fail} problems · {info} for "
        "information",
        "gui.status.ok": "OK",
        "gui.status.warn": "Look",
        "gui.status.fail": "Problem",
        "gui.status.info": "Info",
        "gui.error.scan": "The scan could not run: {message}",
        "gui.error.results": "The results could not be loaded: {message}",
        "gui.error.execute": "The move stopped: {message} The history shows what was moved.",
        "gui.error.history": "The history could not be read: {message}",
        "gui.busy": "Another task is still running. Try again when it has finished.",
        "gui.err.lock_busy": "Another WhereIsMyGB (or whereismygb) is running. Wait for it to "
        "finish and try again.",
        "gui.err.remote": "Network and mapped drives are never scanned.",
        "gui.err.sync_root": "This folder is in a cloud sync folder such as OneDrive. Storage "
        "Advisor does not scan or clean sync folders: deleting there removes the files on every "
        "device.",
        "gui.err.not_found": "The folder does not exist.",
        "gui.err.not_a_directory": "This is not a folder.",
        "gui.err.device_path": "Device paths are never scanned.",
        "gui.err.elevated": "Running as administrator: nothing is moved. Open WhereIsMyGB "
        "again normally.",
        "gui.err.not_windows": "Moving to the Recycle Bin works on Windows only.",
        "gui.err.scan_too_old": "These results are older than 24 hours. Scan again.",
        "gui.err.scan_not_current": "This is no longer the latest scan of this place. Scan again.",
        "gui.err.no_scan": "There is no scan yet. Scan a drive first.",
        "gui.err.executor_unavailable": "The Recycle Bin mover could not start.",
        "gui.err.scan_not_found": "The scan these items came from no longer exists. Scan again.",
        "gui.err.unreadable": "The folder cannot be read.",
        "gui.err.bad_name": "The folder name cannot be used.",
        "gui.err.unc": "Network locations are not supported.",
        "gui.err.disk_full": "The disk is full; the scan database cannot be written.",
        "gui.err.writer_failed": "The scan database could not be written.",
        "gui.err.not_owned": "A folder WhereIsMyGB would use exists but is not its own; it "
        "is left alone. Choose another WHEREISMYGB_HOME or move that folder away.",
        "gui.err.protected_folder": "WHEREISMYGB_HOME points to a protected folder.",
        "gui.err.drive_root": "WHEREISMYGB_HOME cannot be a drive root.",
        "gui.err.reparse": "The folder is a link or junction; links are never followed.",
        "gui.err.root_is_reparse": "The folder is a link or junction; links are never followed.",
        "gui.err.unresolvable": "The folder path cannot be resolved.",
        "gui.err.not_absolute": "WHEREISMYGB_HOME must be a full path.",
        "gui.err.not_one_scan": "The selection does not come from one scan. Open the results "
        "again.",
        "gui.warn.root_cloud_tagged": "This folder is a cloud sync folder; only its local "
        "contents are counted.",
        "gui.warn.volume_path_failed": "The drive could not be examined; sizes may be approximate.",
        "gui.warn.subst_drive": "This is a SUBST drive; the real folder behind it was scanned.",
        "gui.warn.media_unknown": "The storage type is unknown, so the scan ran one folder at a "
        "time.",
        "gui.warn.disk_free_failed": "The free space of the drive could not be read.",
        "gui.warn.elevation_unknown": "Whether WhereIsMyGB runs as administrator could not be "
        "checked; moving is refused to be safe.",
        "gui.warn.data_in_sync_root": "WhereIsMyGB's data folder is inside a cloud sync "
        "folder, so the scan database is uploaded. Set WHEREISMYGB_HOME to a local folder.",
        "gui.block.reparse_point": "link or junction",
        "gui.block.name_not_unicode": "the name cannot be read correctly",
        "gui.block.cloud_placeholder": "cloud-only file",
        "gui.block.incomplete_listing": "not fully listed",
        "gui.block.contains_protected": "contains protected items",
        "gui.block.requires_admin": "needs administrator rights",
        "gui.block.structural": "system folder",
        "gui.block.explain_only": "explained only; check it yourself",
        "gui_unavailable.install": "The WhereIsMyGB window needs PySide6. Install it "
        'with:\n    pip install "whereismygb[gui]"\nThe command-line tool (whereismygb) works '
        "without it.",
        "gui_unavailable.frozen": "This whereismygb.exe is the command-line tool and has no "
        "window. "
        "Open WhereIsMyGB from the Start menu (WhereIsMyGB-App.exe) instead.",
    }
)
MESSAGES["ko"].update(
    {
        "gui.nav.drives": "드라이브 검사",
        "gui.a11y.all": "선택됨",
        "gui.a11y.some": "일부 선택됨",
        "gui.a11y.none": "선택 안 됨",
        "gui.a11y.locked": "옮길 수 없음",
        "gui.a11y.pick": "항목을 하나씩 골라야 함",
        "gui.a11y.drive_on": "선택됨",
        "gui.a11y.drive_off": "선택 안 됨",
        "gui.result.freed": "확보 예상 {size}",
        "gui.result.unreported": "옮기기가 멈춰서 {n:,}개는 차례가 오지 않았어요.",
        "gui.results.select_safe_tip": "규칙이 한꺼번에 골라도 된다고 한 항목만 골라요. 확인이 "
        "필요한 항목은 언제나 하나씩 골라요.",
        "gui.doctor.python": "실행 환경",
        "gui.doctor.elevation": "관리자 권한으로 실행 중인지",
        "gui.doctor.long_paths": "긴 경로 지원",
        "gui.doctor.vc_runtime": "Visual C++ 런타임",
        "gui.doctor.cpu": "프로세서 기능(로컬 AI용)",
        "gui.doctor.recycle_policy": "휴지통 설정",
        "gui.doctor.temp": "임시 폴더",
        "gui.doctor.templates": "규칙이 아는 폴더",
        "gui.doctor.user_rules": "내가 추가한 규칙",
        "gui.doctor.data_dirs": "WhereIsMyGB 데이터 폴더",
        "gui.doctor.lock": "다른 WhereIsMyGB가 실행 중인지",
        "gui.doctor.scan_db": "검사 데이터베이스",
        "gui.doctor.scans": "위치별 마지막 검사",
        "gui.doctor.engine": "AI 엔진과 모델",
        "gui.nav.results": "검사 결과",
        "gui.nav.history": "정리 기록",
        "gui.nav.about": "진단 및 정보",
        "gui.nav.trust": "확인한 항목만 휴지통으로 옮겨요. 영구 삭제는 하지 않아요.",
        "gui.drives.title": "어느 드라이브를 검사할까요?",
        "gui.drives.subtitle": "공간을 많이 쓰는 폴더와 파일을 크기순으로 찾고, 무엇인지와 "
        "지워도 되는지 알려 드려요. 파일 내용은 열지 않아요.",
        "gui.drives.loading": "드라이브를 확인하고 있어요…",
        "gui.drives.none": "이 PC에서는 드라이브 목록을 볼 수 없어요. 특정 폴더만 검사해 주세요.",
        "gui.drives.error": "드라이브 목록을 읽지 못했어요: {message}",
        "gui.drives.system": "Windows 설치 드라이브",
        "gui.drives.free": "{size} 남음",
        "gui.drives.free_label": "남음",
        "gui.drives.low": "공간 부족",
        "gui.drives.usage": "{total} 중 {used} 사용",
        "gui.drives.last_scan": "마지막 검사 {when}",
        "gui.drives.hint": "드라이브 전체를 검사하면 몇 분 걸릴 수 있어요. OneDrive 같은 동기화 "
        "폴더와 USB·네트워크 드라이브는 검사하지 않아요.",
        "gui.drives.folder": "특정 폴더만 검사…",
        "gui.drives.browse": "폴더 고르기…",
        "gui.drives.browse_title": "검사할 폴더",
        "gui.drives.last": "지난 검사 결과 보기",
        "gui.drives.start": "드라이브 {n}개 검사 시작",
        "gui.drives.start_one": "드라이브 1개 검사 시작",
        "gui.drives.pick": "검사할 드라이브를 골라 주세요",
        "gui.suggest.downloads": "다운로드",
        "gui.suggest.dev": "개발 폴더",
        "gui.suggest.repos": "Visual Studio 프로젝트",
        "gui.suggest.projects": "프로젝트",
        "gui.suggest.profile": "내 프로필 전체(OneDrive 제외)",
        "gui.scan.title": "드라이브를 검사하고 있어요",
        "gui.scan.title_folder": "폴더를 검사하고 있어요",
        "gui.scan.subtitle": "파일 이름과 크기만 읽어요. 검사하는 동안 다른 일을 해도 괜찮아요.",
        "gui.scan.title_failed": "검사하지 못한 곳이 있어요",
        "gui.scan.subtitle_failed": "{n}곳은 검사하지 못했고 {ok}곳은 마쳤어요. 이유는 카드마다 "
        "적혀 있어요.",
        "gui.scan.state.running": "검사 중",
        "gui.scan.state.judging": "등급 매기는 중",
        "gui.scan.state.done": "완료",
        "gui.scan.state.failed": "검사하지 못했어요",
        "gui.scan.state.cancelled": "취소됨",
        "gui.scan.state.waiting": "{before} 다음에 검사",
        "gui.scan.state.queued": "대기 중",
        "gui.scan.stat.dirs": "확인한 폴더",
        "gui.scan.stat.files": "확인한 파일",
        "gui.scan.stat.size": "확인한 크기",
        "gui.scan.stat.size_of": "확인한 크기 (사용 중 {used})",
        "gui.scan.step.read": "파일 목록 읽기",
        "gui.scan.step.grade": "규칙으로 등급 매기기",
        "gui.scan.cancel_note": "취소하면 지금 검사 중인 드라이브는 저장하지 않아요.",
        "gui.scan.cancel": "검사 취소",
        "gui.scan.cancelling": "취소하는 중…",
        "gui.scan.cancelled": "검사를 취소했어요. 검사 중이던 드라이브는 저장하지 않았어요.",
        "gui.scan.back": "드라이브 선택으로",
        "gui.scan.open_results": "검사한 결과 보기",
        "gui.results.title": "공간을 많이 쓰는 항목 {n:,}개를 찾았어요",
        "gui.results.title_one": "공간을 많이 쓰는 항목 1개를 찾았어요",
        "gui.results.title_none": "크게 공간을 쓰는 항목을 찾지 못했어요",
        "gui.results.where_drives": "{drives} 드라이브를 크기순으로 정리했어요.",
        "gui.results.where_folder": "{folder} 폴더를 크기순으로 정리했어요.",
        "gui.results.where_many": "{n}곳을 크기순으로 정리했어요.",
        "gui.results.preselected": "안전한 항목 {n:,}개를 미리 골라 두었어요.",
        "gui.results.preselected_one": "안전한 항목 1개를 미리 골라 두었어요.",
        "gui.results.preselected_none": "미리 고른 항목은 없어요.",
        "gui.results.scanned_at": "{when} 검사",
        "gui.results.all_drives": "모든 드라이브",
        "gui.results.chip_free": "{drive} · {free} 남음",
        "gui.results.list_all": "크기순 · 전체 {n:,}개",
        "gui.results.list_grade": "{grade} · {n:,}개",
        "gui.results.select_safe": "안전 항목 모두 고르기",
        "gui.results.defaults": "처음 선택으로",
        "gui.results.clear": "모두 해제",
        "gui.results.group_desc": "항목 {n:,}개 · 눌러서 하나씩 보기",
        "gui.results.empty": "보여 드릴 만큼 큰 항목이 없어요.",
        "gui.results.empty_filter": "이 보기에는 항목이 없어요.",
        "gui.results.selected": "{n:,}개 선택",
        "gui.results.freed": "확보 예상 {size}",
        "gui.results.fine": "휴지통으로 옮겨요. 휴지통을 비우면 공간이 생겨요.",
        "gui.results.move": "휴지통으로 옮기기",
        "gui.grade.meaning.safe": "옮겨도 다시 생기거나 다시 받을 수 있어요",
        "gui.grade.meaning.check": "쓰는지 직접 확인한 뒤 골라 주세요",
        "gui.grade.meaning.danger": "Windows나 앱이 쓰는 파일이에요. 고를 수 없어요",
        "gui.detail.pick": "항목을 고르면 무엇인지 알려 드려요.",
        "gui.detail.what": "무엇인가요?",
        "gui.detail.why.safe": "왜 안전한가요?",
        "gui.detail.why.check": "왜 확인이 필요한가요?",
        "gui.detail.why.danger": "왜 고를 수 없나요?",
        "gui.detail.how": "이렇게 정리하세요",
        "gui.detail.copy": "복사",
        "gui.detail.copied": "복사했어요. 명령은 직접 실행해 주세요. WhereIsMyGB는 명령을 "
        "실행하지 않아요.",
        "gui.detail.note.game": "게임은 런처가 관리해서 이 앱에서 휴지통으로 옮기지 않아요.",
        "gui.detail.note.danger": "이 항목은 이 앱에서 절대 옮기지 않아요.",
        "gui.detail.note.check": "이 앱에서는 옮기지 않아요. 위의 방법으로 직접 정리해 주세요.",
        "gui.detail.note.moved": "이미 휴지통으로 옮겼어요.",
        "gui.detail.members": "이 줄에 묶인 항목",
        "gui.detail.one_by_one": "이 줄의 항목은 한꺼번에 고를 수 없어요. 아래에서 하나씩 "
        "골라 주세요.",
        "gui.detail.open": "폴더 열기",
        "gui.detail.inside": "안에서 큰 것 보기",
        "gui.detail.more": "자세히",
        "gui.detail.drive": "드라이브",
        "gui.detail.rule": "규칙",
        "gui.detail.verdict": "규칙 판정",
        "gui.detail.source": "분류 근거",
        "gui.detail.source.rule": "규칙",
        "gui.detail.source.protected": "보호 목록",
        "gui.detail.source.none": "아직 없음(알 수 없음)",
        "gui.detail.block": "옮길 수 없는 이유",
        "gui.detail.scan": "검사",
        "gui.inside.title": "안에 있는 큰 항목",
        "gui.inside.of": "{path} 안 · {size}",
        "gui.inside.empty": "안에 큰 항목이 없어요.",
        "gui.inside.gone": "이 폴더는 이제 검사 결과에 없어요.",
        "gui.inside.up": "위로",
        "gui.notice.denied": "{drive}: 읽지 못한 폴더 {n:,}개는 크기에 들어가지 않았어요.",
        "gui.notice.unusable": "검사 결과 하나를 보여 드릴 수 없어요. 다시 검사해 주세요.",
        "gui.notice.scan_not_found": "검사 결과 하나가 없어졌어요. 다시 검사해 주세요.",
        "gui.notice.not_completed": "끝나지 않은 검사가 있어요. 다시 검사해 주세요.",
        "gui.notice.scan_not_current": "더 새로운 검사가 있어요. 다시 검사해 주세요.",
        "gui.banner.platform": "휴지통으로 옮기기는 Windows에서만 돼요. 검사와 결과 보기는 할 수 "
        "있어요.",
        "gui.banner.elevated": "관리자 권한으로 실행 중이라 아무것도 옮기지 않아요. 닫은 뒤 일반 "
        "권한으로 다시 열어 주세요.",
        "gui.banner.stale": "{hours}시간 전에 검사한 결과예요. 옮기려면 다시 검사해 "
        "주세요(24시간이 지난 결과로는 옮기지 않아요).",
        "gui.confirm.window": "휴지통으로 옮기기",
        "gui.confirm.title": "{n:,}개를 휴지통으로 옮길까요?",
        "gui.confirm.title_one": "1개를 휴지통으로 옮길까요?",
        "gui.confirm.lead_safe": "모두 안전 등급이에요.",
        "gui.confirm.lead_mixed": "하나씩 직접 고른 항목은 정말 쓰지 않는지 한 번 더 살펴 주세요.",
        "gui.confirm.recheck": "옮기기 직전에 항목마다 한 번 더 확인해요.",
        "gui.confirm.freed": "확보 예상",
        "gui.confirm.bin_size": "휴지통에 들어갈 크기",
        "gui.confirm.restore": "휴지통을 비우기 전까지 언제든 되돌릴 수 있어요.",
        "gui.confirm.space": "휴지통을 비워야 {drives}에 공간이 생겨요.",
        "gui.confirm.storage_sense": "저장소 센스가 {days}일 뒤 휴지통을 비워요.",
        "gui.confirm.review": "하나씩 직접 고른 항목 {n:,}개가 들어 있어요.",
        "gui.confirm.capacity_over": "{drive}의 휴지통 공간이 모자라 {count}({size})는 옮기지 "
        "않아요.",
        "gui.confirm.capacity_refused": "{count}({size})는 휴지통으로 보낼 수 없어요: {reason}.",
        "gui.confirm.big_batch": "큰 작업이에요(10 GB 또는 1,000개 초과). 목록을 확인했어요.",
        "gui.confirm.move": "휴지통으로 옮기기",
        "gui.cancel": "취소",
        "gui.execute.title": "휴지통으로 옮기고 있어요",
        "gui.execute.note": "옮기기 직전에 항목마다 한 번 더 확인해요.",
        "gui.execute.progress": "{total:,}개 중 {done:,}개 완료",
        "gui.execute.busy_close": "항목을 옮기고 있어요. 끝날 때까지 기다려 주세요.",
        "gui.execute.shutdown_reason": "WhereIsMyGB가 항목을 휴지통으로 옮기고 있어요. "
        "끝날 때까지 기다려 주세요.",
        "gui.result.done": "휴지통으로 모두 옮겼어요",
        "gui.result.partial": "일부는 옮기지 못했어요",
        "gui.result.none": "아무것도 옮기지 않았어요",
        "gui.result.not_completed": "끝까지 하지 못했어요",
        "gui.result.moved": "옮긴 항목",
        "gui.result.not_moved": "옮기지 않은 항목",
        "gui.result.restore": "되돌리려면 휴지통에서 복원하세요.",
        "gui.result.space": "휴지통을 비우면 공간이 생겨요.",
        "gui.result.see_reasons": "옮기지 않은 항목은 목록에 이유가 적혀 있어요.",
        "gui.result.alarm": "경보: 한 항목이 휴지통이 아니라 영구 삭제됐어요. 그래서 나머지는 "
        "멈췄어요. 정리 기록을 확인하세요.",
        "gui.result.unfinished": "어떤 항목은 원래 폴더를 떠났지만 결과를 알 수 없어요. 휴지통을 "
        "확인하세요.",
        "gui.result.check_bin": "휴지통을 확인하세요",
        "gui.result.history": "정리 기록 보기",
        "gui.result.home": "처음으로",
        "gui.outcome.recycled": "옮김",
        "gui.outcome.refused": "거부됨",
        "gui.outcome.skipped": "건너뜀",
        "gui.outcome.permanent": "영구 삭제됨",
        "gui.outcome.error": "오류",
        "gui.outcome.interrupted": "중단됨",
        "gui.outcome.timeout": "시간 초과",
        "gui.outcome.not_included": "옮기지 않음",
        "gui.outcome.orphaned": "중단됨",
        "gui.reason.sync_root": "클라우드 동기화 폴더 안에 있음",
        "gui.reason.not_bulk": "확인 필요: 직접 골라야 함",
        "gui.reason.reparse": "링크 또는 정션임",
        "gui.reason.ancestor_reparse": "링크 또는 정션 안에 있음",
        "gui.reason.identity_changed": "검사 뒤 다른 항목으로 바뀜",
        "gui.reason.identity_unknown": "확인할 수 없음, 다시 검사해 주세요",
        "gui.reason.scan_not_found": "검사 결과가 없어짐, 다시 검사해 주세요",
        "gui.reason.scan_too_old": "24시간이 지난 결과, 다시 검사해 주세요",
        "gui.reason.scan_not_current": "더 새로운 검사가 있음, 다시 검사해 주세요",
        "gui.reason.not_confirmed": "확인한 항목이 아님(검사가 바뀜)",
        "gui.reason.path_too_long": "경로가 너무 김(260자 이상)",
        "gui.reason.link_inside": "링크 또는 정션이 들어 있음",
        "gui.reason.batch_aborted": "차례가 오기 전에 멈춤",
        "gui.reason.executor_error": "휴지통 이동 기능 오류",
        "gui.reason.timeout": "Windows가 제때 응답하지 않음",
        "gui.reason.shell_refused": "Windows가 옮기기를 거부함(바뀐 것 없음)",
        "gui.reason.policy_unknown": "휴지통 설정을 읽을 수 없음",
        "gui.reason.permanent_delete": "휴지통 대신 영구 삭제됨",
        "gui.reason.orphaned": "중단됨: 휴지통을 확인하세요",
        "gui.reason.bin_capacity": "휴지통 공간이 모자람",
        "gui.reason.app_running": "쓰는 앱이 실행 중",
        "gui.reason.budget_exceeded": "너무 커서 제시간에 다시 확인할 수 없음",
        "gui.history.title": "정리 기록",
        "gui.history.subtitle": "WhereIsMyGB가 휴지통으로 옮긴 항목이에요. 휴지통에서 되돌릴 "
        "수 있어요.",
        "gui.history.empty": "아직 옮긴 항목이 없어요.",
        "gui.history.col.when": "시각",
        "gui.history.col.outcome": "결과",
        "gui.history.col.size": "크기",
        "gui.history.col.path": "원래 위치",
        "gui.history.col.in_bin": "휴지통에 있음",
        "gui.about.title": "진단 및 정보",
        "gui.about.subtitle": "이 PC에서 WhereIsMyGB가 안전하게 동작할 수 있는지 확인해요.",
        "gui.about.version": "WhereIsMyGB {version} (미리 보기, MIT 라이선스)",
        "gui.about.qt": "PySide6 {pyside}를 통해 Qt {qt}를 LGPL-3.0으로 사용해요.",
        "gui.about.notices": "타사 라이선스",
        "gui.about.license": "라이선스",
        "gui.about.lgpl": "LGPL-3.0 (Qt)",
        "gui.about.run": "진단 실행",
        "gui.about.running": "확인하고 있어요…",
        "gui.about.hint": "확인하는 동안 아무것도 바꾸지 않아요.",
        "gui.about.summary": "정상 {ok} · 주의 {warn} · 문제 {fail} · 정보 {info}",
        "gui.status.ok": "정상",
        "gui.status.warn": "주의",
        "gui.status.fail": "문제",
        "gui.status.info": "정보",
        "gui.error.scan": "검사하지 못했어요: {message}",
        "gui.error.results": "결과를 불러오지 못했어요: {message}",
        "gui.error.execute": "옮기기가 멈췄어요: {message} 옮긴 항목은 정리 기록에서 볼 수 있어요.",
        "gui.error.history": "기록을 읽지 못했어요: {message}",
        "gui.busy": "다른 작업이 아직 진행 중이에요. 끝난 뒤 다시 해 주세요.",
        "gui.err.lock_busy": "다른 WhereIsMyGB(또는 whereismygb)가 실행 중이에요. 끝난 뒤 다시 해 "
        "주세요.",
        "gui.err.remote": "네트워크 드라이브와 연결된 드라이브는 검사하지 않아요.",
        "gui.err.sync_root": "OneDrive 같은 클라우드 동기화 폴더 안이에요. 동기화 폴더에서 지우면 "
        "모든 기기에서 사라지기 때문에 검사하거나 정리하지 않아요.",
        "gui.err.not_found": "폴더가 없어요.",
        "gui.err.not_a_directory": "폴더가 아니에요.",
        "gui.err.device_path": "장치 경로는 검사하지 않아요.",
        "gui.err.elevated": "관리자 권한으로 실행 중이라 옮기지 않아요. WhereIsMyGB를 일반 "
        "권한으로 다시 열어 주세요.",
        "gui.err.not_windows": "휴지통으로 옮기기는 Windows에서만 돼요.",
        "gui.err.scan_too_old": "24시간이 지난 검사 결과예요. 다시 검사해 주세요.",
        "gui.err.scan_not_current": "이 위치의 최신 검사 결과가 아니에요. 다시 검사해 주세요.",
        "gui.err.no_scan": "아직 검사한 적이 없어요. 먼저 드라이브를 검사해 주세요.",
        "gui.err.executor_unavailable": "휴지통 이동 기능을 시작하지 못했어요.",
        "gui.err.scan_not_found": "이 항목들을 찾은 검사 결과가 이제 없어요. 다시 검사해 주세요.",
        "gui.err.unreadable": "폴더를 읽을 수 없어요.",
        "gui.err.bad_name": "쓸 수 없는 폴더 이름이에요.",
        "gui.err.unc": "네트워크 위치는 지원하지 않아요.",
        "gui.err.disk_full": "디스크가 가득 차서 검사 데이터베이스를 쓸 수 없어요.",
        "gui.err.writer_failed": "검사 데이터베이스를 쓰지 못했어요.",
        "gui.err.not_owned": "WhereIsMyGB가 쓸 폴더 자리에 다른 폴더가 있어 건드리지 "
        "않았어요. 다른 WHEREISMYGB_HOME을 고르거나 그 폴더를 옮겨 주세요.",
        "gui.err.protected_folder": "WHEREISMYGB_HOME이 보호된 폴더를 가리켜요.",
        "gui.err.drive_root": "WHEREISMYGB_HOME은 드라이브 루트일 수 없어요.",
        "gui.err.reparse": "링크 또는 정션 폴더예요. 링크는 따라가지 않아요.",
        "gui.err.root_is_reparse": "링크 또는 정션 폴더예요. 링크는 따라가지 않아요.",
        "gui.err.unresolvable": "폴더 경로를 확인할 수 없어요.",
        "gui.err.not_absolute": "WHEREISMYGB_HOME은 전체 경로여야 해요.",
        "gui.err.not_one_scan": "선택한 항목이 한 검사에서 나온 것이 아니에요. 결과를 다시 열어 "
        "주세요.",
        "gui.warn.root_cloud_tagged": "클라우드 동기화 폴더예요. 이 PC에 있는 내용만 셌어요.",
        "gui.warn.volume_path_failed": "드라이브를 확인하지 못해 크기가 대략적일 수 있어요.",
        "gui.warn.subst_drive": "SUBST 드라이브예요. 실제 폴더를 검사했어요.",
        "gui.warn.media_unknown": "저장 장치 종류를 알 수 없어 폴더를 하나씩 검사했어요.",
        "gui.warn.disk_free_failed": "드라이브의 남은 공간을 읽지 못했어요.",
        "gui.warn.elevation_unknown": "관리자 권한인지 확인하지 못해서, 안전을 위해 옮기지 않아요.",
        "gui.warn.data_in_sync_root": "WhereIsMyGB 데이터 폴더가 클라우드 동기화 폴더 안에 "
        "있어 검사 데이터베이스가 업로드돼요. WHEREISMYGB_HOME을 이 PC의 폴더로 지정해 주세요.",
        "gui.block.reparse_point": "링크 또는 정션",
        "gui.block.name_not_unicode": "이름을 올바르게 읽을 수 없음",
        "gui.block.cloud_placeholder": "클라우드에만 있는 파일",
        "gui.block.incomplete_listing": "목록을 끝까지 읽지 못함",
        "gui.block.contains_protected": "보호 항목이 들어 있음",
        "gui.block.requires_admin": "관리자 권한이 필요함",
        "gui.block.structural": "시스템 폴더",
        "gui.block.explain_only": "설명만 하는 항목, 직접 확인하세요",
        "gui_unavailable.install": "WhereIsMyGB 창을 쓰려면 PySide6가 필요합니다. 다음으로 "
        '설치하세요:\n    pip install "whereismygb[gui]"\n명령줄 도구(whereismygb)는 없이도 '
        "동작합니다.",
        "gui_unavailable.frozen": "이 whereismygb.exe는 창이 없는 명령줄 도구입니다. 시작 메뉴에서 "
        "WhereIsMyGB(WhereIsMyGB-App.exe)를 여세요.",
    }
)


#: Space view (``session.space`` / ``session.explain``, ADR-0011) and the drive list
#: (``session.drives``). Grades are display labels over the rule verdict; they never
#: change what can be selected.
MESSAGES["en"].update(
    {
        "gui.block.drive_root_child": "directly at the top of a drive",
        "space.grade.safe": "Safe",
        "space.grade.check": "Needs a look",
        "space.grade.danger": "Don't touch",
        "space.why.safe": "A rule recognises it as data that programs recreate or download "
        "again when needed.",
        "space.why.likely_safe": "A rule recognises it as something that can be recreated, "
        "usually by reinstalling or downloading it again. It is not checked for you.",
        "space.why.review": "A rule recognises it, but it may hold something you still need. "
        "Look at it first; it is only moved if you check it yourself.",
        "space.why.unmatched": "No rule recognises this folder, so WhereIsMyGB cannot "
        "tell what it is. Look at it first; it is only moved if you check it yourself.",
        "space.why.file": "No rule covers single files like this, so WhereIsMyGB cannot "
        "tell whether you still need it. It does not move it.",
        "space.why.advisory": "It is managed by its own program. WhereIsMyGB does not move it.",
        "space.why.protected": "It is on WhereIsMyGB's protected list. WhereIsMyGB never moves it.",
        "space.why.protected_area": "It is inside a protected system folder. WhereIsMyGB "
        "never moves anything there.",
        "space.why.structural": "It is a system folder. WhereIsMyGB never moves it.",
        "space.why.sync": "It is inside a cloud sync folder: removing it also removes it from "
        "the cloud and your other devices.",
        "space.blocked": "WhereIsMyGB can't move it now: {reason}.",
        "space.how.move": "Check it to move it to the Recycle Bin. You can restore it from "
        "there; the space is freed when the Recycle Bin is emptied.",
        "space.how.yourself": "If you no longer need it, delete it yourself in File Explorer.",
        "space.how.regenerates": "Afterwards: {note}",
        "space.how.unknown_rule": "Its rule is not loaded any more; scan again.",
        "space.group.count": "{title} ({n:,} items)",
        "space.title.in": "{title} · {where}",
        "space.what.cat.system": "Temporary or cached data of Windows.",
        "space.what.cat.browser": "Cached web pages, images and scripts of a web browser.",
        "space.what.cat.app": "Cached data of a desktop app.",
        "space.what.cat.dev": "Files a development tool created: dependencies, build output "
        "or caches.",
        "space.what.cat.ml": "Downloaded AI models or datasets.",
        "space.what.cat.container": "Data of containers or virtual machines.",
        "space.what.cat.downloads": "Something you downloaded, such as an installer.",
        "space.what.cat.korea": "Data of a Korean app.",
        "space.what.cat.game": "A game, or data that games and the graphics driver keep.",
        "space.unmatched.description": "Large folder no rule explains",
        "space.unmatched.what": "A large folder WhereIsMyGB has no rule for.",
        "space.file.what": "A single large file in {where}.",
        "space.file.kind.video": "Video file",
        "space.file.kind.disk_image": "Disk image",
        "space.file.kind.archive": "Compressed archive",
        "space.file.kind.installer": "Installer",
        "space.file.kind.backup": "Backup file",
        "space.file.kind.dump": "Memory dump",
        "space.file.kind.other": "Large file",
        "space.cat.windows.title": "Windows system folder",
        "space.cat.windows.what": "Windows itself: system files, drivers, updates and the "
        "component store.",
        "space.cat.windows.how": "Old updates and temporary system files are removed safely "
        "by Disk Cleanup (Clean up system files) or Settings > System > Storage > Temporary "
        "files.",
        "space.cat.program_files.title": "Installed programs",
        "space.cat.program_files.what": "Programs installed on this PC.",
        "space.cat.program_files.how": "Uninstall programs you no longer use in Settings > "
        "Apps > Installed apps. Deleting a program folder breaks the program and its "
        "uninstaller.",
        "space.cat.program_data.title": "Shared program data (ProgramData)",
        "space.cat.program_data.what": "Settings and data that programs keep for every user "
        "of this PC.",
        "space.cat.program_data.how": "Uninstall programs you no longer use. Large folders "
        "inside it are listed separately.",
        "space.cat.package_cache.title": "Installer cache (Package Cache)",
        "space.cat.package_cache.what": "Copies of installers that programs need to repair or "
        "uninstall themselves.",
        "space.cat.package_cache.how": "Without them, repairing or removing those programs "
        "fails. Uninstall programs you no longer use instead.",
        "space.cat.paging_file.title": "Virtual memory file",
        "space.cat.paging_file.what": "Windows uses this file as extra memory when RAM runs "
        "short (pagefile.sys, swapfile.sys).",
        "space.cat.paging_file.how": "Leave it to Windows: it sizes the file itself. Making it "
        "smaller is an advanced setting (System properties > Advanced > Performance > Virtual "
        "memory) and can make programs crash when memory runs out.",
        "space.cat.hibernation_file.title": "Hibernation file",
        "space.cat.hibernation_file.what": "Holds the contents of memory while the PC "
        "hibernates; Fast startup uses it too (hiberfil.sys).",
        "space.cat.hibernation_file.how": "If you never hibernate, an administrator can turn "
        "hibernation off, which also removes this file and turns off Fast startup: run "
        "powercfg /h off in a terminal opened as administrator. WhereIsMyGB never runs "
        "it for you.",
        "space.cat.virtual_disk.title": "Virtual disk",
        "space.cat.virtual_disk.what": "A whole virtual drive used by a virtual machine, WSL "
        "or Docker.",
        "space.cat.virtual_disk.how": "Remove what you don't need inside it with its own "
        "program (for Docker: docker system prune), then compact the disk; or delete the "
        "virtual machine in its app.",
        "space.cat.mail_data.title": "Outlook data file",
        "space.cat.mail_data.what": "Your Outlook mail, calendar and contacts (.pst, .ost).",
        "space.cat.mail_data.how": "Manage it in Outlook (archive or remove the account). "
        "Never delete it by hand.",
        "space.cat.credentials.title": "Keys, certificates and passwords",
        "space.cat.credentials.what": "Sign-in keys, certificates or a password vault.",
        "space.cat.credentials.how": "Keep it. Losing it can lock you out of accounts or services.",
        "space.cat.wallet.title": "Wallet or password manager data",
        "space.cat.wallet.what": "Data of a cryptocurrency wallet or password manager.",
        "space.cat.wallet.how": "Keep it. Without it the money or passwords may be gone for good.",
        "space.cat.office_data.title": "Office files in the internet cache",
        "space.cat.office_data.what": "Attachments opened from Outlook and Office recovery "
        "files; sometimes the only copy of an edited file.",
        "space.cat.office_data.how": "Save what you need elsewhere first; Outlook and Office "
        "clean these up themselves.",
        "space.cat.tool.title": "WhereIsMyGB or tool files",
        "space.cat.tool.what": "Files of WhereIsMyGB itself or of a developer tool it runs from.",
        "space.cat.tool.how": "Uninstall the program in Settings > Apps if you no longer need it.",
        "space.cat.system.title": "System area",
        "space.cat.system.what": "A folder Windows or your programs need.",
        "space.cat.system.how": "Use Disk Cleanup or Settings > System > Storage; uninstall "
        "programs you no longer use.",
        "space.cat.protected.title": "Protected item",
        "space.cat.protected.what": "Something WhereIsMyGB protects.",
        "space.cat.protected.how": "Leave it alone, or remove it with the program it belongs to.",
        "space.kind.game": "Game",
        "space.kind.game_cache": "Game and graphics cache",
        "space.kind.browser_cache": "Browser cache",
        "space.kind.app_cache": "App cache",
        "space.kind.dev_build": "Development build output",
        "space.kind.dev_cache": "Development tool cache",
        "space.kind.ml_model": "AI model",
        "space.kind.container": "Containers and virtual disks",
        "space.kind.downloads": "Downloads",
        "space.kind.windows_cache": "Windows temporary files",
        "space.kind.system_file": "System file",
        "space.kind.windows": "Windows",
        "space.kind.program_files": "Installed programs",
        "space.kind.program_data": "Shared program data",
        "space.kind.user_data": "Personal data",
        "space.kind.unknown": "Unknown",
        "space.notice.nested_scan": "Also part of the scan of {outer}; counted there once",
        "space.notice.not_listed": "{n:,} more items not listed",
        "space.folder.description": "Folder no rule explains",
        "space.folder.what": "A folder in {where} that WhereIsMyGB has no rule for.",
        "space.why.folder": "No rule recognises this folder, so WhereIsMyGB cannot tell "
        "what it is. It does not move it.",
        "drives.local_disk": "Local Disk",
        "drives.name": "{label} ({letter}:)",
        "drives.status.ok": "Can be scanned",
        "drives.status.unsupported_fs": "Not scanned: its file system ({fs}) has no reliable "
        "Recycle Bin",
        "drives.status.subst": "Not scanned: it is another name for a folder on a different "
        "drive (SUBST)",
        "drives.status.unavailable": "Not scanned: the drive cannot be read ({detail})",
        "drives.status.timeout": "Not scanned: the drive did not answer in time",
    }
)
MESSAGES["ko"].update(
    {
        "gui.block.drive_root_child": "드라이브 최상위에 바로 있음",
        "space.grade.safe": "안전",
        "space.grade.check": "확인 필요",
        "space.grade.danger": "위험",
        "space.why.safe": "필요할 때 프로그램이 다시 만들거나 다시 받는 데이터라고 규칙이 "
        "확인했어요.",
        "space.why.likely_safe": "다시 설치하거나 다시 받으면 되살릴 수 있다고 규칙이 확인했어요. "
        "되살리는 데 시간이 걸릴 수 있어서 미리 고르지는 않았어요.",
        "space.why.review": "규칙이 알아본 항목이지만 아직 필요한 것이 들어 있을 수 있어요. 먼저 "
        "살펴보세요. 직접 체크해야만 옮겨요.",
        "space.why.unmatched": "이 폴더를 설명하는 규칙이 없어서 무엇인지 알 수 없어요. 먼저 "
        "살펴보세요. 직접 체크해야만 옮겨요.",
        "space.why.file": "이런 파일 하나하나를 설명하는 규칙이 없어서 아직 필요한지 알 수 없어요. "
        "WhereIsMyGB는 옮기지 않아요.",
        "space.why.advisory": "전용 프로그램이 관리하는 항목이에요. WhereIsMyGB는 옮기지 않아요.",
        "space.why.protected": "WhereIsMyGB의 보호 목록에 있어요. 절대 옮기지 않아요.",
        "space.why.protected_area": "보호된 시스템 폴더 안에 있어요. WhereIsMyGB는 그 안의 "
        "어떤 것도 옮기지 않아요.",
        "space.why.structural": "시스템 폴더예요. WhereIsMyGB는 절대 옮기지 않아요.",
        "space.why.sync": "클라우드 동기화 폴더 안에 있어요. 지우면 클라우드와 다른 기기에서도 "
        "지워져요.",
        "space.blocked": "지금은 옮길 수 없어요: {reason}.",
        "space.how.move": "체크하면 휴지통으로 옮겨요. 휴지통에서 되살릴 수 있고, 휴지통을 비우면 "
        "공간이 생겨요.",
        "space.how.yourself": "더 이상 필요 없다면 파일 탐색기에서 직접 지우세요.",
        "space.how.regenerates": "그 뒤: {note}",
        "space.how.unknown_rule": "이 항목의 규칙을 더 이상 불러오지 않아요. 다시 검사해 주세요.",
        "space.group.count": "{title} ({n:,}개)",
        "space.title.in": "{title} · {where}",
        "space.what.cat.system": "Windows의 임시 데이터나 캐시예요.",
        "space.what.cat.browser": "웹 브라우저가 저장해 둔 웹 페이지, 이미지, 스크립트예요.",
        "space.what.cat.app": "데스크톱 앱이 저장해 둔 캐시예요.",
        "space.what.cat.dev": "개발 도구가 만든 파일이에요. 의존성, 빌드 결과물, 캐시 같은 거예요.",
        "space.what.cat.ml": "내려받은 AI 모델이나 데이터셋이에요.",
        "space.what.cat.container": "컨테이너나 가상 머신의 데이터예요.",
        "space.what.cat.downloads": "설치 파일처럼 내려받은 파일이에요.",
        "space.what.cat.korea": "국내 앱의 데이터예요.",
        "space.what.cat.game": "게임, 또는 게임과 그래픽 드라이버가 저장해 둔 데이터예요.",
        "space.unmatched.description": "규칙으로 설명되지 않는 큰 폴더",
        "space.unmatched.what": "WhereIsMyGB에 규칙이 없는 큰 폴더예요.",
        "space.file.what": "{where}에 있는 큰 파일 하나예요.",
        "space.file.kind.video": "동영상 파일",
        "space.file.kind.disk_image": "디스크 이미지",
        "space.file.kind.archive": "압축 파일",
        "space.file.kind.installer": "설치 파일",
        "space.file.kind.backup": "백업 파일",
        "space.file.kind.dump": "메모리 덤프",
        "space.file.kind.other": "큰 파일",
        "space.cat.windows.title": "Windows 시스템 폴더",
        "space.cat.windows.what": "Windows 자체예요. 시스템 파일, 드라이버, 업데이트, 구성 요소 "
        "저장소가 들어 있어요.",
        "space.cat.windows.how": "오래된 업데이트와 임시 시스템 파일은 디스크 정리(시스템 파일 "
        "정리)나 설정 > 시스템 > 저장소 > 임시 파일에서 안전하게 지울 수 있어요.",
        "space.cat.program_files.title": "설치된 프로그램",
        "space.cat.program_files.what": "이 PC에 설치된 프로그램이에요.",
        "space.cat.program_files.how": "쓰지 않는 프로그램은 설정 > 앱 > 설치된 앱에서 제거하세요. "
        "프로그램 폴더를 직접 지우면 프로그램과 제거 프로그램이 고장 나요.",
        "space.cat.program_data.title": "프로그램 공용 데이터(ProgramData)",
        "space.cat.program_data.what": "프로그램이 이 PC의 모든 사용자를 위해 보관하는 설정과 "
        "데이터예요.",
        "space.cat.program_data.how": "쓰지 않는 프로그램을 제거하세요. 안의 큰 폴더는 따로 보여 "
        "드려요.",
        "space.cat.package_cache.title": "설치 프로그램 캐시(Package Cache)",
        "space.cat.package_cache.what": "프로그램이 스스로를 복구하거나 제거할 때 필요한 설치 "
        "파일 사본이에요.",
        "space.cat.package_cache.how": "지우면 그 프로그램을 복구하거나 제거할 수 없게 돼요. "
        "대신 쓰지 않는 프로그램을 제거하세요.",
        "space.cat.paging_file.title": "가상 메모리 파일",
        "space.cat.paging_file.what": "메모리(RAM)가 부족할 때 Windows가 추가 메모리로 쓰는 "
        "파일이에요(pagefile.sys, swapfile.sys).",
        "space.cat.paging_file.how": "Windows에 맡기세요. 크기는 Windows가 스스로 정해요. 줄이는 "
        "것은 고급 설정(시스템 속성 > 고급 > 성능 > 가상 메모리)이고, 메모리가 모자라면 "
        "프로그램이 강제로 꺼질 수 있어요.",
        "space.cat.hibernation_file.title": "최대 절전 모드 파일",
        "space.cat.hibernation_file.what": "PC가 최대 절전 모드일 때 메모리 내용을 담아 둬요. "
        "빠른 시작도 이 파일을 써요(hiberfil.sys).",
        "space.cat.hibernation_file.how": "최대 절전 모드를 쓰지 않는다면 끌 수 있어요. 그러면 이 "
        "파일이 사라지고 빠른 시작도 꺼져요. 관리자 권한 터미널에서 powercfg /h off를 "
        "실행하세요. WhereIsMyGB는 이 명령을 대신 실행하지 않아요.",
        "space.cat.virtual_disk.title": "가상 디스크",
        "space.cat.virtual_disk.what": "가상 머신, WSL, Docker가 쓰는 가상 드라이브 전체예요.",
        "space.cat.virtual_disk.how": "그 프로그램으로 안의 필요 없는 것을 지운 뒤(Docker는 "
        "docker system prune) 디스크를 압축하거나, 앱에서 가상 머신을 삭제하세요.",
        "space.cat.mail_data.title": "Outlook 데이터 파일",
        "space.cat.mail_data.what": "Outlook 메일, 일정, 연락처예요(.pst, .ost).",
        "space.cat.mail_data.how": "Outlook에서 관리하세요(보관 또는 계정 제거). 직접 지우지 "
        "마세요.",
        "space.cat.credentials.title": "키, 인증서, 비밀번호",
        "space.cat.credentials.what": "로그인 키, 인증서, 비밀번호 보관함이에요.",
        "space.cat.credentials.how": "그대로 두세요. 잃어버리면 계정이나 서비스에 들어갈 수 없게 "
        "될 수 있어요.",
        "space.cat.wallet.title": "지갑 또는 비밀번호 관리자 데이터",
        "space.cat.wallet.what": "암호화폐 지갑이나 비밀번호 관리자의 데이터예요.",
        "space.cat.wallet.how": "그대로 두세요. 없으면 자산이나 비밀번호를 영영 잃을 수 있어요.",
        "space.cat.office_data.title": "인터넷 캐시 안의 Office 파일",
        "space.cat.office_data.what": "Outlook에서 연 첨부 파일과 Office 복구 파일이에요. 수정한 "
        "파일의 유일한 사본일 때도 있어요.",
        "space.cat.office_data.how": "필요한 것은 먼저 다른 곳에 저장하세요. Outlook과 Office가 "
        "스스로 정리해요.",
        "space.cat.tool.title": "WhereIsMyGB 또는 도구 파일",
        "space.cat.tool.what": "WhereIsMyGB 자신이나, 그것이 실행되는 개발 도구의 파일이에요.",
        "space.cat.tool.how": "더 이상 필요 없다면 설정 > 앱에서 프로그램을 제거하세요.",
        "space.cat.system.title": "시스템 영역",
        "space.cat.system.what": "Windows나 프로그램에 필요한 폴더예요.",
        "space.cat.system.how": "디스크 정리나 설정 > 시스템 > 저장소를 쓰고, 쓰지 않는 "
        "프로그램은 제거하세요.",
        "space.cat.protected.title": "보호 항목",
        "space.cat.protected.what": "WhereIsMyGB가 보호하는 항목이에요.",
        "space.cat.protected.how": "그대로 두거나, 그 항목을 만든 프로그램으로 정리하세요.",
        "space.kind.game": "게임",
        "space.kind.game_cache": "게임·그래픽 캐시",
        "space.kind.browser_cache": "브라우저 캐시",
        "space.kind.app_cache": "앱 캐시",
        "space.kind.dev_build": "개발 빌드 결과물",
        "space.kind.dev_cache": "개발 도구 캐시",
        "space.kind.ml_model": "AI 모델",
        "space.kind.container": "컨테이너·가상 디스크",
        "space.kind.downloads": "다운로드",
        "space.kind.windows_cache": "Windows 임시 파일",
        "space.kind.system_file": "시스템 파일",
        "space.kind.windows": "Windows",
        "space.kind.program_files": "설치된 프로그램",
        "space.kind.program_data": "프로그램 공용 데이터",
        "space.kind.user_data": "개인 데이터",
        "space.kind.unknown": "알 수 없음",
        "space.notice.nested_scan": "{outer} 검사에도 들어 있어 그쪽에서 한 번만 셌어요",
        "space.notice.not_listed": "목록에 넣지 않은 항목이 {n:,}개 더 있어요",
        "space.folder.description": "규칙으로 설명되지 않는 폴더",
        "space.folder.what": "{where}에 있는, WhereIsMyGB에 규칙이 없는 폴더예요.",
        "space.why.folder": "이 폴더를 설명하는 규칙이 없어서 무엇인지 알 수 없어요. "
        "WhereIsMyGB는 옮기지 않아요.",
        "drives.local_disk": "로컬 디스크",
        "drives.name": "{label} ({letter}:)",
        "drives.status.ok": "검사할 수 있어요",
        "drives.status.unsupported_fs": "검사하지 않아요: 이 파일 시스템({fs})에는 믿을 만한 "
        "휴지통이 없어요",
        "drives.status.subst": "검사하지 않아요: 다른 드라이브의 폴더에 붙인 별칭(SUBST)이에요",
        "drives.status.unavailable": "검사하지 않아요: 드라이브를 읽을 수 없어요({detail})",
        "drives.status.timeout": "검사하지 않아요: 드라이브가 제때 응답하지 않았어요",
    }
)


# --- advisory AI labelling (ADR-0014) ---------------------------------------------------------

MESSAGES["en"].update(
    {
        "ai.badge": "AI guess · {label}",
        "ai.label.regenerable_cache": "Rebuildable cache",
        "ai.label.build_or_dependency_artifact": "Build output or packages",
        "ai.label.installer_or_download_leftover": "Installers or downloads",
        "ai.label.old_backup_or_archive": "Old backup or archive",
        "ai.label.ml_model_or_dataset": "AI model or dataset",
        "ai.label.installed_software_or_sdk": "Installed software",
        "ai.label.media_or_game_library": "Media or game library",
        "ai.label.app_data_keep": "App data (keep)",
        "ai.label.user_content_keep": "Your files (keep)",
        "ai.label.unknown": "Check it yourself",
        "ai.desc.regenerable_cache": "Looks like a cache: the app that made it usually "
        "rebuilds it. Check which app it belongs to before you remove it.",
        "ai.desc.build_or_dependency_artifact": "Looks like build output or downloaded "
        "packages of a project. The project's tools can usually make them again.",
        "ai.desc.installer_or_download_leftover": "Looks like installers or finished "
        "downloads. Keep the ones you still need.",
        "ai.desc.old_backup_or_archive": "Looks like an old backup or archive. Make sure you "
        "have another copy before you remove it.",
        "ai.desc.ml_model_or_dataset": "Looks like AI models or datasets. They can often be "
        "downloaded again, but they are large.",
        "ai.desc.installed_software_or_sdk": "Looks like installed software or a developer "
        "kit. Remove it with its uninstaller or Settings > Apps, not by deleting the folder.",
        "ai.desc.media_or_game_library": "Looks like a media or game library. Keep it, or "
        "manage it in the app that uses it.",
        "ai.desc.app_data_keep": "Looks like data an app needs to keep working. Keep it.",
        "ai.desc.user_content_keep": "Looks like your own files. Keep it.",
        "ai.desc.unknown": "The AI could not tell what this is. Check it yourself.",
        "ai.confidence": "This is an AI guess (confidence: {level}); the grade comes from "
        "WhereIsMyGB's rules.",
        "ai.confidence.low": "low",
        "ai.confidence.med": "medium",
        "ai.confidence.high": "high",
        "ai.reason": "AI note: {reason}",
        "ai.token.folder": "(folder)",
        "ai.token.file": "(file)",
        "ai.status.done": "AI descriptions are ready.",
        "ai.status.cancelled": "AI descriptions were stopped.",
        "ai.status.no_candidates": "Nothing needs an AI description.",
        "ai.status.no_consent": "Allow sending folder information to this AI service first.",
        "ai.status.unknown_price": "The price of this AI model is unknown. Set a spending "
        "limit to use it.",
        "ai.status.cost_cap": "Stopped before going over your AI spending limit.",
        "ai.status.error": "The AI service did not answer: {detail}",
        "ai.status.internal": "Something went wrong while asking the AI.",
        "ai.status.skipped_by_cap": "{n:,} more items were not described (limit per run).",
        "ai.error.auth": "the API key was not accepted",
        "ai.error.forbidden": "this API key may not use the model",
        "ai.error.not_found": "the model or address was not found",
        "ai.error.config": "the AI settings are not right",
        "ai.error.rate_limited": "too many requests, try again later",
        "ai.error.server": "the service is busy or failing, try again later",
        "ai.error.network": "no connection to the service",
        "ai.error.bad_response": "the reply could not be read",
        "ai.error.sdk_missing": "the Claude add-on is not installed",
        "ai.error.no_key": "no API key is saved",
        "ai.error.insecure": "an API key is only sent over a secure (https) connection",
        "ai.error.cancelled": "stopped",
        "ai.engine.missing_engine": "The local AI engine is not installed. Reinstall "
        "WhereIsMyGB, or use Ollama or LM Studio instead.",
        "ai.engine.missing_model": "The local AI model is not downloaded yet.",
        "ai.engine.blocked": "Windows did not allow the local AI engine to run (for example "
        "Smart App Control). You can use Ollama or LM Studio instead.",
        "ai.engine.start_failed": "The local AI engine stopped right after starting. This "
        "PC may not support it; you can use Ollama or LM Studio instead.",
        "ai.engine.health_timeout": "The local AI engine took too long to get ready.",
        "ai.model.no_space": "Not enough free space for the AI model.",
        "ai.model.network": "The AI model could not be downloaded: no connection.",
        "ai.model.http": "The AI model could not be downloaded: the server refused.",
        "ai.model.checksum": "The downloaded AI model was damaged and was deleted.",
        "ai.model.not_gguf": "The downloaded file is not an AI model and was deleted.",
        "ai.model.cancelled": "The download was stopped. It can continue later.",
        "ai.model.unsafe_location": "This folder cannot hold the AI model.",
        "ai.model.io": "The AI model could not be saved.",
    }
)
MESSAGES["ko"].update(
    {
        "ai.badge": "AI 추정 · {label}",
        "ai.label.regenerable_cache": "다시 만들어지는 캐시",
        "ai.label.build_or_dependency_artifact": "빌드 결과물·패키지",
        "ai.label.installer_or_download_leftover": "설치 파일·다운로드",
        "ai.label.old_backup_or_archive": "오래된 백업·압축 파일",
        "ai.label.ml_model_or_dataset": "AI 모델·데이터셋",
        "ai.label.installed_software_or_sdk": "설치된 프로그램",
        "ai.label.media_or_game_library": "미디어·게임 라이브러리",
        "ai.label.app_data_keep": "앱 데이터 (보존 권장)",
        "ai.label.user_content_keep": "내 파일 (보존 권장)",
        "ai.label.unknown": "직접 확인 필요",
        "ai.desc.regenerable_cache": "캐시로 보여요. 만든 앱이 보통 다시 만들어요. 지우기 "
        "전에 어떤 앱의 것인지 확인하세요.",
        "ai.desc.build_or_dependency_artifact": "프로젝트의 빌드 결과물이나 내려받은 "
        "패키지로 보여요. 보통 프로젝트 도구로 다시 만들 수 있어요.",
        "ai.desc.installer_or_download_leftover": "설치 파일이나 다 받은 다운로드로 보여요. "
        "아직 필요한 것은 남겨 두세요.",
        "ai.desc.old_backup_or_archive": "오래된 백업이나 압축 파일로 보여요. 다른 사본이 "
        "있는지 확인한 뒤 정리하세요.",
        "ai.desc.ml_model_or_dataset": "AI 모델이나 데이터셋으로 보여요. 대개 다시 받을 수 "
        "있지만 용량이 커요.",
        "ai.desc.installed_software_or_sdk": "설치된 프로그램이나 개발 도구로 보여요. 폴더를 "
        "지우지 말고 제거 프로그램이나 설정 > 앱에서 제거하세요.",
        "ai.desc.media_or_game_library": "미디어나 게임 라이브러리로 보여요. 그대로 두거나, "
        "사용하는 앱에서 정리하세요.",
        "ai.desc.app_data_keep": "앱이 계속 쓰는 데이터로 보여요. 그대로 두세요.",
        "ai.desc.user_content_keep": "직접 만든 파일로 보여요. 그대로 두세요.",
        "ai.desc.unknown": "AI도 무엇인지 알 수 없었어요. 직접 확인하세요.",
        "ai.confidence": "AI의 추정이에요(확신: {level}). 등급은 WhereIsMyGB 규칙이 정해요.",
        "ai.confidence.low": "낮음",
        "ai.confidence.med": "보통",
        "ai.confidence.high": "높음",
        "ai.reason": "AI 메모: {reason}",
        "ai.token.folder": "(폴더)",
        "ai.token.file": "(파일)",
        "ai.status.done": "AI 설명을 다 붙였어요.",
        "ai.status.cancelled": "AI 설명을 멈췄어요.",
        "ai.status.no_candidates": "AI가 설명할 항목이 없어요.",
        "ai.status.no_consent": "먼저 이 AI 서비스로 폴더 정보를 보내도 된다고 허용해 주세요.",
        "ai.status.unknown_price": "이 AI 모델의 가격을 몰라요. 사용하려면 비용 한도를 "
        "정해 주세요.",
        "ai.status.cost_cap": "AI 비용 한도를 넘기 전에 멈췄어요.",
        "ai.status.error": "AI 서비스가 응답하지 않았어요: {detail}",
        "ai.status.internal": "AI에 묻는 중에 문제가 생겼어요.",
        "ai.status.skipped_by_cap": "한 번에 설명하는 개수를 넘어 {n:,}개는 설명하지 않았어요.",
        "ai.error.auth": "API 키가 맞지 않아요",
        "ai.error.forbidden": "이 API 키로는 이 모델을 쓸 수 없어요",
        "ai.error.not_found": "모델이나 주소를 찾을 수 없어요",
        "ai.error.config": "AI 설정이 올바르지 않아요",
        "ai.error.rate_limited": "요청이 너무 많아요. 나중에 다시 해 보세요",
        "ai.error.server": "서비스가 바쁘거나 문제가 있어요. 나중에 다시 해 보세요",
        "ai.error.network": "서비스에 연결할 수 없어요",
        "ai.error.bad_response": "응답을 읽을 수 없어요",
        "ai.error.sdk_missing": "Claude 추가 기능이 설치되어 있지 않아요",
        "ai.error.no_key": "저장된 API 키가 없어요",
        "ai.error.insecure": "API 키는 보안 연결(https)로만 보내요",
        "ai.error.cancelled": "멈췄어요",
        "ai.engine.missing_engine": "로컬 AI 엔진이 설치되어 있지 않아요. WhereIsMyGB를 "
        "다시 설치하거나 Ollama, LM Studio를 쓸 수 있어요.",
        "ai.engine.missing_model": "로컬 AI 모델을 아직 받지 않았어요.",
        "ai.engine.blocked": "Windows가 로컬 AI 엔진 실행을 막았어요(예: 스마트 앱 컨트롤). "
        "대신 Ollama나 LM Studio를 쓸 수 있어요.",
        "ai.engine.start_failed": "로컬 AI 엔진이 시작하자마자 멈췄어요. 이 PC에서 지원되지 "
        "않을 수 있어요. 대신 Ollama나 LM Studio를 쓸 수 있어요.",
        "ai.engine.health_timeout": "로컬 AI 엔진이 준비되는 데 너무 오래 걸렸어요.",
        "ai.model.no_space": "AI 모델을 받을 여유 공간이 부족해요.",
        "ai.model.network": "AI 모델을 받지 못했어요: 연결할 수 없어요.",
        "ai.model.http": "AI 모델을 받지 못했어요: 서버가 거절했어요.",
        "ai.model.checksum": "받은 AI 모델이 손상되어 지웠어요.",
        "ai.model.not_gguf": "받은 파일이 AI 모델이 아니어서 지웠어요.",
        "ai.model.cancelled": "다운로드를 멈췄어요. 나중에 이어서 받을 수 있어요.",
        "ai.model.unsafe_location": "이 폴더에는 AI 모델을 둘 수 없어요.",
        "ai.model.io": "AI 모델을 저장하지 못했어요.",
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
