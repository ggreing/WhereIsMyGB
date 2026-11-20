"""Terminal-safe text for untrusted names (moved to :mod:`whereismygb.core.text`).

Kept as an alias so the CLI modules and existing imports keep working; the GUI and the
UI-neutral ``session`` package import :func:`whereismygb.core.text.clean` directly.
"""

from __future__ import annotations

from whereismygb.core.text import clean

__all__ = ["clean"]
