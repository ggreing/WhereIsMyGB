"""Painted Qt components of the GUI (DESIGN.md, docs/UI-DESIGN.md): thin, no decisions.

Everything here draws what :mod:`.presenter` computed, in the colours of the current
:class:`~.theme.Theme` (read at paint time, so a light/dark switch only needs a repaint).
The look is a motherboard's silkscreen (ADR-0015): hairline footprints with a pin-1 mark,
square LEDs that always sit next to their word, DIN lettering for labels and figures, gold
only on pressable things. Nothing is rounded beyond a 2-px pad, nothing casts a shadow.

Icons are the stroke shapes of :mod:`.icons`, drawn with ``QPainterPath`` (no SVG module,
no image files) once per name, size, colour, stroke and device pixel ratio into a cached
pixmap that later paints only blit. Text from the file system is drawn with ``drawText``
or shown in ``PlainText`` labels: never as rich text.

Paint code runs for every visible row on every repaint, so nothing in it may grow with the
number of items: fonts and font metrics are cached, and long lists (the results, a grouped
row's members, the confirmation) are item views over models, never one widget per item.
"""

from __future__ import annotations

import contextlib
import html
import math
import re
from collections import OrderedDict
from collections.abc import Callable, Iterable, Sequence
from functools import cache, lru_cache
from typing import Any

from PySide6.QtCore import (
    QAbstractListModel,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QBrush,
    QColor,
    QEnterEvent,
    QFocusEvent,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QIcon,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPalette,
    QPen,
    QPixmap,
    QPolygonF,
    QTransform,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListView,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from whereismygb.locales import tr

from . import theme as th
from .icons import ICONS, polylines
from .mark import paint_mark
from .presenter import (
    Banner,
    BinView,
    ConfirmRow,
    DriveCard,
    MemberView,
    OutcomeRow,
    RowView,
    state_text,
)

__all__ = [
    "BannerFrame",
    "CheckBox",
    "ConfirmRowDelegate",
    "ConfirmRowModel",
    "DriveCardWidget",
    "Footprint",
    "GradeBin",
    "GradeChip",
    "IconLabel",
    "Led",
    "MemberList",
    "MemberListModel",
    "MemoryMap",
    "NavButton",
    "NavRail",
    "OutcomeDelegate",
    "RowDelegate",
    "RowList",
    "RowListModel",
    "RuledTag",
    "RunBar",
    "SkeletonCard",
    "Steps",
    "StripStack",
    "TableHeader",
    "UsageBar",
    "amp",
    "apply_theme",
    "current",
    "draw_icon",
    "font",
    "icon_pixmap",
    "plain",
    "qcolor",
    "section",
    "tip",
]

_THEME: list[th.Theme] = [th.LIGHT]
#: Corner radius of bars, segments and step markers: square (never a capsule or a circle).
BAR_RADIUS = 0.0
#: Corner radius of solder pads (buttons, check boxes).
PAD_RADIUS = 2.0
#: Side of a grade / status LED.
LED = 8.0
#: Focus reasons that show a focus ring (keyboard navigation, not mouse clicks).
KEYBOARD_REASONS = (
    Qt.FocusReason.TabFocusReason,
    Qt.FocusReason.BacktabFocusReason,
    Qt.FocusReason.ShortcutFocusReason,
)
_HANGUL = re.compile("[ᄀ-ᇿ㄰-㆏가-힯]")


def current() -> th.Theme:
    """The theme widgets paint with."""
    return _THEME[0]


def qcolor(value: str) -> QColor:
    """``#RRGGBB`` or ``rgba(r, g, b, a)`` (a in 0..1)."""
    if value.startswith("rgba("):
        r, g, b, a = (p.strip() for p in value[5:-1].split(","))
        c = QColor(int(r), int(g), int(b))
        c.setAlphaF(float(a))
        return c
    return QColor(value)


def palette_for(t: th.Theme) -> QPalette:
    p = QPalette()
    roles = QPalette.ColorRole
    for role, value in (
        (roles.Window, t.bg),
        (roles.WindowText, t.ink),
        (roles.Base, t.panel),
        (roles.AlternateBase, t.panel2),
        (roles.Text, t.ink),
        (roles.Button, t.panel),
        (roles.ButtonText, t.ink),
        (roles.Highlight, t.accent_soft),
        (roles.HighlightedText, t.ink),
        (roles.ToolTipBase, t.panel),
        (roles.ToolTipText, t.ink),
        (roles.PlaceholderText, t.ink3),
        (roles.Link, t.link),
        (roles.Mid, t.line),
        (roles.Midlight, t.panel2),
        (roles.Dark, t.box),
        (roles.BrightText, t.risk),
    ):
        p.setColor(role, qcolor(value))
    disabled = QPalette.ColorGroup.Disabled
    for role in (roles.WindowText, roles.Text, roles.ButtonText):
        p.setColor(disabled, role, qcolor(t.ink3))
    return p


def apply_theme(app: QApplication, name: str) -> th.Theme:
    """Make ``name`` (``light`` / ``dark``) the current theme of ``app``: style sheet,
    palette, and a repaint of every widget."""
    t = th.THEMES.get(name, th.LIGHT)
    _THEME[0] = t
    css = th.stylesheet(t)
    if app.styleSheet() != css:  # re-polishing every widget is costly: only on a change
        app.setPalette(palette_for(t))
        app.setStyleSheet(css)
    for w in app.allWidgets():
        w.update()
    return t


_FACES = {
    "body": th.FONT_FAMILIES,
    "label": th.LABEL_FAMILIES,
    "figure": th.FIGURE_FAMILIES,
    "mono": th.MONO_FAMILIES,
}


def latin(text: str) -> bool:
    """True when ``text`` has no Hangul (silkscreen labels are upper-cased and spaced
    only then; Korean is set at the same size without spacing)."""
    return _HANGUL.search(text) is None


def font(
    px: float = 14,
    weight: int = 400,
    *,
    mono: bool = False,
    tabular: bool = False,
    face: str = "body",
    caps: bool = False,
) -> QFont:
    """A font at ``px`` device-independent pixels (a copy of a cached font: building one
    per paint call showed up in every row's paint). ``face``: ``body`` (Segoe UI),
    ``label`` (Bahnschrift semi-condensed), ``figure`` (Bahnschrift, tabular) or ``mono``;
    ``caps``: upper case with silkscreen letter spacing."""
    return QFont(_font(px, weight, "mono" if mono else face, tabular, caps))


@lru_cache(maxsize=256)
def _font(px: float, weight: int, face: str, tabular: bool, caps: bool) -> QFont:
    f = QFont()
    f.setFamilies(list(_FACES.get(face, th.FONT_FAMILIES)))
    f.setPointSizeF(th.points(px))
    f.setWeight(QFont.Weight(weight))
    if face == "label":
        f.setStretch(QFont.Stretch.SemiCondensed)
    if caps:
        f.setCapitalization(QFont.Capitalization.AllUppercase)
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, round(px * 0.06, 2))
    if tabular or face == "figure":
        with contextlib.suppress(AttributeError, TypeError):  # Qt < 6.7: no features
            f.setFeature(QFont.Tag("tnum"), 1)
    return f


@lru_cache(maxsize=256)
def metrics(
    px: float = 14,
    weight: int = 400,
    *,
    tabular: bool = False,
    face: str = "body",
    caps: bool = False,
) -> QFontMetrics:
    """Cached ``QFontMetrics`` of :func:`font` (elision and widths in paint code)."""
    return QFontMetrics(_font(px, weight, face, tabular, caps))


def label_font(px: float, text: str, weight: int = 600) -> QFont:
    """A silkscreen label font for ``text`` (caps and spacing only for Latin text)."""
    return font(px, weight, face="label", caps=latin(text))


def label_metrics(px: float, text: str, weight: int = 600) -> QFontMetrics:
    return metrics(px, weight, face="label", caps=latin(text))


def tip(text: str) -> str:
    """A tooltip that shows ``text`` literally (Qt would render ``<b>`` in a file name as
    rich text otherwise): escaped and wrapped in ``<qt>`` so the escapes are decoded."""
    if not text:
        return ""
    return "<qt>" + html.escape(text).replace("\n", "<br>") + "</qt>"


def amp(text: str) -> str:
    """``text`` for a button, check box or menu label: ``&`` would otherwise make the next
    letter a keyboard shortcut and disappear ("R&D" -> "RD")."""
    return text.replace("&", "&&")


def plain(text: str = "", role: str = "", *, wrap: bool = True) -> QLabel:
    """A plain-text label (never rich text) with a style ``role``."""
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(wrap)
    if role:
        label.setProperty("role", role)
    return label


def section(text: str) -> QLabel:
    """A silkscreen section label (``role="section"``): upper case and letter-spaced for
    Latin text. The style sheet sets family, size and colour; the label's own font adds
    capitals and spacing (the style sheet cannot)."""
    label = plain(text, "section", wrap=False)
    if latin(text):
        f = QFont(label.font())
        f.setCapitalization(QFont.Capitalization.AllUppercase)
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.7)
        label.setFont(f)
    return label


# --- icons -------------------------------------------------------------------------------------


@cache
def _icon_path(name: str) -> QPainterPath:
    path = QPainterPath()
    for shape in ICONS.get(name, ICONS["file"]):
        if shape.kind == "rect":
            x, y, w, h, r = shape.box
            path.addRoundedRect(QRectF(x, y, w, h), r, r)
        elif shape.kind == "circle":
            cx, cy, r = shape.box
            path.addEllipse(QPointF(cx, cy), r, r)
        else:
            for points, closed in polylines(shape.d):
                path.moveTo(*points[0])
                for p in points[1:]:
                    path.lineTo(*p)
                if closed:
                    path.closeSubpath()
    return path


def _stroke_icon(p: QPainter, name: str, rect: QRectF, color: QColor, stroke: float) -> None:
    """Stroke the 24-grid icon ``name`` into ``rect`` (no cache). Square caps and mitred
    joins: drawn like a silkscreen, not a rounded UI kit."""
    scale = min(rect.width(), rect.height()) / 24
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.translate(rect.center().x() - 12 * scale, rect.center().y() - 12 * scale)
    p.scale(scale, scale)
    pen = QPen(color, stroke)
    pen.setCapStyle(Qt.PenCapStyle.SquareCap)
    pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(_icon_path(name))
    p.restore()


_IconKey = tuple[str, int, int, float, float, float, float]
#: Rendered icons: ``(name, size, colour, stroke, dpr, sub-pixel x, y) -> pixmap``.
_ICON_CACHE: OrderedDict[_IconKey, QPixmap] = OrderedDict()
_ICON_CACHE_MAX = 512
#: Device pixels of transparent margin around a cached icon (square caps may overhang).
_ICON_PAD = 2
#: Sub-pixel positions are kept to a quarter pixel (the same look as stroking in place).
_SUBPIXEL = 4
_PLAIN = (QTransform.TransformationType.TxNone, QTransform.TransformationType.TxTranslate)


def draw_icon(
    p: QPainter, name: str, rect: QRectF, color: QColor | str, stroke: float = 1.8
) -> None:
    """Draw the 24-grid icon ``name`` into ``rect``: a pixmap per name, size, colour,
    stroke, device pixel ratio and quarter-pixel offset, stroked once and then only
    blitted. A scaled or rotated painter strokes the path directly."""
    c = qcolor(color) if isinstance(color, str) else color
    world = p.worldTransform()
    device = p.device()
    if world.type() not in _PLAIN or device is None:
        _stroke_icon(p, name, rect, c, stroke)
        return
    dpr = device.devicePixelRatioF() or 1.0
    side = min(rect.width(), rect.height())
    x = (rect.center().x() - side / 2 + world.dx()) * dpr
    y = (rect.center().y() - side / 2 + world.dy()) * dpr
    fx, fy = math.floor(x), math.floor(y)
    qx = round((x - fx) * _SUBPIXEL) / _SUBPIXEL
    qy = round((y - fy) * _SUBPIXEL) / _SUBPIXEL
    key = (name, round(side * dpr * _SUBPIXEL), c.rgba(), stroke, dpr, qx, qy)
    pix = _ICON_CACHE.get(key)
    if pix is None:
        extent = math.ceil(side * dpr + 1) + 2 * _ICON_PAD
        pix = QPixmap(extent, extent)
        pix.setDevicePixelRatio(dpr)
        pix.fill(Qt.GlobalColor.transparent)
        q = QPainter(pix)
        ox, oy = (_ICON_PAD + qx) / dpr, (_ICON_PAD + qy) / dpr
        _stroke_icon(q, name, QRectF(ox, oy, side, side), c, stroke)
        q.end()
        _ICON_CACHE[key] = pix
        if len(_ICON_CACHE) > _ICON_CACHE_MAX:
            _ICON_CACHE.popitem(last=False)
    else:
        _ICON_CACHE.move_to_end(key)
    p.save()
    p.resetTransform()
    p.drawPixmap(QPointF((fx - _ICON_PAD) / dpr, (fy - _ICON_PAD) / dpr), pix)
    p.restore()


def icon_pixmap(name: str, size: int, color: str, dpr: float = 1.0) -> QPixmap:
    pix = QPixmap(int(size * dpr), int(size * dpr))
    pix.setDevicePixelRatio(dpr)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    _stroke_icon(p, name, QRectF(0, 0, size, size), qcolor(color), 1.8)
    p.end()
    return pix


def button_icon(name: str, color: str, size: int = 16) -> QIcon:
    screen = QGuiApplication.primaryScreen()
    dpr = screen.devicePixelRatio() if screen is not None else 1.0
    return _button_icon(name, color, size, dpr)


@lru_cache(maxsize=64)
def _button_icon(name: str, color: str, size: int, dpr: float) -> QIcon:
    return QIcon(icon_pixmap(name, size, color, dpr))


# --- primitives ---------------------------------------------------------------------------------


def _rounded(
    p: QPainter, rect: QRectF, radius: float, fill: str, border: str = "", width: float = 1
) -> None:
    """A filled rectangle (``radius`` 0 for footprints, :data:`PAD_RADIUS` for pads),
    optionally outlined inside its bounds."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, radius > 0)
    p.setBrush(qcolor(fill))
    if border:
        p.setPen(QPen(qcolor(border), width))
        rect = rect.adjusted(width / 2, width / 2, -width / 2, -width / 2)
    else:
        p.setPen(Qt.PenStyle.NoPen)
    if radius > 0:
        p.drawRoundedRect(rect, radius, radius)
    else:
        p.drawRect(rect)
    p.restore()


def _outline(p: QPainter, rect: QRectF, color: str, width: float = 1.0) -> None:
    """A square outline drawn inside ``rect``."""
    _rounded(p, rect, 0, "rgba(0, 0, 0, 0)", color, width)


def draw_pin1(p: QPainter, rect: QRectF, color: str, size: float = 7.0) -> None:
    """The pin-1 mark of a footprint: a small filled triangle in the top-left corner."""
    x, y = rect.left() + 4, rect.top() + 4
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(qcolor(color))
    p.drawPolygon(QPolygonF([QPointF(x, y), QPointF(x + size, y), QPointF(x, y + size)]))
    p.restore()


def draw_led(p: QPainter, rect: QRectF, color: str, *, on: bool = True) -> None:
    """A flat square debug LED (``on``) or an empty pad outline (off)."""
    if on:
        p.fillRect(rect, qcolor(color))
    else:
        _outline(p, rect, color)


def draw_checkbox(p: QPainter, rect: QRectF, state: str, t: th.Theme) -> None:
    """A 16-px solder-pad check box: ``all`` (gold, ticked), ``some`` (gold, dash),
    ``none`` (outline), ``locked`` (a lock: cannot be moved) or ``pick`` (an arrow:
    open the row and pick its items one by one; no check box)."""
    rect = QRectF(rect.center().x() - 8, rect.center().y() - 8, 16, 16)
    if state == "locked":
        draw_icon(p, "lock", rect, t.ink3, 1.6)
        return
    if state == "pick":
        draw_icon(p, "chevron", rect, t.link, 2.2)
        return
    if state in ("all", "some"):
        _rounded(p, rect, PAD_RADIUS, t.accent)
        if state == "all":
            draw_icon(p, "tick", rect.adjusted(2, 2, -2, -2), t.accent_ink, 2.8)
        else:
            p.fillRect(QRectF(rect.left() + 4, rect.center().y() - 1, 8, 2), qcolor(t.accent_ink))
    else:
        _rounded(p, rect, PAD_RADIUS, "rgba(0, 0, 0, 0)", t.box, 1.2)


def draw_status(
    p: QPainter,
    rect: QRectF,
    text: str,
    color: str,
    led: str | None = None,
    *,
    weight: int = 600,
    size: float = 12.5,
) -> None:
    """A status as LED + word in ``color``, no background or outline (the word always
    names the status: colour is never the only cue). ``led``: the LED fill (``""`` for
    none; default ``color``)."""
    x = rect.left()
    if led != "":
        draw_led(p, QRectF(x, rect.center().y() - LED / 2, LED, LED), led or color)
        x += LED + 7
    p.save()
    f = label_font(size, text, weight)
    p.setFont(f)
    p.setPen(qcolor(color))
    fm = label_metrics(size, text, weight)
    avail = int(rect.right() - x)
    p.drawText(
        QRectF(x, rect.top(), avail + 1, rect.height()),
        int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
        fm.elidedText(text, Qt.TextElideMode.ElideRight, avail),
    )
    p.restore()


def draw_chip(p: QPainter, rect: QRectF, text: str, grade: str, *, icon: str | None = None) -> None:
    """``■ 확인 필요 · 게임 (Steam)``: the grade's LED and its text colour (``icon`` is
    accepted for compatibility; every grade has an LED)."""
    t = current()
    draw_status(p, rect, text, th.grade_colors(t, grade)[0], th.led_color(t, grade))


@lru_cache(maxsize=4096)
def chip_width(text: str, *, icon: bool = True, weight: int = 600) -> int:
    return (
        label_metrics(12.5, text, weight).horizontalAdvance(text)
        + (int(LED) + 7 if icon else 0)
        + 2
    )


#: The advisory AI label after the grade: secondary (neutral colour, semi-bold).
AI_WEIGHT = 600


def draw_advisory(p: QPainter, rect: QRectF, text: str) -> None:
    """``AI 추정 · 다시 만들어지는 캐시`` in the neutral status colour (no LED: it is not a
    grade), body face."""
    p.save()
    p.setFont(font(12.5, AI_WEIGHT))
    p.setPen(qcolor(current().info_text))
    avail = int(rect.width())
    p.drawText(
        rect,
        int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
        metrics(12.5, AI_WEIGHT).elidedText(text, Qt.TextElideMode.ElideRight, avail),
    )
    p.restore()


def advisory_width(text: str) -> int:
    return metrics(12.5, AI_WEIGHT).horizontalAdvance(text) + 2


def grade_icon_name(grade: str) -> str:
    return {"safe": "safe", "check": "check"}.get(grade, "danger")


def _focus_ring(p: QPainter, rect: QRectF) -> None:
    _outline(p, rect, current().link, 2)


class IconLabel(QWidget):
    """A single stroke icon."""

    def __init__(
        self, name: str, size: int = 18, tone: str = "ink2", parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.name, self.tone = name, tone
        self.setFixedSize(size, size)

    def set_icon(self, name: str, tone: str | None = None) -> None:
        self.name = name
        if tone is not None:
            self.tone = tone
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt override
        p = QPainter(self)
        draw_icon(p, self.name, QRectF(self.rect()), getattr(current(), self.tone))
        p.end()


class Led(QWidget):
    """A square LED in a colour token (``safe``, ``check``, ``risk``, ``ink3``...);
    ``on=False`` draws an empty pad. Always placed next to a word."""

    def __init__(self, tone: str = "ink3", size: int = 8, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.token, self.on = tone, True
        self.setFixedSize(size, size)

    def set_led(self, token: str, on: bool = True) -> None:
        if (token, on) != (self.token, self.on):
            self.token, self.on = token, on
            self.update()

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt override
        p = QPainter(self)
        draw_led(p, QRectF(self.rect()), getattr(current(), self.token), on=self.on)
        p.end()


class RuledTag(QWidget):
    """A silkscreen tag: short text in a 1-px rule box (``AI``). No sparkle, no fill."""

    def __init__(self, text: str, tone: str = "ink2", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.text, self.tone = text, tone
        fm = label_metrics(11, text)
        self.setFixedSize(fm.horizontalAdvance(text) + 12, 18)

    def set_tone(self, tone: str) -> None:
        if tone != self.tone:
            self.tone = tone
            self.update()

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt override
        t = current()
        color = getattr(t, self.tone)
        p = QPainter(self)
        _outline(p, QRectF(self.rect()), color)
        p.setFont(label_font(11, self.text))
        p.setPen(qcolor(color))
        p.drawText(QRectF(self.rect()), int(Qt.AlignmentFlag.AlignCenter), self.text)
        p.end()


class Footprint(QFrame):
    """A ``QFrame#card`` (1-px rule outline from the style sheet) with the pin-1 mark."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("card")

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt override
        super().paintEvent(event)
        p = QPainter(self)
        draw_pin1(p, QRectF(self.rect()), current().rule)
        p.end()


class CheckBox(QCheckBox):
    """A check box drawn as a 16-px solder pad (gold when checked, with a tick) and its
    label. Keyboard focus outlines the box; the mouse does not."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.ring = False
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def _text_width(self) -> int:
        return metrics(14).horizontalAdvance(self.text().replace("&&", "&"))

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt override
        return QSize(26 + self._text_width() + 6, max(24, metrics(14).height() + 6))

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt override
        return QSize(26 + min(self._text_width(), 120), 24)

    def hasHeightForWidth(self) -> bool:  # noqa: N802 - Qt override
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802 - Qt override
        fm = metrics(14)
        r = fm.boundingRect(
            QRect(0, 0, max(1, width - 26), 10000),
            int(Qt.TextFlag.TextWordWrap),
            self.text().replace("&&", "&"),
        )
        return max(24, r.height() + 6)

    def hitButton(self, pos: Any) -> bool:  # noqa: N802 - Qt override
        return bool(self.rect().contains(pos))

    def focusInEvent(self, event: QFocusEvent) -> None:  # noqa: N802 - Qt override
        self.ring = event.reason() in KEYBOARD_REASONS
        super().focusInEvent(event)

    def focusOutEvent(self, event: QFocusEvent) -> None:  # noqa: N802 - Qt override
        self.ring = False
        super().focusOutEvent(event)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt override
        t = current()
        p = QPainter(self)
        box = QRectF(1, 3, 18, 18)
        enabled = self.isEnabled()
        state = {
            Qt.CheckState.Checked: "all",
            Qt.CheckState.PartiallyChecked: "some",
        }.get(self.checkState(), "none")
        draw_checkbox(p, box, state, t)
        if state == "none" and self.underMouse() and enabled:
            _rounded(p, QRectF(2, 4, 16, 16), PAD_RADIUS, "rgba(0, 0, 0, 0)", t.ink2, 1.2)
        if self.ring and self.hasFocus():
            _focus_ring(p, box.adjusted(-2, -2, 2, 2))
        p.setFont(font(14))
        p.setPen(qcolor(t.ink if enabled else t.ink3))
        p.drawText(
            QRectF(26, 0, self.width() - 26, self.height()),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap),
            self.text().replace("&&", "&"),
        )
        p.end()


class GradeChip(QWidget):
    """``■ 확인 필요 · 게임 (Steam)`` in the grade's text colour, no background (LED plus
    word: a grade is never shown by colour alone)."""

    def __init__(self, text: str = "", grade: str = "check", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.text, self.grade = text, grade
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.setAccessibleName(text)

    def set(self, text: str, grade: str) -> None:
        self.text, self.grade = text, grade
        self.setAccessibleName(text)
        self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt override
        return QSize(chip_width(self.text), 22)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt override
        return QSize(min(chip_width(self.text), 90), 22)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt override
        p = QPainter(self)
        draw_chip(p, QRectF(self.rect()), self.text, self.grade)
        p.end()


def _segments(width: float, pitch: float = 7.0) -> int:
    return max(1, int((width + 2) // pitch))


def draw_segments(
    p: QPainter, r: QRectF, lit: Callable[[int, int], str | None], pitch: float = 7.0
) -> None:
    """A segmented bar: ``pitch``-px cells with 2-px gaps; ``lit(i, n)`` gives the fill of
    cell ``i`` of ``n`` (None: the empty track)."""
    t = current()
    n = _segments(r.width(), pitch)
    cell = (r.width() + 2) / n - 2
    for i in range(n):
        color = lit(i, n)
        x = r.left() + i * (cell + 2)
        p.fillRect(QRectF(x, r.top(), cell, r.height()), qcolor(color or t.bar))


class UsageBar(QWidget):
    """A drive's used share as a segmented capacity bar (the risk LED colour when low)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ratio: float | None = None
        self.low = False
        self.setFixedHeight(12)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt override
        p = QPainter(self)
        draw_usage(p, QRectF(self.rect()), self.ratio, self.low)
        p.end()


def draw_usage(p: QPainter, r: QRectF, ratio: float | None, low: bool) -> None:
    t = current()
    used = t.usage_low if low else t.stripe

    def lit(i: int, n: int) -> str | None:
        if not ratio:
            return None
        return used if i < max(1, round(n * min(1.0, ratio))) else None

    draw_segments(p, r, lit)


class RunBar(QWidget):
    """The scan track, segmented: empty (waiting), a lit block sweeping across (running),
    every segment lit in the safe LED colour (done) or a few in the risk colour (failed)."""

    BLOCK = 7

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.state = "waiting"
        self.offset = 2 * self.BLOCK  # a lit block shows from the first frame
        self.setFixedHeight(8)
        self._timer = QTimer(self)
        self._timer.setInterval(60)
        self._timer.timeout.connect(self._tick)

    def set_state(self, state: str) -> None:
        self.state = state
        if state == "running":
            self._timer.start()
        else:
            self._timer.stop()
        self.update()

    def _tick(self) -> None:
        self.offset += 1
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt override
        t = current()
        p = QPainter(self)
        r = QRectF(self.rect())
        state, offset = self.state, self.offset

        def lit(i: int, n: int) -> str | None:
            if state == "running":
                head = offset % (n + self.BLOCK)
                return t.stripe if head - self.BLOCK <= i < head else None
            if state == "done":
                return t.safe
            if state == "failed":
                return t.risk if i < 3 else None
            return None

        draw_segments(p, r, lit)
        p.end()


class Steps(QWidget):
    """``■ 01 파일 목록 읽기   □ 02 규칙으로 등급 매기기``: LED per step (done = safe,
    current = check, to do = an empty pad) and a number."""

    def __init__(self, labels: Sequence[str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.labels = list(labels)
        self.states = ["todo"] * len(self.labels)
        self.setFixedHeight(22)

    def set_states(self, states: Sequence[str]) -> None:
        self.states = list(states)
        self.update()

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt override
        fm = metrics(13)
        return QSize(sum(fm.horizontalAdvance(s) + 64 for s in self.labels), 22)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt override
        t = current()
        p = QPainter(self)
        x = 0.0
        fm = metrics(13)
        num = metrics(12, 600, face="figure")
        for n, (label, state) in enumerate(zip(self.labels, self.states, strict=False), 1):
            led = QRectF(x, 7, LED, LED)
            if state == "done":
                draw_led(p, led, t.safe)
            elif state == "cur":
                draw_led(p, led, t.check)
            else:
                draw_led(p, led, t.rule, on=False)
            x += LED + 8
            digits = f"{n:02d}"
            p.setFont(font(12, 600, face="figure"))
            p.setPen(qcolor(t.ink3))
            p.drawText(QRectF(x, 0, 24, 22), int(Qt.AlignmentFlag.AlignVCenter), digits)
            x += num.horizontalAdvance(digits) + 6
            p.setFont(font(13, 600 if state == "cur" else 400))
            p.setPen(qcolor(t.ink if state == "cur" else t.ink2))
            w = fm.horizontalAdvance(label) + 4
            p.drawText(QRectF(x, 0, w + 8, 22), int(Qt.AlignmentFlag.AlignVCenter), label)
            x += w + 24
        p.end()


_LEVEL_LED = {"error": "risk", "warning": "check"}


class BannerFrame(QFrame):
    """An error / warning / info banner (plain text): a square frame tinted with the
    level's LED colour, an LED and the text."""

    def __init__(self, banner: Banner, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.banner = banner
        self.setObjectName("banner")
        self.setProperty("level", banner.level)
        row = QHBoxLayout(self)
        row.setContentsMargins(14, 11, 14, 11)
        row.setSpacing(12)
        holder = QWidget()  # the LED sits on the first line of the text
        holder.setFixedSize(8, 20)
        self.led = Led(_LEVEL_LED.get(banner.level, "ink3"), 8, holder)
        self.led.move(0, 6)
        row.addWidget(holder, 0, Qt.AlignmentFlag.AlignTop)
        self.label = plain(banner.text)
        row.addWidget(self.label, 1)


# --- navigation -------------------------------------------------------------------------------


class NavButton(QAbstractButton):
    """A nav rail item: a pad square and the label (the current page fills the pad with
    gold; no pill). Compact rails show the icon only, with the gold pad at the edge."""

    def __init__(self, icon: str, text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.icon_name = icon
        self.setText(text)
        self.setCheckable(True)
        self.setAutoExclusive(False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(text)
        self.compact = False
        self.ring = False
        self.setFixedHeight(38)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)

    def focusInEvent(self, event: QFocusEvent) -> None:  # noqa: N802 - Qt override
        self.ring = event.reason() in KEYBOARD_REASONS
        super().focusInEvent(event)

    def focusOutEvent(self, event: QFocusEvent) -> None:  # noqa: N802 - Qt override
        self.ring = False
        super().focusOutEvent(event)

    def set_compact(self, compact: bool) -> None:
        self.compact = compact
        self.setToolTip(tip(self.text()) if compact else "")
        self.update()

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt override
        return QSize(48 if self.compact else 196, 38)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt override
        t = current()
        p = QPainter(self)
        r = QRectF(self.rect())
        on = self.isChecked()
        enabled = self.isEnabled()
        hover = self.underMouse() and enabled and not on
        if hover:
            p.fillRect(r, qcolor(t.panel2))
        if self.ring and self.hasFocus():
            _focus_ring(p, r)
        color = t.ink if on else (t.ink2 if enabled else t.ink3)
        if not enabled:
            p.setOpacity(0.7)
        pad = QRectF(14, r.center().y() - LED / 2, LED, LED)
        if self.compact:
            if on:
                draw_led(p, QRectF(4, r.center().y() - LED / 2, LED, LED), t.accent)
            draw_icon(
                p, self.icon_name, QRectF(r.center().x() - 9, r.center().y() - 9, 18, 18), color
            )
        else:
            if on:
                draw_led(p, pad, t.accent)
            else:
                draw_led(p, pad, t.ink3 if hover else t.rule, on=False)
            p.setFont(font(14.5, 600 if on else 400, face="label"))
            p.setPen(qcolor(color))
            p.drawText(r.adjusted(34, 0, -8, 0), int(Qt.AlignmentFlag.AlignVCenter), self.text())
        p.end()


class _BrandMark(QWidget):
    """The app mark (the fleeing ghost of the app icon, ``gui.mark``) in the rail header.
    Its own brand colours, the same in both themes."""

    SIZE = 28

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(self.SIZE, self.SIZE)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt override
        p = QPainter(self)
        paint_mark(p, 0, 0, self.SIZE)
        p.end()


class NavRail(QFrame):
    """The left rail: brand, the pages and the trust note (plain small text, no box)."""

    WIDE = 220
    NARROW = 64

    def __init__(
        self, items: Sequence[tuple[str, str, str]], trust: str, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.setObjectName("nav")
        self.setFixedWidth(self.WIDE)
        col = QVBoxLayout(self)
        col.setContentsMargins(8, 20, 8, 20)
        col.setSpacing(2)
        brand = QHBoxLayout()
        brand.setContentsMargins(10, 0, 8, 22)
        brand.setSpacing(10)
        self.mark = _BrandMark()
        self.brand_label = plain("WhereIsMyGB", "brand", wrap=False)
        brand.addWidget(self.mark)
        brand.addWidget(self.brand_label, 1)
        col.addLayout(brand)
        self.buttons: dict[str, NavButton] = {}
        for key, icon, text in items:
            b = NavButton(icon, text)
            self.buttons[key] = b
            col.addWidget(b)
        col.addStretch(1)
        self.trust = QWidget()
        tl = QVBoxLayout(self.trust)
        tl.setContentsMargins(14, 12, 10, 0)
        self.trust_label = plain(trust, "trust")
        tl.addWidget(self.trust_label)
        col.addWidget(self.trust)
        self.compact = False

    def set_current(self, key: str | None) -> None:
        for k, b in self.buttons.items():
            b.setChecked(k == key)

    def set_compact(self, compact: bool) -> None:
        if compact == self.compact:
            return
        self.compact = compact
        self.setFixedWidth(self.NARROW if compact else self.WIDE)
        self.brand_label.setVisible(not compact)
        self.trust.setVisible(not compact)
        self.setToolTip(tip(self.trust_label.text()) if compact else "")
        for b in self.buttons.values():
            b.set_compact(compact)


# --- drives -----------------------------------------------------------------------------------


class DriveCardWidget(QAbstractButton):
    """A drive strip (painted, like an M.2 label): rule outline with the pin-1 mark; the
    letter in figures, name and type; a segmented capacity bar; free space in figures; the
    check box. A scannable strip is a checkable button: a click, Space or Enter toggles it
    and assistive technology reads its checked state. A strip that cannot be scanned is
    lower, not checkable and says why."""

    picked = Signal(str, bool)
    HEIGHT = 100
    COMPACT = 76
    #: Width of the keyboard-focus margin around the outline.
    RING = 3

    def __init__(
        self, card: DriveCard, lang: str, texts: dict[str, str], parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.card = card
        self.lang = lang
        self.texts = texts
        self.ring = False
        self.setCheckable(card.scannable)
        self.setFixedHeight(self.HEIGHT if card.scannable else self.COMPACT)
        self.setMinimumWidth(520)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        if card.scannable:
            self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setText(amp(card.name))
        self.setToolTip(tip(card.reason) if card.reason else "")
        self.toggled.connect(self._on_toggled)
        self._describe()

    @property
    def checked(self) -> bool:
        return self.isChecked()

    def set_checked(self, on: bool) -> None:
        self.setChecked(on and self.card.scannable)

    def _on_toggled(self, on: bool) -> None:
        self._describe()
        self.update()
        self.picked.emit(self.card.root, on)

    def _describe(self) -> None:
        state = "" if not self.card.scannable else ("drive_on" if self.isChecked() else "drive_off")
        text = self.card.accessible(self.lang)
        if state:
            text = f"{text}, {tr(self.lang, f'gui.a11y.{state}')}"
        self.setAccessibleName(text)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - Qt override
        if self.card.scannable and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.toggle()
        else:
            super().keyPressEvent(event)

    def focusInEvent(self, event: QFocusEvent) -> None:  # noqa: N802 - Qt override
        self.ring = event.reason() in KEYBOARD_REASONS
        super().focusInEvent(event)

    def focusOutEvent(self, event: QFocusEvent) -> None:  # noqa: N802 - Qt override
        self.ring = False
        super().focusOutEvent(event)

    def enterEvent(self, event: QEnterEvent) -> None:  # noqa: N802 - Qt override
        super().enterEvent(event)
        self.update()

    def _text(
        self,
        p: QPainter,
        rect: QRectF,
        text: str,
        f: QFont,
        color: str,
        align: Qt.AlignmentFlag = Qt.AlignmentFlag.AlignLeft,
    ) -> None:
        p.setFont(f)
        p.setPen(qcolor(color))
        fm = QFontMetrics(f)
        p.drawText(
            rect,
            int(align | Qt.AlignmentFlag.AlignVCenter),
            fm.elidedText(text, Qt.TextElideMode.ElideRight, int(rect.width())),
        )

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt override
        t = current()
        c = self.card
        p = QPainter(self)
        outer = QRectF(self.rect())
        r = outer.adjusted(self.RING, self.RING, -self.RING, -self.RING)
        on = self.isChecked()
        hover = self.underMouse() and c.scannable
        if self.ring and self.hasFocus():
            _focus_ring(p, outer)
        if hover and not on:
            p.fillRect(r, qcolor(t.panel))
        border = t.line if not c.scannable else (t.accent if on else t.ink3 if hover else t.rule)
        _outline(p, r, border, 1.5 if on else 1.0)
        draw_pin1(p, r, t.accent if on else (t.rule if c.scannable else t.line))
        muted = not c.scannable
        cy = r.center().y()
        x0 = r.left() + 24
        right = r.right() - 20
        # the letter, in figures
        letter = f"{c.letter}:" if c.letter else ""
        self._text(
            p,
            QRectF(x0, cy - 20, 56, 40),
            letter,
            font(30, 600, face="figure"),
            t.ink3 if muted else t.ink,
        )
        # name, type, last scan
        x1 = x0 + 64
        name_w = 240.0
        lines = [(c.name, font(15, 600), t.ink2 if muted else t.ink, 22)]
        if c.meta:
            lines.append((c.meta, label_font(11.5, c.meta), t.ink3, 18))
        if c.scannable and c.last_scan:
            lines.append((c.last_scan, font(12), t.ink3, 18))
        total = sum(h for *_, h in lines)
        y = cy - total / 2
        for text, f, color, h in lines:
            self._text(p, QRectF(x1, y, name_w, h), text, f, color)
            y += h
        x2 = x1 + name_w + 24
        if not c.scannable:
            draw_icon(p, "lock", QRectF(x2, cy - 8, 16, 16), t.ink3, 1.6)
            p.setFont(font(13))
            p.setPen(qcolor(t.ink2))
            p.drawText(
                QRectF(x2 + 26, r.top() + 10, max(10.0, right - x2 - 26), r.height() - 20),
                int(
                    Qt.AlignmentFlag.AlignLeft
                    | Qt.AlignmentFlag.AlignVCenter
                    | Qt.TextFlag.TextWordWrap
                ),
                c.reason,
            )
            p.end()
            return
        # the check box at the far right, free space in figures before it
        box = QRectF(right - 16, cy - 8, 16, 16)
        draw_checkbox(p, box, "all" if on else "none", t)
        free_right = box.left() - 24
        free_w = 132.0
        free = c.free or "-"
        self._text(
            p,
            QRectF(free_right - free_w, cy - 22, free_w, 30),
            free,
            font(24, 600, face="figure"),
            t.ink,
            Qt.AlignmentFlag.AlignRight,
        )
        label = self.texts["free"]
        self._text(
            p,
            QRectF(free_right - free_w, cy + 9, free_w, 16),
            label,
            label_font(11.5, label),
            t.ink3,
            Qt.AlignmentFlag.AlignRight,
        )
        # the capacity map between them
        bar_right = free_right - free_w - 28
        bar = QRectF(x2, cy - 12, max(40.0, bar_right - x2), 12)
        draw_usage(p, bar, c.ratio, c.low)
        info = " · ".join(s for s in (c.usage, c.percent) if s)
        self._text(p, QRectF(bar.left(), cy + 6, bar.width(), 18), info, font(12), t.ink3)
        if c.low:
            low = self.texts["low"]
            w = chip_width(low)
            draw_status(p, QRectF(bar.right() - w, cy + 6, w, 18), low, t.risk_text, t.usage_low)
        p.end()


class SkeletonCard(QWidget):
    """A placeholder strip while the drives are being read."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(DriveCardWidget.HEIGHT)
        self.setMinimumWidth(280)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt override
        t = current()
        p = QPainter(self)
        r = QRectF(self.rect()).adjusted(3, 3, -3, -3)
        _outline(p, r, t.line)
        draw_pin1(p, r, t.line)
        cy = r.center().y()
        x0 = r.left() + 24
        p.fillRect(QRectF(x0, cy - 14, 40, 28), qcolor(t.panel2))
        p.fillRect(QRectF(x0 + 64, cy - 14, 150, 12), qcolor(t.panel2))
        p.fillRect(QRectF(x0 + 64, cy + 4, 100, 9), qcolor(t.bar))
        draw_segments(
            p,
            QRectF(x0 + 328, cy - 12, max(40.0, r.right() - 220 - x0 - 328), 12),
            lambda i, n: None,
        )
        p.fillRect(QRectF(r.right() - 160, cy - 14, 100, 22), qcolor(t.panel2))
        p.end()


class StripStack(QWidget):
    """Drive strips stacked full width, ``gap`` px apart (each keeps its own height)."""

    def __init__(self, gap: int = 12, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.gap = gap
        self.items: list[QWidget] = []
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

    def set_widgets(self, widgets: Sequence[QWidget]) -> None:
        for w in self.items:
            w.hide()
            w.deleteLater()
        self.items = list(widgets)
        for w in self.items:
            w.setParent(self)
            w.show()
        self._relayout()
        self.updateGeometry()

    def hasHeightForWidth(self) -> bool:  # noqa: N802 - Qt override
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802 - Qt override
        if not self.items:
            return 0
        return sum(w.height() for w in self.items) + (len(self.items) - 1) * self.gap

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt override
        return QSize(640, self.heightForWidth(640))

    def resizeEvent(self, event: Any) -> None:  # noqa: N802 - Qt override
        super().resizeEvent(event)
        self._relayout()

    def _relayout(self) -> None:
        y = 0
        for item in self.items:
            item.setGeometry(0, y, self.width(), item.height())
            y += item.height() + self.gap
        self.setMinimumHeight(self.heightForWidth(self.width()))


# --- results ----------------------------------------------------------------------------------


class MemoryMap(QWidget):
    """One full-width bar split by grade (safe / check / risk) in proportion to their
    sizes, 2-px board gaps between segments, inside a rule outline, with a scale below.
    A grade filtered out is drawn as an empty outline. The legend (:class:`GradeBin`)
    under it carries the words, sizes and counts: the bar never stands alone."""

    BAR = 18

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.parts: list[tuple[str, int, bool]] = []
        self.setFixedHeight(self.BAR + 6 + 6)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_parts(self, parts: Sequence[tuple[str, int, bool]], accessible: str = "") -> None:
        """``(grade, bytes, shown)`` per grade, in order."""
        self.parts = list(parts)
        self.setAccessibleName(accessible)
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt override
        t = current()
        p = QPainter(self)
        frame = QRectF(0, 0, self.width(), self.BAR + 6)
        _outline(p, frame, t.rule)
        inner = frame.adjusted(3, 3, -3, -3)
        total = sum(size for _, size, _ in self.parts)
        if total > 0:
            sized = [(g, s, shown) for g, s, shown in self.parts if s > 0]
            gaps = 2 * (len(sized) - 1)
            avail = inner.width() - gaps
            x = inner.left()
            for n, (grade, size, shown) in enumerate(sized):
                w = max(2.0, avail * size / total)
                if n == len(sized) - 1:
                    w = inner.right() - x
                seg = QRectF(x, inner.top(), w, inner.height())
                color = th.led_color(t, grade)
                if shown:
                    p.fillRect(seg, qcolor(color))
                else:
                    _outline(p, seg, color)
                x += w + 2
        # the scale: ticks at 0, 25, 50, 75 and 100 %
        y = frame.bottom() + 2
        for k in range(5):
            tx = min(frame.left() + frame.width() * k / 4, frame.right() - 1)
            p.fillRect(QRectF(tx, y, 1, 4 if k % 2 == 0 else 3), qcolor(t.rule))
        p.end()


class GradeBin(QAbstractButton):
    """A legend entry of the memory map that filters the list: LED + grade word, size in
    figures, count, and the grade's meaning in one short line."""

    HEIGHT = 54

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.view: BinView | None = None
        self.dimmed = False
        self.ring = False
        self.setCheckable(True)
        self.setFixedHeight(self.HEIGHT)
        self.setMinimumWidth(150)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)

    def set_view(self, view: BinView, *, checked: bool, dimmed: bool) -> None:
        self.view = view
        self.dimmed = dimmed
        self.setChecked(checked)
        self.setText(view.label)
        self.setAccessibleName(f"{view.label}: {view.size}, {view.count}. {view.meaning}")
        self.setToolTip(tip(view.meaning))
        self.update()

    def focusInEvent(self, event: QFocusEvent) -> None:  # noqa: N802 - Qt override
        self.ring = event.reason() in KEYBOARD_REASONS
        super().focusInEvent(event)

    def focusOutEvent(self, event: QFocusEvent) -> None:  # noqa: N802 - Qt override
        self.ring = False
        super().focusOutEvent(event)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt override
        v = self.view
        if v is None:
            return
        t = current()
        grade = v.grade.value
        fg, tint = th.grade_colors(t, grade)
        p = QPainter(self)
        r = QRectF(self.rect())
        if self.underMouse():
            p.fillRect(r, qcolor(tint))
        if self.isChecked():
            p.fillRect(QRectF(r.left(), r.bottom() - 2, r.width(), 2), qcolor(t.accent))
        if self.ring and self.hasFocus():
            _focus_ring(p, r)
        dim = self.dimmed
        x, w = r.left() + 10, r.width() - 20
        top = r.top() + 8
        draw_led(p, QRectF(x, top + 7, 10, 10), th.led_color(t, grade), on=not dim)
        p.setFont(label_font(13.5, v.label))
        p.setPen(qcolor(t.ink3 if dim else fg))
        word_w = label_metrics(13.5, v.label).horizontalAdvance(v.label)
        p.drawText(QRectF(x + 18, top, word_w + 4, 24), int(Qt.AlignmentFlag.AlignVCenter), v.label)
        size_f = font(18, 600, face="figure")
        size_w = QFontMetrics(size_f).horizontalAdvance(v.size)
        p.setFont(size_f)
        p.setPen(qcolor(t.ink3 if dim else t.ink))
        p.drawText(
            QRectF(x + w - size_w - 2, top, size_w + 2, 24),
            int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight),
            v.size,
        )
        y2 = top + 24
        count_w = metrics(12.5, 400, face="figure").horizontalAdvance(v.count) + 2
        p.setFont(font(12.5, 400, face="figure"))
        p.setPen(qcolor(t.ink3))
        p.drawText(
            QRectF(x + w - count_w, y2, count_w, 18),
            int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight),
            v.count,
        )
        mw = int(w - count_w - 30)
        p.setFont(font(12))
        p.drawText(
            QRectF(x + 18, y2, mw, 18),
            int(Qt.AlignmentFlag.AlignVCenter),
            metrics(12).elidedText(v.meaning, Qt.TextElideMode.ElideRight, mw),
        )
        p.end()


ROW_ROLE = Qt.ItemDataRole.UserRole + 1
_CHECK_STATES = {
    "all": Qt.CheckState.Checked,
    "some": Qt.CheckState.PartiallyChecked,
    "none": Qt.CheckState.Unchecked,
    "pick": Qt.CheckState.Unchecked,
}


class RowListModel(QAbstractListModel):
    """The ranked rows of the results page (``RowView`` s)."""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.rows: list[RowView] = []
        self.max_size = 1
        self.state: Callable[[str], str] = lambda key: "locked"
        self.lang = "en"
        self._index: dict[str, int] = {}

    def set_rows(
        self, rows: Sequence[RowView], state: Callable[[str], str], lang: str = "en"
    ) -> None:
        """Show ``rows`` (a filter change). An unchanged list only repaints."""
        rows = list(rows)
        if [r.key for r in rows] == [r.key for r in self.rows] and state == self.state:
            self.rows, self.lang = rows, lang
            self.changed()
            return
        self.beginResetModel()
        self.rows = rows
        self.state = state
        self.lang = lang
        self.max_size = max((r.size for r in self.rows), default=1) or 1
        self._index = {r.key: n for n, r in enumerate(self.rows)}
        self.endResetModel()

    def row_of(self, key: str) -> int:
        """The row number of ``key`` (-1 when not shown)."""
        return self._index.get(key, -1)

    def rowCount(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> int:  # noqa: N802, B008
        return 0 if parent.isValid() else len(self.rows)

    def data(
        self, index: QModelIndex | QPersistentModelIndex, role: int = Qt.ItemDataRole.DisplayRole
    ) -> Any:
        if not index.isValid() or not 0 <= index.row() < len(self.rows):
            return None
        row = self.rows[index.row()]
        if role == ROW_ROLE:
            return row
        state = self.state(row.key)
        if role == Qt.ItemDataRole.CheckStateRole:
            return _CHECK_STATES.get(state)
        chip = f"{row.chip}, {row.advisory}" if row.advisory else row.chip
        if role == Qt.ItemDataRole.AccessibleTextRole:
            return f"{row.title}, {chip}, {row.size_text}, {state_text(state, self.lang)}"
        if role == Qt.ItemDataRole.DisplayRole:
            return f"{row.title}, {chip}, {row.size_text}"
        if role == Qt.ItemDataRole.ToolTipRole:
            return tip(f"{row.title}\n{row.description}")
        return None

    def replace_rows(self, rows: Iterable[RowView]) -> list[str]:
        """Swap in new versions of shown rows (same keys: an advisory label arrived) and
        repaint only those rows; rows not shown are ignored. Returns the keys repainted."""
        done: list[str] = []
        for row in rows:
            n = self._index.get(row.key, -1)
            if n < 0:
                continue
            self.rows[n] = row
            done.append(row.key)
            self.dataChanged.emit(self.index(n), self.index(n))
        return done

    def changed(self, keys: Iterable[str] | None = None) -> None:
        """Repaint the rows of ``keys`` (every row when None)."""
        if not self.rows:
            return
        if keys is None:
            self.dataChanged.emit(self.index(0), self.index(len(self.rows) - 1))
            return
        for key in keys:
            n = self._index.get(key, -1)
            if n >= 0:
                self.dataChanged.emit(self.index(n), self.index(n))


class _Columns:
    """Where the columns of a results row sit for a row ``width`` (shared by the rows and
    the header, so they line up): check box, grade, name, size bar, size."""

    BOX_X = 16
    SIZE_W = 84
    PAD = 16

    def __init__(self, width: float) -> None:
        self.grade_x = 46.0
        self.grade_w = 126.0 if width >= 560 else 104.0
        self.name_x = self.grade_x + self.grade_w + 12
        self.size_right = width - self.PAD
        self.bar_w = (72.0 if width >= 720 else 56.0) if width >= 520 else 0.0
        self.bar_x = self.size_right - self.SIZE_W - 12 - self.bar_w
        self.name_w = (
            (self.bar_x if self.bar_w else self.size_right - self.SIZE_W) - 16 - self.name_x
        )


class TableHeader(QWidget):
    """The column labels over the results rows (silkscreen labels, same columns)."""

    HEIGHT = 30

    def __init__(self, labels: Sequence[str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.labels = list(labels)  # grade, name, size
        self.setFixedHeight(self.HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.inset = 0
        """Width of the list's vertical scroll bar when shown (the size column moves left)."""

    def set_inset(self, inset: int) -> None:
        if inset != self.inset:
            self.inset = inset
            self.update()

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt override
        t = current()
        p = QPainter(self)
        r = QRectF(self.rect())
        p.fillRect(QRectF(r.left(), r.bottom() - 1, r.width(), 1), qcolor(t.rule))
        cols = _Columns(r.width() - self.inset)
        grade, name, size = (self.labels + ["", "", ""])[:3]
        for text, x, w, align in (
            (grade, cols.grade_x, cols.grade_w, Qt.AlignmentFlag.AlignLeft),
            (name, cols.name_x, cols.name_w, Qt.AlignmentFlag.AlignLeft),
            (size, cols.size_right - cols.SIZE_W, cols.SIZE_W, Qt.AlignmentFlag.AlignRight),
        ):
            p.setFont(label_font(11.5, text))
            p.setPen(qcolor(t.ink3))
            p.drawText(
                QRectF(x, r.top(), w, r.height() - 1),
                int(align | Qt.AlignmentFlag.AlignVCenter),
                text,
            )
        p.end()


class RowDelegate(QStyledItemDelegate):
    """Paints a results row like a table row: check box (or lock), LED + grade word with
    the sub-category under it, title with the description (and the AI guess) under it, a
    thin proportional size bar, and the size in figures. Hover = pad fill, current row =
    gold-soft fill; a trace line below."""

    HEIGHT = 56

    def sizeHint(
        self, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex
    ) -> QSize:  # noqa: N802
        return QSize(400, self.HEIGHT)

    @staticmethod
    def box_rect(rect: QRect) -> QRectF:
        return QRectF(rect.left() + _Columns.BOX_X, rect.center().y() - 8 + 0.5, 16, 16)

    def paint(
        self, p: QPainter, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex
    ) -> None:
        row: RowView | None = index.data(ROW_ROLE)
        if row is None:
            return
        model = index.model()
        state = model.state(row.key) if isinstance(model, RowListModel) else "locked"
        max_size = model.max_size if isinstance(model, RowListModel) else max(row.size, 1)
        t = current()
        r = QRectF(option.rect)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hover = bool(option.state & QStyle.StateFlag.State_MouseOver)
        p.save()
        p.fillRect(r, qcolor(t.accent_soft if selected else (t.panel2 if hover else t.panel)))
        p.fillRect(QRectF(r.left(), r.bottom(), r.width(), 1), qcolor(t.line))
        draw_checkbox(p, self.box_rect(option.rect), state, t)
        cols = _Columns(r.width())
        x0 = r.left()
        top, mid = r.top() + 9, r.top() + r.height() / 2
        grade = row.grade.value
        # grade: LED + word, the sub-category under it
        gx = x0 + cols.grade_x
        draw_status(
            p,
            QRectF(gx, top, cols.grade_w, 20),
            row.grade_label,
            th.grade_colors(t, grade)[0],
            th.led_color(t, grade),
        )
        prefix = f"{row.grade_label} · "
        sub = row.chip[len(prefix) :] if row.chip.startswith(prefix) else ""
        if sub:
            w = int(cols.grade_w - 15)
            p.setFont(font(12))
            p.setPen(qcolor(t.ink3))
            p.drawText(
                QRectF(gx + 15, mid + 1, w, 18),
                int(Qt.AlignmentFlag.AlignVCenter),
                metrics(12).elidedText(sub, Qt.TextElideMode.ElideRight, w),
            )
        # name: title, the AI guess and the description under it
        nx, nw = x0 + cols.name_x, int(cols.name_w)
        p.setFont(font(14, 600))
        p.setPen(qcolor(t.ink))
        p.drawText(
            QRectF(nx, top, nw, 20),
            int(Qt.AlignmentFlag.AlignVCenter),
            metrics(14, 600).elidedText(row.title, Qt.TextElideMode.ElideRight, nw),
        )
        dx = nx
        if row.advisory:
            aw = min(float(advisory_width(row.advisory)), float(nw))
            if aw > 48:
                draw_advisory(p, QRectF(dx, mid + 1, aw, 18), row.advisory)
                dx += aw + 10
        dw = int(nx + nw - dx)
        if dw > 40:
            p.setFont(font(12.5))
            p.setPen(qcolor(t.ink3))
            p.drawText(
                QRectF(dx, mid + 1, dw, 18),
                int(Qt.AlignmentFlag.AlignVCenter),
                metrics(12.5).elidedText(row.description, Qt.TextElideMode.ElideRight, dw),
            )
        # size: a thin bar, then the figure
        if cols.bar_w:
            bar = QRectF(x0 + cols.bar_x, mid - 2, cols.bar_w, 4)
            p.fillRect(bar, qcolor(t.bar))
            p.fillRect(
                QRectF(bar.left(), bar.top(), max(2.0, bar.width() * row.size / max_size), 4),
                qcolor(t.barfill),
            )
        p.setFont(font(15, 600, face="figure"))
        p.setPen(qcolor(t.ink))
        p.drawText(
            QRectF(x0 + cols.size_right - cols.SIZE_W, r.top(), cols.SIZE_W, r.height()),
            int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
            row.size_text,
        )
        p.restore()


class RowList(QListView):
    """The ranked list: a click on the check box (or Space) toggles the row, any other
    click makes it the current row."""

    toggle = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setUniformItemSizes(True)
        self.setSelectionMode(QListView.SelectionMode.SingleSelection)
        self.setVerticalScrollMode(QListView.ScrollMode.ScrollPerPixel)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.viewport().setAttribute(Qt.WidgetAttribute.WA_Hover)

    def _key(self, index: QModelIndex) -> str | None:
        row = index.data(ROW_ROLE) if index.isValid() else None
        return row.key if isinstance(row, RowView) else None

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt override
        index = self.indexAt(event.position().toPoint())
        key = self._key(index)
        if key is not None and event.button() == Qt.MouseButton.LeftButton:
            box = RowDelegate.box_rect(self.visualRect(index)).adjusted(-8, -12, 8, 12)
            if box.contains(event.position()):
                self.setCurrentIndex(index)
                self.toggle.emit(key)
                return
        super().mousePressEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - Qt override
        key = self._key(self.currentIndex())
        if key is not None and event.key() == Qt.Key.Key_Space:
            self.toggle.emit(key)
            return
        super().keyPressEvent(event)


MEMBER_ROLE = Qt.ItemDataRole.UserRole + 3


class MemberListModel(QAbstractListModel):
    """The items of a grouped row in the detail pane, each checked one by one. One item
    view instead of a check box per member: a drive-wide group (every ``__pycache__``)
    has thousands of members, and that many widgets froze the window for seconds."""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.rows: list[MemberView] = []
        self.checked: Callable[[str], bool] = lambda item_id: False
        self.lang = "en"
        self._index: dict[str, int] = {}
        self.on_toggle: Callable[[str, bool], None] | None = None
        """Called for a check or uncheck that does not come from :class:`MemberList`
        (assistive technology sets the check state through the model)."""

    def set_rows(
        self, rows: Sequence[MemberView], checked: Callable[[str], bool], lang: str = "en"
    ) -> None:
        self.beginResetModel()
        self.rows = list(rows)
        self.checked = checked
        self.lang = lang
        self._index = {m.item_id: n for n, m in enumerate(self.rows)}
        self.endResetModel()

    def label(self, row: MemberView) -> str:
        return f"{row.title}  ·  {row.size}"

    def is_checked(self, item_id: str) -> bool:
        return item_id in self._index and self.checked(item_id)

    def rowCount(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> int:  # noqa: N802, B008
        return 0 if parent.isValid() else len(self.rows)

    def flags(self, index: QModelIndex | QPersistentModelIndex) -> Qt.ItemFlag:
        if not index.isValid() or not 0 <= index.row() < len(self.rows):
            return Qt.ItemFlag.NoItemFlags
        if not self.rows[index.row()].movable:
            return Qt.ItemFlag.NoItemFlags
        return (
            Qt.ItemFlag.ItemIsEnabled
            | Qt.ItemFlag.ItemIsSelectable
            | Qt.ItemFlag.ItemIsUserCheckable
        )

    def data(
        self, index: QModelIndex | QPersistentModelIndex, role: int = Qt.ItemDataRole.DisplayRole
    ) -> Any:
        if not index.isValid() or not 0 <= index.row() < len(self.rows):
            return None
        row = self.rows[index.row()]
        if role == MEMBER_ROLE:
            return row
        if role == Qt.ItemDataRole.CheckStateRole:
            if not row.movable:
                return None
            return Qt.CheckState.Checked if self.checked(row.item_id) else Qt.CheckState.Unchecked
        if role == Qt.ItemDataRole.DisplayRole:
            return self.label(row)
        if role == Qt.ItemDataRole.AccessibleTextRole:
            state = ("all" if self.checked(row.item_id) else "none") if row.movable else "locked"
            return f"{self.label(row)}, {state_text(state, self.lang)}"
        if role == Qt.ItemDataRole.ToolTipRole:
            return tip(row.path)
        return None

    def setData(  # noqa: N802 - Qt override
        self,
        index: QModelIndex | QPersistentModelIndex,
        value: Any,
        role: int = Qt.ItemDataRole.EditRole,
    ) -> bool:
        if role != Qt.ItemDataRole.CheckStateRole or self.on_toggle is None:
            return False
        if not index.isValid() or not 0 <= index.row() < len(self.rows):
            return False
        row = self.rows[index.row()]
        if not row.movable:
            return False
        on = value in (Qt.CheckState.Checked, Qt.CheckState.Checked.value)
        self.on_toggle(row.item_id, on)
        return True

    def changed(self, item_ids: Iterable[str] | None = None) -> None:
        """Repaint the rows of ``item_ids`` (every row when None)."""
        if not self.rows:
            return
        if item_ids is None:
            self.dataChanged.emit(self.index(0), self.index(len(self.rows) - 1))
            return
        for item_id in item_ids:
            n = self._index.get(item_id, -1)
            if n >= 0:
                self.dataChanged.emit(self.index(n), self.index(n))


class MemberDelegate(QStyledItemDelegate):
    """A member row: check box (or a lock when it cannot be moved) and ``title · size``."""

    HEIGHT = 30

    def sizeHint(
        self, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex
    ) -> QSize:  # noqa: N802
        return QSize(200, self.HEIGHT)

    @staticmethod
    def box_rect(rect: QRect) -> QRectF:
        return QRectF(rect.left() + 2, rect.center().y() - 9 + 0.5, 18, 18)

    def paint(
        self, p: QPainter, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex
    ) -> None:
        row: MemberView | None = index.data(MEMBER_ROLE)
        if row is None:
            return
        model = index.model()
        on = isinstance(model, MemberListModel) and model.is_checked(row.item_id)
        t = current()
        r = QRectF(option.rect)
        hover = bool(option.state & QStyle.StateFlag.State_MouseOver) and row.movable
        focus = bool(option.state & QStyle.StateFlag.State_HasFocus)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(r, qcolor(t.panel2 if hover or focus else t.panel))
        state = ("all" if on else "none") if row.movable else "locked"
        draw_checkbox(p, self.box_rect(option.rect), state, t)
        x = r.left() + 28
        w = int(r.right() - 4 - x)
        p.setFont(font(14))
        p.setPen(qcolor(t.ink if row.movable else t.ink3))
        p.drawText(
            QRectF(x, r.top(), w, r.height()),
            int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
            metrics(14).elidedText(f"{row.title}  ·  {row.size}", Qt.TextElideMode.ElideMiddle, w),
        )
        p.restore()


class MemberList(QListView):
    """The members of a grouped row: a click or Space toggles the item under it (only
    movable items: the model marks the rest as disabled)."""

    toggle = Signal(str, bool)
    ROWS_SHOWN = 10

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("members")
        self.setMouseTracking(True)
        self.setUniformItemSizes(True)
        # Lay a long group out in slices between events (tens of thousands of members).
        self.setLayoutMode(QListView.LayoutMode.Batched)
        self.setBatchSize(500)
        self.setSelectionMode(QListView.SelectionMode.NoSelection)
        self.setVerticalScrollMode(QListView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.viewport().setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setItemDelegate(MemberDelegate(self))

    def fit(self, rows: int) -> None:
        """As tall as ``rows`` members, at most :attr:`ROWS_SHOWN` (then it scrolls)."""
        shown = max(1, min(rows, self.ROWS_SHOWN))
        self.setFixedHeight(shown * MemberDelegate.HEIGHT + 2)

    def _flip(self, index: QModelIndex) -> None:
        model = self.model()
        if not isinstance(model, MemberListModel) or not index.isValid():
            return
        row = model.rows[index.row()]
        if row.movable:
            self.toggle.emit(row.item_id, not model.is_checked(row.item_id))

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt override
        index = self.indexAt(event.position().toPoint())
        if index.isValid() and event.button() == Qt.MouseButton.LeftButton:
            self.setCurrentIndex(index)
            self._flip(index)
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt override
        self.mousePressEvent(event)  # a fast second click toggles again, like a check box

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - Qt override
        if event.key() == Qt.Key.Key_Space:
            self._flip(self.currentIndex())
            return
        super().keyPressEvent(event)


CONFIRM_ROLE = Qt.ItemDataRole.UserRole + 4


class ConfirmRowModel(QAbstractListModel):
    """The items of the move confirmation (one item view: thousands can be selected)."""

    def __init__(self, rows: Sequence[ConfirmRow], parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.rows = list(rows)

    def rowCount(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> int:  # noqa: N802, B008
        return 0 if parent.isValid() else len(self.rows)

    def data(
        self, index: QModelIndex | QPersistentModelIndex, role: int = Qt.ItemDataRole.DisplayRole
    ) -> Any:
        if not index.isValid() or not 0 <= index.row() < len(self.rows):
            return None
        row = self.rows[index.row()]
        if role == CONFIRM_ROLE:
            return row
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.AccessibleTextRole):
            return f"{row.grade_label}: {row.title}, {row.size}"
        if role == Qt.ItemDataRole.ToolTipRole:
            return tip(row.path or row.title)
        return None


class ConfirmRowDelegate(QStyledItemDelegate):
    """A confirmation row: LED + grade word, title (elided), size in figures; a trace
    line below."""

    def __init__(self, height: int, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.height = height

    def sizeHint(
        self, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex
    ) -> QSize:  # noqa: N802
        return QSize(400, self.height)

    def paint(
        self, p: QPainter, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex
    ) -> None:
        row: ConfirmRow | None = index.data(CONFIRM_ROLE)
        if row is None:
            return
        t = current()
        r = QRectF(option.rect)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(r, qcolor(t.panel))
        model = index.model()
        if index.row() < model.rowCount() - 1:
            p.fillRect(QRectF(r.left(), r.bottom() - 0.5, r.width(), 1), qcolor(t.line))
        cw = float(chip_width(row.grade_label))
        x = r.left() + 14
        draw_chip(p, QRectF(x, r.center().y() - 11, cw, 22), row.grade_label, row.grade.value)
        size_w = metrics(14.5, 600, face="figure").horizontalAdvance(row.size) + 2
        size_rect = QRectF(r.right() - 14 - size_w, r.top(), size_w, r.height())
        p.setFont(font(14.5, 600, face="figure"))
        p.setPen(qcolor(t.ink))
        p.drawText(
            size_rect, int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter), row.size
        )
        tx = x + cw + 10
        tw = int(size_rect.left() - 10 - tx)
        p.setFont(font(14))
        p.drawText(
            QRectF(tx, r.top(), max(0, tw), r.height()),
            int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
            metrics(14).elidedText(row.title, Qt.TextElideMode.ElideRight, max(0, tw)),
        )
        p.restore()


_TONE_LEDS = {"ok": "safe", "warn": "check", "bad": "risk"}


def draw_tone_chip(p: QPainter, rect: QRectF, text: str, tone: str) -> None:
    """A status (moved, not moved, OK, warning...) as LED + word in the tone's colour
    (info: a neutral LED)."""
    t = current()
    led = getattr(t, _TONE_LEDS.get(tone, "ink3"))
    draw_status(p, rect, text, th.tone_color(t, tone), led)


def tone_chip_width(text: str) -> int:
    return chip_width(text)


OUTCOME_ROLE = Qt.ItemDataRole.UserRole + 2


class OutcomeDelegate(QStyledItemDelegate):
    """A move result row: LED + outcome word, item name, reason or path."""

    HEIGHT = 58

    def sizeHint(
        self, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex
    ) -> QSize:  # noqa: N802
        return QSize(400, self.HEIGHT)

    def paint(
        self, p: QPainter, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex
    ) -> None:
        row: OutcomeRow | None = index.data(OUTCOME_ROLE)
        if row is None:
            return
        t = current()
        r = QRectF(option.rect)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(r, qcolor(t.panel))
        p.fillRect(QRectF(r.left(), r.bottom() - 0.5, r.width(), 1), qcolor(t.line))
        model = index.model()
        cw = float(model.label_width) if isinstance(model, OutcomeListModel) else 150.0
        draw_tone_chip(
            p,
            QRectF(r.left() + 16, r.center().y() - 12, tone_chip_width(row.label), 24),
            row.label,
            row.tone,
        )
        x = r.left() + 16 + cw + 12
        w = int(r.right() - 16 - x)
        p.setFont(font(14, 600))
        p.setPen(qcolor(t.ink))
        fm = metrics(14, 600)
        p.drawText(
            QRectF(x, r.top() + 8, w, 22),
            int(Qt.AlignmentFlag.AlignVCenter),
            fm.elidedText(row.title, Qt.TextElideMode.ElideRight, w),
        )
        p.setFont(font(12.5))
        p.setPen(qcolor(t.risk_text if row.tone == "bad" else t.ink3))
        sub = row.reason or row.path
        fm = metrics(12.5)
        p.drawText(
            QRectF(x, r.top() + 30, w, 20),
            int(Qt.AlignmentFlag.AlignVCenter),
            fm.elidedText(sub, Qt.TextElideMode.ElideMiddle, w),
        )
        p.restore()


class OutcomeListModel(QAbstractListModel):
    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.rows: list[OutcomeRow] = []
        self.label_width = 0

    def clear(self) -> None:
        self.beginResetModel()
        self.rows = []
        self.label_width = 0
        self.endResetModel()

    def append(self, row: OutcomeRow) -> None:
        self.label_width = max(self.label_width, tone_chip_width(row.label))
        n = len(self.rows)
        self.beginInsertRows(QModelIndex(), n, n)
        self.rows.append(row)
        self.endInsertRows()

    def rowCount(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> int:  # noqa: N802, B008
        return 0 if parent.isValid() else len(self.rows)

    def data(
        self, index: QModelIndex | QPersistentModelIndex, role: int = Qt.ItemDataRole.DisplayRole
    ) -> Any:
        if not index.isValid() or not 0 <= index.row() < len(self.rows):
            return None
        row = self.rows[index.row()]
        if role == OUTCOME_ROLE:
            return row
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.AccessibleTextRole):
            return f"{row.label}: {row.title}. {row.reason}"
        if role == Qt.ItemDataRole.ToolTipRole:
            return tip("\n".join(x for x in (row.path, row.reason, row.detail) if x))
        return None


class ToneChip(QWidget):
    """A status (``ok`` / ``warn`` / ``bad`` / ``info``): LED and word, in a column at
    least :attr:`MIN_WIDTH` wide so the names after it line up."""

    MIN_WIDTH = 64

    def __init__(self, text: str, tone: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.text, self.tone = text, tone
        self.setFixedSize(max(tone_chip_width(text), self.MIN_WIDTH), 24)
        self.setAccessibleName(text)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt override
        p = QPainter(self)
        draw_tone_chip(p, QRectF(self.rect()), self.text, self.tone)
        p.end()


def brush(color: str) -> QBrush:
    return QBrush(qcolor(color))
