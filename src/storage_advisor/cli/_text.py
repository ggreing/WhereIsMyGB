"""Terminal-safe text for untrusted names (moved to :mod:`storage_advisor.core.text`).

Kept as an alias so the CLI modules and existing imports keep working; the GUI and the
UI-neutral ``session`` package import :func:`storage_advisor.core.text.clean` directly.
"""

from __future__ import annotations

from storage_advisor.core.text import clean

__all__ = ["clean"]
