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

#: ``stadv report --plan`` (DESIGN §10.3).
MESSAGES["en"].update(
    {
        "plan_title": "Execution plan for scan {uid} of {root}, finished {when}",
        "plan_stale": "This scan is {hours} h old; stadv clean refuses scans older than 24 h. "
        "Run 'stadv scan' again before cleaning.",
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
        "plan_next": "Next: 'stadv clean' (preview), then 'stadv clean --select <handles> "
        "--execute' (or g<n> at its prompt).",
        "plan_commands_note": "stadv never runs the commands above (TEXT ONLY); run them yourself.",
        "plan_reason.requires_admin": "administrator required",
    }
)
MESSAGES["ko"].update(
    {
        "plan_title": "{root} 스캔 {uid}의 실행 계획 (완료 {when})",
        "plan_stale": "이 스캔은 {hours}시간 전 것입니다. stadv clean은 24시간이 지난 스캔을 "
        "거부합니다. 정리 전에 'stadv scan'을 다시 실행하세요.",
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
        "plan_next": "다음: 'stadv clean'(미리보기) 후 'stadv clean --select <핸들> --execute' "
        "(프롬프트에서는 g<번호>).",
        "plan_commands_note": "위 명령(TEXT ONLY)은 stadv가 실행하지 않습니다. 직접 실행하세요.",
        "plan_reason.requires_admin": "관리자 권한 필요",
    }
)

#: ``stadv doctor`` (DESIGN §10.1).
MESSAGES["en"].update(
    {
        "doctor_section.system": "System",
        "doctor_section.recycle": "Recycle Bin",
        "doctor_section.rules": "Rules and sync folders",
        "doctor_section.data": "stadv data",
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
        "doctor_lock_busy": "held by another stadv process",
        "doctor_scan_db_value": "schema v{version}, {size}, {n} completed scan(s)",
        "doctor_scan_db_bad": "{size}, cannot be used ({code})",
        "doctor_engine_value": "not available in v0.1",
        "doctor_check_failed": "check failed: {error}",
        "doctor_summary": "{ok} OK, {warn} WARN, {fail} FAIL, {info} INFO",
        "doctor_exported": "Diagnostics written to {path} (user name, profile path, SIDs and "
        "computer name masked).",
        "doctor_hint_tier2": "stadv clean is disabled on this platform (Windows only); scan and "
        "report work.",
        "doctor_hint_old_windows": "stadv supports Windows 10 22H2 (build 19045) and later.",
        "doctor_hint_elevated": "stadv clean refuses to run elevated. Use a normal terminal, or: "
        'runas /trustlevel:0x20000 "stadv clean ..."',
        "doctor_hint_elevation_unknown": "The token could not be queried; stadv clean treats "
        "this as elevated and refuses.",
        "doctor_hint_long_paths": "Paths of 260+ characters are never recycled by stadv anyway; "
        "turning this on only helps other tools.",
        "doctor_hint_vc_runtime": "Not needed in v0.1; the local AI engine (v0.2) will need the "
        "Visual C++ 2015-2022 runtime.",
        "doctor_hint_cpu": "Informational: the local AI engine (v0.2) picks its build from these.",
        "doctor_hint_policy_unknown": "A Recycle Bin policy has an unexpected registry type; "
        "stadv clean refuses every volume until it is fixed.",
        "doctor_hint_no_recycle": "Windows deletes instead of recycling; stadv clean refuses "
        "everything while this policy is set.",
        "doctor_hint_not_fixed": "stadv never recycles on this drive.",
        "doctor_hint_bin_full": "The Recycle Bin is nearly full: empty it in Explorer so stadv "
        "clean can move more without pushing older items out.",
        "doctor_hint_bin_refused": "stadv clean refuses items on this volume.",
        "doctor_hint_bin.nuke_on_delete": "Recycle Bin properties: choose 'Custom size' instead "
        "of 'Don't move files to the Recycle Bin'.",
        "doctor_hint_bin.capacity_unknown": "Open the Recycle Bin properties in Explorer and "
        "press OK once so Windows records the size; until then stadv clean refuses this volume.",
        "doctor_hint_bin.no_recycle_policy": "Windows deletes instead of recycling; stadv clean "
        "refuses everything while this policy is set.",
        "doctor_hint_bin.unsupported_fs": "Only NTFS and ReFS volumes are used by stadv clean.",
        "doctor_hint_storage_sense": "Recycled items stay recoverable for about {days} day(s); "
        "'stadv history' shows where they went.",
        "doctor_hint_sync": "Not scanned by default; deletions there sync to every device "
        "(--include-sync-roots, --allow-sync-root).",
        "doctor_hint_temp_unset": "HKCU\\Environment has no TEMP/TMP; the TEMP rules are disabled.",
        "doctor_hint_temp_differs": "stadv's TEMP rules use your user environment "
        "(HKCU\\Environment), not this process.",
        "doctor_hint_not_reconciled": "Your profile could not be matched with scanned paths; "
        "only protected items are shown (fail closed).",
        "doctor_hint_templates": "Disabled for this run: {ids} (see the notices of 'stadv "
        "report').",
        "doctor_hint_user_rules_none": "Put your own YAML rules in {folder}.",
        "doctor_hint_user_rules_errors": "{n} problem(s); see the doctor --json output or the "
        "notices of 'stadv report'.",
        "doctor_hint_home_refused": "Fix or unset STADV_HOME.",
        "doctor_hint_foreign": "A folder exists without the {marker} marker; stadv will not use "
        "it. Move it away or choose another STADV_HOME.",
        "doctor_hint_not_created": "Created by the first 'stadv scan'.",
        "doctor_hint_lock_busy": "Another stadv command is running; wait for it to finish.",
        "doctor_hint_no_scan": "Run 'stadv scan' first.",
        "doctor_hint_scan_db": "The next 'stadv scan' rebuilds it.",
        "doctor_hint_scan_old": "stadv clean needs a scan from the last 24 hours.",
        "doctor_hint_engine": "Local AI analysis arrives in v0.2; v0.1 decides by rules only.",
    }
)
MESSAGES["ko"].update(
    {
        "doctor_section.system": "시스템",
        "doctor_section.recycle": "휴지통",
        "doctor_section.rules": "규칙과 동기화 폴더",
        "doctor_section.data": "stadv 데이터",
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
        "doctor_lock_busy": "다른 stadv 프로세스가 사용 중",
        "doctor_scan_db_value": "스키마 v{version}, {size}, 완료된 스캔 {n}개",
        "doctor_scan_db_bad": "{size}, 사용할 수 없음 ({code})",
        "doctor_engine_value": "v0.1에서는 제공하지 않음",
        "doctor_check_failed": "검사 실패: {error}",
        "doctor_summary": "OK {ok}, WARN {warn}, FAIL {fail}, INFO {info}",
        "doctor_exported": "진단 정보를 {path}에 저장했습니다 (사용자 이름, 프로필 경로, SID, "
        "컴퓨터 이름은 가림).",
        "doctor_hint_tier2": "이 플랫폼에서는 stadv clean을 쓸 수 없습니다(Windows 전용). "
        "scan과 report는 동작합니다.",
        "doctor_hint_old_windows": "stadv는 Windows 10 22H2(빌드 19045) 이상을 지원합니다.",
        "doctor_hint_elevated": "stadv clean은 관리자 권한에서 실행을 거부합니다. 일반 터미널을 "
        ' 쓰거나 runas /trustlevel:0x20000 "stadv clean ..."을 사용하세요.',
        "doctor_hint_elevation_unknown": "토큰을 조회하지 못했습니다. stadv clean은 이를 관리자 "
        "권한으로 보고 거부합니다.",
        "doctor_hint_long_paths": "260자 이상 경로는 어차피 stadv가 휴지통으로 옮기지 않습니다. "
        "켜면 다른 도구에만 도움이 됩니다.",
        "doctor_hint_vc_runtime": "v0.1에는 필요 없습니다. 로컬 AI 엔진(v0.2)에는 Visual C++ "
        "2015-2022 런타임이 필요합니다.",
        "doctor_hint_cpu": "참고용: 로컬 AI 엔진(v0.2)이 이 정보로 빌드를 고릅니다.",
        "doctor_hint_policy_unknown": "휴지통 정책의 레지스트리 형식이 예상과 다릅니다. 고칠 "
        "때까지 stadv clean은 모든 볼륨을 거부합니다.",
        "doctor_hint_no_recycle": "Windows가 휴지통 대신 바로 삭제합니다. 이 정책이 켜져 있는 "
        "동안 stadv clean은 모두 거부합니다.",
        "doctor_hint_not_fixed": "stadv는 이 드라이브에서 휴지통 이동을 하지 않습니다.",
        "doctor_hint_bin_full": "휴지통이 거의 찼습니다. 탐색기에서 비워야 오래된 항목을 밀어내지 "
        "않고 더 옮길 수 있습니다.",
        "doctor_hint_bin_refused": "stadv clean은 이 볼륨의 항목을 거부합니다.",
        "doctor_hint_bin.nuke_on_delete": "휴지통 속성에서 '파일을 휴지통에 버리지 않고 바로 "
        "제거' 대신 '사용자 지정 크기'를 선택하세요.",
        "doctor_hint_bin.capacity_unknown": "탐색기에서 휴지통 속성을 열고 확인을 한 번 누르면 "
        "Windows가 크기를 기록합니다. 그 전까지 stadv clean은 이 볼륨을 거부합니다.",
        "doctor_hint_bin.no_recycle_policy": "Windows가 휴지통 대신 바로 삭제합니다. 이 정책이 "
        "켜져 있는 동안 stadv clean은 모두 거부합니다.",
        "doctor_hint_bin.unsupported_fs": "stadv clean은 NTFS와 ReFS 볼륨만 사용합니다.",
        "doctor_hint_storage_sense": "휴지통으로 옮긴 항목은 약 {days}일 동안만 복원할 수 "
        "있습니다. 위치는 'stadv history'에서 볼 수 있습니다.",
        "doctor_hint_sync": "기본적으로 스캔하지 않습니다. 이곳의 삭제는 모든 기기에 동기화됩니다 "
        "(--include-sync-roots, --allow-sync-root).",
        "doctor_hint_temp_unset": "HKCU\\Environment에 TEMP/TMP가 없어 TEMP 규칙이 꺼집니다.",
        "doctor_hint_temp_differs": "stadv의 TEMP 규칙은 이 프로세스가 아니라 사용자 환경 "
        "(HKCU\\Environment) 값을 씁니다.",
        "doctor_hint_not_reconciled": "프로필을 스캔 경로와 맞추지 못해 보호 항목만 "
        "표시합니다(fail closed).",
        "doctor_hint_templates": "이번 실행에서 비활성: {ids} ('stadv report'의 규칙 알림 참고).",
        "doctor_hint_user_rules_none": "직접 만든 YAML 규칙은 {folder}에 두세요.",
        "doctor_hint_user_rules_errors": "문제 {n}건. doctor --json 출력이나 'stadv report'의 "
        "규칙 알림을 확인하세요.",
        "doctor_hint_home_refused": "STADV_HOME을 고치거나 해제하세요.",
        "doctor_hint_foreign": "{marker} 마커 없는 폴더가 있어 stadv가 쓰지 않습니다. 옮기거나 "
        "다른 STADV_HOME을 고르세요.",
        "doctor_hint_not_created": "첫 'stadv scan' 때 만들어집니다.",
        "doctor_hint_lock_busy": "다른 stadv 명령이 실행 중입니다. 끝날 때까지 기다리세요.",
        "doctor_hint_no_scan": "먼저 'stadv scan'을 실행하세요.",
        "doctor_hint_scan_db": "다음 'stadv scan'이 다시 만듭니다.",
        "doctor_hint_scan_old": "stadv clean에는 24시간 이내의 스캔이 필요합니다.",
        "doctor_hint_engine": "로컬 AI 분석은 v0.2에서 제공합니다. v0.1은 규칙으로만 판정합니다.",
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
