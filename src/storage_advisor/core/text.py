"""Display-safe text for names that come from the file system (DESIGN §10.2).

File and folder names, volume labels and file system names are not trusted: they may hold
control characters that drive a terminal (C0, DEL, C1 including the single-character CSI
U+009B), bidirectional overrides that make ``invoice<RLO>fdp.exe`` read as ``...exe.pdf``,
or text that Rich would parse as markup. :func:`clean` replaces every such character with
``?``; the CLI renders the result with ``rich.text.Text`` (never as a markup string) and
the GUI as Qt plain text (never rich text).
"""

from __future__ import annotations

__all__ = ["clean"]

_BIDI_AND_INVISIBLE = (
    0x061C,  # ARABIC LETTER MARK
    0x200E,  # LEFT-TO-RIGHT MARK
    0x200F,  # RIGHT-TO-LEFT MARK
    *range(0x202A, 0x202F),  # LRE, RLE, PDF, LRO, RLO
    *range(0x2066, 0x206A),  # LRI, RLI, FSI, PDI
)

_UNSAFE: dict[int, str] = dict.fromkeys(
    [*range(0x00, 0x20), 0x7F, *range(0x80, 0xA0), *_BIDI_AND_INVISIBLE], "?"
)


def clean(s: str) -> str:
    """Return ``s`` with control, C1 and bidi-override characters replaced by ``?``."""
    return s.translate(_UNSAFE)
