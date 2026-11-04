"""The ``clean`` selection grammar (DESIGN §7.3), including property tests: no input string
can ever select a non-bulk or non-selectable finding."""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from storage_advisor.trash.selection import (
    HELP,
    Choice,
    HelpRequested,
    SelectionError,
    apply_selection,
)

# g1: SAFE bulk items 1-3; g2: LIKELY SAFE bulk 4-5; g3: REVIEW (not bulk) 6-7.
POOL = [
    Choice(11, 1, 1, 1, "safe", True),
    Choice(12, 2, 1, 2, "safe", True),
    Choice(13, 3, 1, 3, "safe", True),
    Choice(21, 4, 2, 1, "likely_safe", True),
    Choice(22, 5, 2, 2, "likely_safe", True),
    Choice(31, 6, 3, 1, "review", False),
    Choice(32, 7, 3, 2, "review", False),
]


def sel(text: str, start: set[int] | None = None) -> set[int]:
    return set(apply_selection(start or set(), text, POOL))


def test_numbers_and_ranges() -> None:
    assert sel("1-2,4") == {11, 12, 21}
    assert sel("1-7") == {11, 12, 13, 21, 22}  # ranges skip REVIEW items
    assert sel("5 3") == {22, 13}
    assert sel("  ") == set()


def test_groups_and_items() -> None:
    assert sel("g2") == {21, 22}
    assert sel("g1.3") == {13}
    assert sel("g3") == set()  # a REVIEW group adds nothing


def test_negation() -> None:
    assert sel("g1,-g1.2") == {11, 13}
    assert sel("-1", {11, 12}) == {12}
    assert sel("-g1", {11, 12, 21}) == {21}
    assert sel("-1-2", {11, 12, 21}) == {21}
    assert sel("-6", {31}) == set()  # removing works on any item
    assert sel("-g3.1", {31, 32}) == {32}


def test_safe_and_none() -> None:
    assert sel("safe") == {11, 12, 13}
    assert sel("none", {11, 31}) == set()
    assert sel("SAFE, -2") == {11, 13}


def test_review_items_need_a_handle() -> None:
    with pytest.raises(SelectionError, match="--select"):
        sel("6")
    with pytest.raises(SelectionError, match="--select"):
        sel("g3.2")


@pytest.mark.parametrize("text", ["99", "g9", "g9.1", "g1.9", "5-2", "x", "g", "1-", "-"])
def test_invalid_input(text: str) -> None:
    with pytest.raises(SelectionError):
        sel(text)


def test_all_or_nothing() -> None:
    start = frozenset({11})
    with pytest.raises(SelectionError):
        apply_selection(start, "2, bogus", POOL)


def test_help() -> None:
    with pytest.raises(HelpRequested) as info:
        sel("1, ?")
    assert str(info.value) == HELP


TOKEN = st.one_of(
    st.sampled_from(["safe", "-safe", "none", "SAFE", "g", "-", "--1"]),
    st.from_regex(r"-?(g\d{1,2}(\.\d{1,2})?|\d{1,2}(-\d{1,2})?)", fullmatch=True),
    st.text(alphabet="0123456789g.-safenoxy", max_size=6),
)
GRAMMAR = st.lists(TOKEN, max_size=8).flatmap(
    lambda toks: st.sampled_from([",", " ", ", "]).map(lambda sep: sep.join(toks))
)


@settings(max_examples=400, deadline=None)
@given(texts=st.lists(GRAMMAR, max_size=6))
def test_grammar_never_adds_non_bulk(texts: list[str]) -> None:
    selected: frozenset[int] = frozenset()
    bulk = {c.finding_id for c in POOL if c.bulk_ok}
    for t in texts:
        try:
            selected = apply_selection(selected, t, POOL)
        except SelectionError:
            continue
        assert selected <= bulk


@settings(max_examples=300, deadline=None)
@given(text=st.text(max_size=40))
def test_arbitrary_text_never_adds_non_bulk(text: str) -> None:
    try:
        result = apply_selection(frozenset(), text, POOL)
    except SelectionError:
        return
    assert result <= {c.finding_id for c in POOL if c.bulk_ok}


@settings(max_examples=200, deadline=None)
@given(
    flags=st.lists(st.tuples(st.booleans(), st.sampled_from(["safe", "likely_safe", "review"]))),
    text=GRAMMAR,
)
def test_random_pools(flags: list[tuple[bool, str]], text: str) -> None:
    pool = [Choice(100 + i, i + 1, 1 + i // 3, 1 + i % 3, r, b) for i, (b, r) in enumerate(flags)]
    try:
        result = apply_selection(frozenset(), text, pool)
    except SelectionError:
        return
    assert result <= {c.finding_id for c in pool if c.bulk_ok}
