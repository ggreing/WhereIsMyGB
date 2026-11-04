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
