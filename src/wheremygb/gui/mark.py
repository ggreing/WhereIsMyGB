"""The app mark: a white ghost flying away to the left of a blue tile (ADR-0012).

One drawing for every place the mark appears: the ``.ico`` frames
(``packaging/make_icon.py``), the nav rail header (``widgets._BrandMark``) and the drawn
fallback window icon (``app._drawn_icon``). It is painted with ``QPainterPath``, so the
bundle needs no SVG module and no image files beyond the ``.ico``.

The approved drawing is on a 64 x 64 grid::

    <rect x="2" y="2" width="60" height="60" rx="14" fill="#0B5CD5"/>
    <g stroke="#9CC2FF" stroke-width="3" stroke-linecap="round">
      <path d="M9 28h7"/><path d="M7 36h9"/><path d="M10 44h6"/></g>
    <path d="M21 52V30a14 14 0 0 1 28 0v22l-4.67-4-4.67 4-4.66-4-4.67 4-4.66-4z" fill="#FFF"/>
    <ellipse cx="30" cy="31" rx="2.8" ry="3.8" fill="#0B2E66"/>
    <ellipse cx="40" cy="31" rx="2.8" ry="3.8" fill="#0B2E66"/>

:func:`geometry` gives the shapes in pixels for one size. From 64 px up it is that drawing
scaled. Below 64 px the edges are snapped to whole pixels (speed lines at least 2 px
thick, eyes at least 2 px and rectangular below 48 px, two deeper hem teeth below 40 px).
16, 20 and 24 px have their own pixel layouts: two thicker
speed lines instead of three, square-cornered lines and rectangular eyes, a wider ghost
and a two-tooth hem on whole pixels, so they stay crisp in the taskbar and Explorer.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from PySide6.QtGui import QPainter, QPainterPath

__all__ = [
    "EYES",
    "GHOST",
    "SPEED",
    "TILE",
    "Box",
    "MarkGeometry",
    "geometry",
    "ghost_path",
    "paint_mark",
]

TILE = "#0B5CD5"
SPEED = "#9CC2FF"
GHOST = "#FFFFFF"
EYES = "#0B2E66"

Box = tuple[float, float, float, float]
"""``(x0, y0, x1, y1)`` in pixels."""


@dataclass(frozen=True, slots=True)
class MarkGeometry:
    """The shapes of the mark at one size, in pixels (origin top left)."""

    size: int
    tile: Box
    tile_radius: float
    lines: tuple[Box, ...]
    """Speed lines as boxes; their ends are round when ``round_shapes``."""
    ghost: Box
    """Body: a half-disc dome of radius ``width / 2`` on a rectangle down to ``y1``."""
    teeth: int
    """Hem teeth pointing up between the ``teeth + 1`` points at the bottom."""
    tooth: float
    eyes: tuple[Box, Box]
    round_lines: bool
    """Round line ends (False: square ends, for the smallest sizes)."""
    round_eyes: bool
    """Ellipse eyes (False: rectangles, crisp below 48 px)."""


def _r(v: float) -> float:
    """Round half up (``round`` would round 0.5 to even)."""
    return float(math.floor(v + 0.5))


# Hand-made pixel layouts of the smallest frames (see the module docstring).
_PIXEL_LAYOUTS: dict[int, MarkGeometry] = {
    16: MarkGeometry(
        size=16,
        tile=(0, 0, 16, 16),
        tile_radius=3.5,
        lines=((2, 6, 5, 8), (1, 10, 5, 12)),
        ghost=(6, 3, 14, 14),
        teeth=2,
        tooth=2,
        eyes=((7, 6, 9, 9), (11, 6, 13, 9)),
        round_lines=False,
        round_eyes=False,
    ),
    20: MarkGeometry(
        size=20,
        tile=(1, 1, 19, 19),
        tile_radius=4.5,
        lines=((3, 8, 6, 10), (2, 12, 6, 14)),
        ghost=(8, 4, 17, 17),
        teeth=2,
        tooth=2,
        eyes=((10, 8, 12, 11), (13, 8, 15, 11)),
        round_lines=False,
        round_eyes=False,
    ),
    24: MarkGeometry(
        size=24,
        tile=(1, 1, 23, 23),
        tile_radius=5.5,
        lines=((3, 10, 6, 12), (2, 14, 6, 16)),
        ghost=(8, 5, 20, 20),
        teeth=2,
        tooth=3,
        eyes=((11, 9, 13, 12), (15, 9, 17, 12)),
        round_lines=False,
        round_eyes=False,
    ),
}

# The approved 64-grid drawing.
_TILE = (2.0, 2.0, 62.0, 62.0)
_TILE_RADIUS = 14.0
_LINES = ((9.0, 16.0, 28.0), (7.0, 16.0, 36.0), (10.0, 16.0, 44.0))  # x0, x1, y; round caps
_LINE_WIDTH = 3.0
_GHOST = (21.0, 16.0, 49.0, 52.0)
_TOOTH = 4.0
_EYE_DX, _EYE_CY, _EYE_W, _EYE_H = 5.0, 31.0, 5.6, 7.6


def geometry(size: int) -> MarkGeometry:
    """The mark's shapes at ``size`` x ``size`` pixels (``size`` >= 16)."""
    if size < 16:
        raise ValueError(f"the mark needs at least 16 px, not {size}")
    if size in _PIXEL_LAYOUTS:
        return _PIXEL_LAYOUTS[size]
    k = size / 64
    snap = _r if size < 64 else (lambda v: v)
    margin = snap(_TILE[0] * k)
    tile = (margin, margin, size - margin, size - margin)
    gx0, gy0, gx1, gy1 = (snap(v * k) for v in _GHOST)
    width = max(2.0, _r(_LINE_WIDTH * k)) if size < 64 else _LINE_WIDTH * k
    half = _LINE_WIDTH / 2
    lines = []
    for x0, x1, y in _LINES:
        cy = y * k
        if size < 64:
            # whole-pixel edges: an even width centred on a pixel edge, an odd one on a centre
            cy = _r(cy) if width % 2 == 0 else math.floor(cy) + 0.5
        top = cy - width / 2
        lines.append((snap((x0 - half) * k), top, snap((x1 + half) * k), top + width))
    eye_w = max(2.0, snap(_EYE_W * k))
    eye_h = max(2.0, snap(_EYE_H * k))
    centre = (gx0 + gx1) / 2
    left_x0 = snap(centre - _EYE_DX * k - eye_w / 2)
    right_x0 = 2 * centre - left_x0 - eye_w  # mirrored, so both eyes look the same
    ey0 = snap(_EYE_CY * k - eye_h / 2)
    eyes = (
        (left_x0, ey0, left_x0 + eye_w, ey0 + eye_h),
        (right_x0, ey0, right_x0 + eye_w, ey0 + eye_h),
    )
    # Three hem teeth from 40 px; two deeper ones below, where three would blur together.
    teeth = 3 if size >= 40 else 2
    tooth = _TOOTH * k if size >= 64 else max(2.0, _r(_TOOTH * k)) + (teeth == 2)
    return MarkGeometry(
        size=size,
        tile=tile,
        tile_radius=_TILE_RADIUS * k,
        lines=tuple(lines),
        ghost=(gx0, gy0, gx1, gy1),
        teeth=teeth,
        tooth=tooth,
        eyes=eyes,
        round_lines=True,
        round_eyes=size >= 48,
    )


def ghost_path(g: MarkGeometry) -> QPainterPath:
    """The ghost's outline: dome, straight sides and a zigzag hem."""
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QPainterPath

    x0, y0, x1, y1 = g.ghost
    radius = (x1 - x0) / 2
    path = QPainterPath()
    path.moveTo(x0, y1)
    path.lineTo(x0, y0 + radius)
    path.arcTo(QRectF(x0, y0, 2 * radius, 2 * radius), 180, -180)
    path.lineTo(x1, y1)
    steps = 2 * g.teeth
    for i in range(1, steps + 1):
        x = x1 - (x1 - x0) * i / steps
        path.lineTo(x, y1 - g.tooth if i % 2 else y1)
    path.closeSubpath()
    return path


def paint_mark(p: QPainter, x: float, y: float, size: int) -> None:
    """Paint the mark with its top left corner at ``(x, y)``, ``size`` pixels wide."""
    from PySide6.QtCore import QPointF, QRectF, Qt
    from PySide6.QtGui import QColor, QPainter

    g = geometry(size)
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.translate(QPointF(x, y))
    p.setPen(Qt.PenStyle.NoPen)

    def box(b: Box) -> QRectF:
        return QRectF(b[0], b[1], b[2] - b[0], b[3] - b[1])

    p.setBrush(QColor(TILE))
    p.drawRoundedRect(box(g.tile), g.tile_radius, g.tile_radius)
    p.setBrush(QColor(SPEED))
    for line in g.lines:
        r = (line[3] - line[1]) / 2 if g.round_lines else 0.0
        p.drawRoundedRect(box(line), r, r)
    p.fillPath(ghost_path(g), QColor(GHOST))
    p.setBrush(QColor(EYES))
    for eye in g.eyes:
        if g.round_eyes:
            p.drawEllipse(box(eye))
        else:
            p.drawRect(box(eye))
    p.restore()
