"""The advisory labeller's output contract (DESIGN §8.3)."""

from __future__ import annotations

import json

from hypothesis import given
from hypothesis import strategies as st

from whereismygb.llm import contract
from whereismygb.llm.contract import (
    Classification,
    Confidence,
    Label,
    cap_user_content,
    output_schema,
    parse_batch,
    parse_single,
    sanitize_reason,
)

LABELS = [
    "regenerable_cache",
    "build_or_dependency_artifact",
    "installer_or_download_leftover",
    "old_backup_or_archive",
    "ml_model_or_dataset",
    "installed_software_or_sdk",
    "media_or_game_library",
    "app_data_keep",
    "user_content_keep",
    "unknown",
]


def test_label_and_confidence_enums_match_the_design() -> None:
    assert [lb.value for lb in Label] == LABELS
    assert [c.value for c in Confidence] == ["low", "med", "high"]


def test_single_schema_puts_label_before_reason() -> None:
    s = output_schema(batch=False, strict=False)
    assert list(s["properties"]) == ["label", "confidence", "reason"]
    assert s["required"] == ["label", "confidence", "reason"]
    assert s["additionalProperties"] is False
    assert s["properties"]["label"]["enum"] == LABELS
    assert s["properties"]["reason"]["maxLength"] == contract.REASON_MAX


def test_strict_batch_schema_uses_the_common_subset() -> None:
    s = output_schema(batch=True, strict=True)
    item = s["properties"]["items"]["items"]
    assert list(item["properties"]) == ["id", "label", "confidence", "reason"]
    assert "maxLength" not in json.dumps(s)
    assert item["additionalProperties"] is False


def test_parse_single_valid_and_fenced() -> None:
    text = '{"label": "regenerable_cache", "confidence": "high", "reason": "npm cache"}'
    assert parse_single(text) == Classification(
        Label.REGENERABLE_CACHE, Confidence.HIGH, "npm cache"
    )
    assert parse_single(f"```json\n{text}\n```").label is Label.REGENERABLE_CACHE
    assert parse_single(f"Sure! {text} Hope it helps").label is Label.REGENERABLE_CACHE


def test_parse_single_invalid_becomes_unknown() -> None:
    for text in (
        None,
        "",
        "not json",
        "[1, 2]",
        '{"label": "delete_now", "confidence": "high"}',
        '{"label": 3}',
    ):
        assert parse_single(text) == contract.unknown()
    # A bad confidence alone is lowered; unknown is always low.
    assert parse_single('{"label": "app_data_keep", "confidence": "very"}').confidence is (
        Confidence.LOW
    )
    assert parse_single('{"label": "unknown", "confidence": "high"}').confidence is Confidence.LOW


def test_reason_is_sanitized_and_truncated() -> None:
    raw = "a\x1b[31mred‮\u0000 " + "x" * 200
    out = sanitize_reason(raw)
    assert len(out) <= contract.REASON_MAX
    assert "\x1b" not in out and "‮" not in out and "\x00" not in out
    assert sanitize_reason(42) == ""


def test_parse_batch_matches_ids() -> None:
    text = json.dumps(
        {
            "items": [
                {"id": "f1", "label": "ml_model_or_dataset", "confidence": "med", "reason": ""},
                {"id": "f1", "label": "regenerable_cache", "confidence": "high", "reason": ""},
                {"id": "f9", "label": "regenerable_cache", "confidence": "high", "reason": ""},
                {"id": "f3", "label": "nonsense", "confidence": "high", "reason": ""},
                "junk",
            ]
        }
    )
    out = parse_batch(text, ["f1", "f2", "f3"])
    assert set(out) == {"f1", "f2", "f3"}
    assert out["f1"].label is Label.ML_MODEL_OR_DATASET  # the first entry wins
    assert out["f2"] == contract.unknown()  # missing
    assert out["f3"] == contract.unknown()  # invalid label
    assert parse_batch("garbage", ["f1"]) == {"f1": contract.unknown()}


def test_user_content_cap() -> None:
    c = Classification(Label.REGENERABLE_CACHE, Confidence.HIGH, "r")
    capped = cap_user_content(c, user_content=True)
    assert capped.label is Label.USER_CONTENT_KEEP and capped.confidence is Confidence.LOW
    keep = Classification(Label.UNKNOWN, Confidence.LOW, "")
    assert cap_user_content(keep, user_content=True).label is Label.UNKNOWN
    assert cap_user_content(c, user_content=False) is c


@given(st.text(max_size=400))
def test_parse_never_raises_and_only_returns_enums(text: str) -> None:
    c = parse_single(text)
    assert isinstance(c.label, Label) and isinstance(c.confidence, Confidence)
    assert len(c.reason) <= contract.REASON_MAX
    for r in parse_batch(text, ["f1", "f2"]).values():
        assert isinstance(r.label, Label)


@given(
    st.dictionaries(
        st.sampled_from(["label", "confidence", "reason", "id", "extra"]),
        st.one_of(st.text(max_size=100), st.integers(), st.none(), st.sampled_from(LABELS)),
    )
)
def test_any_object_gives_a_valid_classification(obj: dict[str, object]) -> None:
    c = parse_single(json.dumps(obj))
    assert c.label.value in LABELS
    if c.label is Label.UNKNOWN:
        assert c.confidence is Confidence.LOW
