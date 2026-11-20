"""Language selection and messages (DESIGN §9.1)."""

from __future__ import annotations

import pytest

from whereismygb import locales
from whereismygb.locales import MESSAGES, detect_lang, normalize_lang, tr


def test_normalize() -> None:
    assert normalize_lang("ko") == "ko"
    assert normalize_lang("ko-KR") == "ko"
    assert normalize_lang("ko_KR.UTF-8") == "ko"
    assert normalize_lang("EN_us") == "en"
    assert normalize_lang("fr") is None
    assert normalize_lang("") is None


def test_order_override_env_os(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(locales, "ui_language_provider", lambda: 0x412)  # ko-KR
    assert detect_lang(env={}) == "ko"
    assert detect_lang(env={"WHEREISMYGB_LANG": "en"}) == "en"
    assert detect_lang("ko", env={"WHEREISMYGB_LANG": "en"}) == "ko"
    monkeypatch.setattr(locales, "ui_language_provider", lambda: 0x409)  # en-US
    assert detect_lang(env={}) == "en"
    monkeypatch.setattr(locales, "ui_language_provider", lambda: None)
    assert detect_lang(env={"LANG": "ko_KR.UTF-8"}) == "ko"
    assert detect_lang(env={}) == "en"
    with pytest.raises(ValueError, match="unsupported"):
        detect_lang("de")


def test_messages_have_the_same_keys() -> None:
    assert set(MESSAGES["en"]) == set(MESSAGES["ko"])
    assert tr("ko", "items", n=3) == "3개"
    assert tr("xx", "item") == "1 item"
