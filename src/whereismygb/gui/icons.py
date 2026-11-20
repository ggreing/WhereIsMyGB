"""Stroke icons on a 24 x 24 grid, without Qt (docs/UI-DESIGN.md, "Icons").

The icons are simple line drawings (the mockup's shapes, Lucide-like): each is a tuple of
:class:`Shape` s. ``gui.widgets`` strokes them with ``QPainterPath`` at any size and
colour, so the bundle needs no SVG module and no image files (the PyInstaller spec keeps
Qt to Core / Gui / Widgets). The app mark in the nav rail is not one of these line
icons: it is the filled ghost of the app icon (``gui.mark``).

:func:`polylines` turns the SVG path subset the shapes use (``M L H V A Z`` and their
relative forms) into point lists; arcs are flattened into short segments, which is
indistinguishable at icon sizes. A zero-length segment (``h.01``) is a dot: the round pen
cap draws it.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterator
from dataclasses import dataclass

__all__ = [
    "ICONS",
    "SUBCATEGORY_ICONS",
    "Shape",
    "icon_for",
    "polylines",
]

Point = tuple[float, float]


@dataclass(frozen=True, slots=True)
class Shape:
    """``path`` (an SVG ``d`` string), ``rect`` (x, y, w, h, corner radius) or
    ``circle`` (cx, cy, r)."""

    kind: str
    d: str = ""
    box: tuple[float, ...] = ()


def _p(d: str) -> Shape:
    return Shape("path", d)


def _rect(x: float, y: float, w: float, h: float, r: float = 0) -> Shape:
    return Shape("rect", box=(x, y, w, h, r))


def _circle(cx: float, cy: float, r: float) -> Shape:
    return Shape("circle", box=(cx, cy, r))


ICONS: dict[str, tuple[Shape, ...]] = {
    "drive": (_rect(3, 5, 18, 14, 2), _p("M7 15h.01M11 15h6")),
    "list": (_p("M4 6h16M4 12h10M4 18h6"),),
    "history": (_circle(12, 12, 8), _p("M12 8v4l3 2")),
    "about": (_circle(12, 12, 8), _p("M12 11v5M12 8h.01")),
    "info": (_circle(12, 12, 9), _p("M12 11v5M12 8h.01")),
    "tick": (_p("M5 12l5 5 9-10"),),
    "safe": (_circle(12, 12, 9), _p("M8 12l3 3 5-6")),
    "check": (_circle(12, 12, 9), _p("M12 7v6M12 16.5h.01")),
    "danger": (_p("M12 3l9 16H3z"), _p("M12 10v4M12 17h.01")),
    "lock": (_rect(5, 11, 14, 9, 2), _p("M8 11V8a4 4 0 0 1 8 0v3")),
    "folder": (_p("M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"),),
    "file": (_p("M7 3h7l5 5v13H7zM14 3v5h5"),),
    "game": (
        _p(
            "M6 11h4M8 9v4M15 12h.01M18 10h.01M7 6h10a5 5 0 0 1 5 5v1a5 5 0 0 1-9 3h-2"
            "a5 5 0 0 1-9-3v-1a5 5 0 0 1 5-5z"
        ),
    ),
    "system": (_p("M4 5h16v10H4zM9 19h6M12 15v4"),),
    "box": (_p("M12 3l8 4.5v9L12 21l-8-4.5v-9zM12 12l8-4.5M12 12v9M12 12L4 7.5"),),
    "globe": (_circle(12, 12, 9), _p("M3 12h18M12 3a14 14 0 0 1 0 18M12 3a14 14 0 0 0 0 18")),
    "code": (_p("M8 8l-4 4 4 4M16 8l4 4-4 4M14 5l-4 14"),),
    "download": (_p("M12 4v11M7 10l5 5 5-5M5 20h14"),),
    "apps": (
        _rect(4, 4, 7, 7, 1.5),
        _rect(13, 4, 7, 7, 1.5),
        _rect(4, 13, 7, 7, 1.5),
        _rect(13, 13, 7, 7, 1.5),
    ),
    "user": (_circle(12, 8, 4), _p("M4 20a8 8 0 0 1 16 0")),
    "chip": (
        _rect(6, 6, 12, 12, 2),
        _p("M9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4"),
    ),
    "layers": (_p("M12 3l9 5-9 5-9-5zM3 13l9 5 9-5"),),
    "copy": (_rect(9, 9, 11, 11, 2), _p("M5 15V6a2 2 0 0 1 2-2h8")),
    "search": (_circle(11, 11, 6), _p("M20 20l-4.5-4.5")),
    "back": (_p("M15 6l-6 6 6 6"),),
    "chevron": (_p("M9 6l6 6-6 6"),),
    "down": (_p("M6 9l6 6 6-6"),),
    "alert": (_p("M12 3l9 16H3z"), _p("M12 10v4M12 17h.01")),
    "close": (_p("M6 6l12 12M18 6L6 18"),),
    # nav rail: settings (two sliders)
    "settings": (
        _p("M4 7h8M17 7h3M4 17h2M11 17h9"),
        _circle(14.5, 7, 2.5),
        _circle(8.5, 17, 2.5),
    ),
    # an AI guess: a four-point sparkle and a small one (drawn like the grade icons)
    "ai": (
        _p("M10 3.5l1.6 4.4 4.4 1.6-4.4 1.6L10 15.5l-1.6-4.4L4 9.5l4.4-1.6z"),
        _p("M18 14v6M15 17h6"),
    ),
}

#: Row icon of each sub-category (``session.explain.KINDS``).
SUBCATEGORY_ICONS: dict[str, str] = {
    "game": "game",
    "game_cache": "game",
    "browser_cache": "globe",
    "app_cache": "layers",
    "dev_build": "code",
    "dev_cache": "code",
    "ml_model": "chip",
    "container": "box",
    "downloads": "download",
    "windows_cache": "system",
    "windows": "system",
    "program_files": "apps",
    "program_data": "apps",
    "system_file": "file",
    "user_data": "user",
}


def icon_for(subcategory: str, target_kind: str) -> str:
    """The icon of a row: its sub-category's, else a folder or a file."""
    return SUBCATEGORY_ICONS.get(subcategory, "file" if target_kind == "file" else "folder")


_TOKEN = re.compile(r"[MmLlHhVvAaZz]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_ARGS = {"M": 2, "L": 2, "H": 1, "V": 1, "A": 7, "Z": 0}
#: Arc segments per full circle.
_ARC_STEPS = 32


def _tokens(d: str) -> Iterator[str]:
    yield from _TOKEN.findall(d)


def _arc(
    p0: Point, rx: float, ry: float, phi_deg: float, large: bool, sweep: bool, p1: Point
) -> list[Point]:
    """Points of an SVG elliptical arc from ``p0`` to ``p1`` (endpoint parametrisation,
    SVG 1.1 appendix F.6), ``p0`` excluded."""
    (x1, y1), (x2, y2) = p0, p1
    if rx == 0 or ry == 0 or p0 == p1:
        return [p1]
    rx, ry = abs(rx), abs(ry)
    phi = math.radians(phi_deg)
    cos, sin = math.cos(phi), math.sin(phi)
    dx, dy = (x1 - x2) / 2, (y1 - y2) / 2
    xp, yp = cos * dx + sin * dy, -sin * dx + cos * dy
    lam = (xp * xp) / (rx * rx) + (yp * yp) / (ry * ry)
    if lam > 1:
        rx, ry = rx * math.sqrt(lam), ry * math.sqrt(lam)
    num = rx * rx * ry * ry - rx * rx * yp * yp - ry * ry * xp * xp
    den = rx * rx * yp * yp + ry * ry * xp * xp
    factor = math.sqrt(max(0.0, num / den)) if den else 0.0
    if large == sweep:
        factor = -factor
    cxp, cyp = factor * rx * yp / ry, -factor * ry * xp / rx
    cx = cos * cxp - sin * cyp + (x1 + x2) / 2
    cy = sin * cxp + cos * cyp + (y1 + y2) / 2

    def angle(ux: float, uy: float, vx: float, vy: float) -> float:
        a = math.atan2(ux * vy - uy * vx, ux * vx + uy * vy)
        return a

    t1 = angle(1, 0, (xp - cxp) / rx, (yp - cyp) / ry)
    dt = angle((xp - cxp) / rx, (yp - cyp) / ry, (-xp - cxp) / rx, (-yp - cyp) / ry)
    if not sweep and dt > 0:
        dt -= 2 * math.pi
    elif sweep and dt < 0:
        dt += 2 * math.pi
    steps = max(2, math.ceil(abs(dt) / (2 * math.pi) * _ARC_STEPS))
    out: list[Point] = []
    for i in range(1, steps + 1):
        t = t1 + dt * i / steps
        ex, ey = rx * math.cos(t), ry * math.sin(t)
        out.append((cos * ex - sin * ey + cx, sin * ex + cos * ey + cy))
    out[-1] = p1
    return out


def polylines(d: str) -> list[tuple[list[Point], bool]]:
    """The subpaths of the SVG path ``d`` as ``(points, closed)``.

    Raises:
        ValueError: an unsupported command or a malformed number list.
    """
    out: list[tuple[list[Point], bool]] = []
    current: list[Point] = []
    pos: Point = (0.0, 0.0)
    start: Point = (0.0, 0.0)
    tokens = list(_tokens(d))
    i = 0
    cmd = ""

    def flush(closed: bool) -> None:
        nonlocal current
        if current:
            out.append((current, closed))
        current = []

    while i < len(tokens):
        tok = tokens[i]
        if tok.isalpha():
            cmd = tok
            i += 1
            if cmd in "Zz":
                flush(True)
                pos = start
                continue
        elif not cmd or cmd in "Zz":
            raise ValueError(f"number without a command in {d!r}")
        upper = cmd.upper()
        n = _ARGS.get(upper)
        if n is None:  # pragma: no cover - the token pattern only yields known letters
            raise ValueError(f"unsupported path command {cmd!r}")
        args = [float(t) for t in tokens[i : i + n]]
        if len(args) < n or any(t.isalpha() for t in tokens[i : i + n]):
            raise ValueError(f"missing numbers after {cmd!r} in {d!r}")
        i += n
        rel = cmd.islower()
        x, y = pos
        if upper == "M":
            flush(False)
            pos = (x + args[0], y + args[1]) if rel else (args[0], args[1])
            start = pos
            current = [pos]
            cmd = "l" if rel else "L"  # further pairs are line-to
            continue
        if not current:
            current = [pos]
        if upper == "L":
            pos = (x + args[0], y + args[1]) if rel else (args[0], args[1])
            current.append(pos)
        elif upper == "H":
            pos = (x + args[0] if rel else args[0], y)
            current.append(pos)
        elif upper == "V":
            pos = (x, y + args[0] if rel else args[0])
            current.append(pos)
        else:  # "A"
            end = (x + args[5], y + args[6]) if rel else (args[5], args[6])
            current.extend(_arc(pos, args[0], args[1], args[2], bool(args[3]), bool(args[4]), end))
            pos = end
    flush(False)
    return out
