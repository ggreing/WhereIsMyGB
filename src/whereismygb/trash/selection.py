r"""Selection grammar of ``whereismygb clean`` (DESIGN §7.3). Pure: no I/O.

The pool is the numbered list of selectable ``trash`` findings shown by the preview,
grouped as ``g1``, ``g2``, ... Tokens are separated by commas or blanks:

=============  ===========================================================
``1-5,8``      items by number (ranges inclusive)
``g2``         every item of group 2
``g2.3``       item 3 of group 2
``-g2.3``      a leading ``-`` removes instead of adding (any word)
``safe``       every SAFE item
``none``       clear the selection
``?``          help (:class:`HelpRequested`)
=============  ===========================================================

Safety rule: the grammar only ever adds items with ``bulk_ok`` (rule findings, SAFE or
LIKELY SAFE, outside sync roots). REVIEW and other non-bulk items can only be chosen one by
one with ``--select <handle>``; naming such an item by number is an error, and ranges,
groups and ``safe`` skip them when adding. Removing (``-...``: numbers, ranges, groups,
``-safe``) works on every item, REVIEW ones included.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

__all__ = ["HELP", "Choice", "HelpRequested", "SelectionError", "apply_selection"]

HELP = (
    "1-5,8: items by number   g2: group 2   g2.3: item 3 of group 2   "
    "-<word>: remove   safe: all SAFE items   none: clear   ?: help   "
    "(REVIEW items: --select <handle>)"
)

_NUMBER = re.compile(r"(\d{1,9})")
_RANGE = re.compile(r"(\d{1,9})-(\d{1,9})")
_GROUP = re.compile(r"g(\d{1,9})")
_GROUP_ITEM = re.compile(r"g(\d{1,9})\.(\d{1,9})")
_SPLIT = re.compile(r"[,\s]+")


class SelectionError(ValueError):
    """The input is not valid for this pool (message is user-facing)."""


class HelpRequested(SelectionError):
    """``?`` was entered."""

    def __init__(self) -> None:
        super().__init__(HELP)


@dataclass(frozen=True, slots=True)
class Choice:
    """One numbered item of the pool."""

    finding_id: int
    number: int
    """Global 1-based number."""
    group: int
    """1-based group number."""
    index: int
    """1-based position inside the group."""
    risk: str
    bulk_ok: bool


def _ids(choices: Iterable[Choice], negate: bool) -> set[int]:
    """Adding takes ``bulk_ok`` items only; removing takes every item."""
    return {c.finding_id for c in choices if negate or c.bulk_ok}


def _single(c: Choice | None, word: str, negate: bool) -> set[int]:
    if c is None:
        raise SelectionError(f"no item {word}")
    if not negate and not c.bulk_ok:
        raise SelectionError(f"item {word} needs review: choose it with --select <handle>")
    return {c.finding_id}


def _resolve(body: str, negate: bool, pool: Sequence[Choice]) -> set[int]:
    if body == "safe":
        return _ids((c for c in pool if c.risk == "safe"), negate)
    if m := _RANGE.fullmatch(body):
        lo, hi = int(m[1]), int(m[2])
        if lo > hi:
            raise SelectionError(f"empty range {body}")
        return _ids((c for c in pool if lo <= c.number <= hi), negate)
    if m := _NUMBER.fullmatch(body):
        n = int(m[1])
        return _single(next((c for c in pool if c.number == n), None), body, negate)
    if m := _GROUP_ITEM.fullmatch(body):
        g, i = int(m[1]), int(m[2])
        found = next((c for c in pool if c.group == g and c.index == i), None)
        return _single(found, body, negate)
    if m := _GROUP.fullmatch(body):
        g = int(m[1])
        members = [c for c in pool if c.group == g]
        if not members:
            raise SelectionError(f"no group {body}")
        return _ids(members, negate)
    raise SelectionError(f"cannot read {body!r} (? for help)")


def apply_selection(selected: Iterable[int], text: str, pool: Sequence[Choice]) -> frozenset[int]:
    """Apply ``text`` to the finding ids ``selected`` and return the new selection.

    The result never gains an item that is not ``bulk_ok`` (see module docstring).

    Raises:
        HelpRequested: ``?`` was entered.
        SelectionError: a word is invalid; the selection is unchanged (all or nothing).
    """
    result = set(selected)
    for word in _SPLIT.split(text.strip().casefold()):
        if not word:
            continue
        if word == "?":
            raise HelpRequested
        if word == "none":
            result.clear()
            continue
        negate = word.startswith("-") and len(word) > 1
        body = word[1:] if negate else word
        ids = _resolve(body, negate, pool)
        if negate:
            result -= ids
        else:
            result |= ids
    return frozenset(result)
