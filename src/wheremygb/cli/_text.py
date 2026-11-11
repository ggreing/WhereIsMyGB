"""Terminal-safe text for untrusted names (moved to :mod:`wheremygb.core.text`).

Kept as an alias so the CLI modules and existing imports keep working; the GUI and the
UI-neutral ``session`` package import :func:`wheremygb.core.text.clean` directly.
"""

from __future__ import annotations

from wheremygb.core.text import clean

__all__ = ["clean"]
