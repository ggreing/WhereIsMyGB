"""The app mark (``gui.mark``, ADR-0012): pixel layouts of the small icon frames, the scaled
drawing, and the nav rail header that paints it. Skipped where PySide6 cannot be imported
(the geometry itself needs no Qt, but every user of it does)."""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

from PySide6.QtCore import QPointF, Qt  # noqa: E402
from PySide6.QtGui import QColor, QImage, QPainter  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from whereismygb.gui import mark  # noqa: E402

ICO_SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    app = QApplication.instance()
    return app if isinstance(app, QApplication) else QApplication([])


def _whole(*values: float) -> bool:
    return all(float(v).is_integer() for v in values)


@pytest.mark.parametrize("size", [16, 20, 24])
def test_small_frames_are_on_the_pixel_grid(size: int) -> None:
    g = mark.geometry(size)
    assert len(g.lines) <= 2  # at most two speed lines below 32 px
    assert not g.round_lines and not g.round_eyes
    assert _whole(*g.tile, *g.ghost, g.tooth)
    for x0, y0, x1, y1 in (*g.lines, *g.eyes):
        assert _whole(x0, y0, x1, y1)
    for x0, y0, x1, y1 in g.lines:
        assert y1 - y0 >= 2 and x1 - x0 >= 3  # thicker than the scaled 0.75-1.1 px
        assert x1 < g.ghost[0]  # left of the ghost, with a gap
    # the hem points sit on whole pixels too
    gx0, _gy0, gx1, _gy1 = g.ghost
    assert _whole((gx1 - gx0) / (2 * g.teeth)) or size == 20


@pytest.mark.parametrize("size", ICO_SIZES)
def test_every_frame_has_two_symmetric_eyes_of_at_least_two_pixels(size: int) -> None:
    g = mark.geometry(size)
    (lx0, ly0, lx1, ly1), (rx0, ry0, rx1, ry1) = g.eyes
    assert lx1 - lx0 >= 2 and ly1 - ly0 >= 2
    assert (lx1 - lx0, ly0, ly1) == pytest.approx((rx1 - rx0, ry0, ry1))
    gx0, gy0, gx1, gy1 = g.ghost
    centre = (gx0 + gx1) / 2
    assert centre - lx1 == pytest.approx(rx0 - centre)  # mirrored about the ghost's middle
    assert gx0 < lx0 < lx1 < rx0 < rx1 < gx1 and gy0 < ly0 < ly1 < gy1
    assert 0 <= g.tile[0] < g.lines[0][0] and g.tile[2] <= size


def test_large_frames_are_the_approved_drawing_scaled() -> None:
    g = mark.geometry(64)
    assert g.tile == (2, 2, 62, 62) and g.tile_radius == 14
    assert g.ghost == (21, 16, 49, 52) and g.teeth == 3 and g.tooth == 4
    expected_lines = ((7.5, 26.5, 17.5, 29.5), (5.5, 34.5, 17.5, 37.5), (8.5, 42.5, 17.5, 45.5))
    for line, expected in zip(g.lines, expected_lines, strict=True):
        assert line == pytest.approx(expected)
    assert g.eyes[0] == pytest.approx((27.2, 27.2, 32.8, 34.8))
    assert g.eyes[1] == pytest.approx((37.2, 27.2, 42.8, 34.8))
    g256 = mark.geometry(256)
    assert g256.ghost == (84, 64, 196, 208) and g256.round_eyes
    with pytest.raises(ValueError, match="16 px"):
        mark.geometry(12)


def test_ghost_path_has_the_wavy_hem(qapp: QApplication) -> None:
    g = mark.geometry(64)
    path = mark.ghost_path(g)
    box = path.boundingRect()
    assert (box.left(), box.top(), box.right(), box.bottom()) == pytest.approx((21, 16, 49, 52))
    # the hem: cut up to y=48 at 44.33, 35 and 25.67, down to y=52 at 39.67 and 30.33
    for x in (44.33, 35.0, 25.67):
        assert not path.contains(QPointF(x, 50.0)), x
    for x in (39.67, 30.33):
        assert path.contains(QPointF(x, 50.0)), x


def _paint(size: int) -> QImage:
    image = QImage(size, size, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    p = QPainter(image)
    mark.paint_mark(p, 0, 0, size)
    p.end()
    return image


@pytest.mark.parametrize("size", [16, 32, 64])
def test_paint_mark_uses_the_brand_colours(qapp: QApplication, size: int) -> None:
    image = _paint(size)
    g = mark.geometry(size)

    def at(x: float, y: float) -> str:
        return QColor(image.pixel(int(x), int(y))).name().upper()

    assert image.pixelColor(0, 0).alpha() < 255  # rounded corner
    assert at(size / 2, g.tile[1] + 1) == mark.TILE
    ex0, ey0, ex1, ey1 = g.eyes[1]
    assert at((ex0 + ex1) / 2, (ey0 + ey1) / 2) == mark.EYES
    lx0, ly0, lx1, ly1 = g.lines[0]
    assert at((lx0 + lx1) / 2, (ly0 + ly1) / 2) == mark.SPEED
    gx0, gy0, gx1, _ = g.ghost
    assert at((gx0 + gx1) / 2, gy0 + 2) == mark.GHOST


@pytest.mark.parametrize("name", ["light", "dark"])
def test_nav_rail_header_shows_the_mark_and_the_name(qapp: QApplication, name: str) -> None:
    from whereismygb.gui import widgets as wd

    wd.apply_theme(qapp, name)
    rail = wd.NavRail([("drives", "drive", "Drives")], "trust")
    try:
        assert rail.brand_label.text() == "WhereIsMyGB"
        size = rail.mark.width()
        assert rail.mark.height() == size == wd._BrandMark.SIZE
        pix = rail.mark.grab().toImage()
        g = mark.geometry(size)
        ex0, ey0, ex1, ey1 = g.eyes[0]
        dpr = pix.devicePixelRatio()
        eye = pix.pixelColor(int((ex0 + ex1) / 2 * dpr), int((ey0 + ey1) / 2 * dpr))
        assert eye.name().upper() == mark.EYES  # the same brand colours in both themes
    finally:
        rail.deleteLater()
        wd.apply_theme(qapp, "light")
