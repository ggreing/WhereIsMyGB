"""Painted Qt components of the GUI (docs/UI-DESIGN.md): thin, no decisions.

Everything here draws what :mod:`.presenter` computed, in the colours of the current
:class:`~.theme.Theme` (read at paint time, so a light/dark switch only needs a repaint).
Icons are the stroke shapes of :mod:`.icons`, drawn with ``QPainterPath`` (no SVG module,
no image files). Text from the file system is drawn with ``drawText`` or shown in
``PlainText`` labels: never as rich text.
"""

from __future__ import annotations

import contextlib
import html
from collections.abc import Callable, Sequence
from functools import cache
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
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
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

from storage_advisor.locales import tr

from . import theme as th
from .icons import ICONS, polylines
from .presenter import Banner, BinView, DriveCard, OutcomeRow, RowView, state_text

__all__ = [
    "BannerFrame",
    "DriveCardWidget",
    "FlowGrid",
    "GradeBin",
    "GradeChip",
    "IconLabel",
    "IconTile",
    "NavButton",
    "NavRail",
    "OutcomeDelegate",
    "RowDelegate",
    "RowList",
    "RowListModel",
    "RunBar",
    "SkeletonCard",
    "Steps",
    "UsageBar",
    "amp",
    "apply_theme",
    "current",
    "draw_icon",
    "font",
    "icon_pixmap",
    "plain",
    "qcolor",
    "tip",
]

_THEME: list[th.Theme] = [th.LIGHT]
#: Focus reasons that show a focus ring (keyboard navigation, not mouse clicks).
KEYBOARD_REASONS = (
    Qt.FocusReason.TabFocusReason,
    Qt.FocusReason.BacktabFocusReason,
    Qt.FocusReason.ShortcutFocusReason,
)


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
        (roles.Highlight, t.accent),
        (roles.HighlightedText, t.accent_ink),
        (roles.ToolTipBase, t.panel),
        (roles.ToolTipText, t.ink),
        (roles.PlaceholderText, t.ink3),
        (roles.Link, t.accent),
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


def font(px: float = 14, weight: int = 400, *, mono: bool = False, tabular: bool = False) -> QFont:
    """A font of the UI stack at ``px`` device-independent pixels."""
    f = QFont()
    f.setFamilies(list(th.MONO_FAMILIES if mono else th.FONT_FAMILIES))
    f.setPointSizeF(th.points(px))
    f.setWeight(QFont.Weight(weight))
    if tabular:
        with contextlib.suppress(AttributeError, TypeError):  # Qt < 6.7: no features
            f.setFeature(QFont.Tag("tnum"), 1)
    return f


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


def draw_icon(
    p: QPainter, name: str, rect: QRectF, color: QColor | str, stroke: float = 2.0
) -> None:
    """Stroke the 24-grid icon ``name`` into ``rect``."""
    scale = min(rect.width(), rect.height()) / 24
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.translate(rect.center().x() - 12 * scale, rect.center().y() - 12 * scale)
    p.scale(scale, scale)
    pen = QPen(qcolor(color) if isinstance(color, str) else color, stroke)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(_icon_path(name))
    p.restore()


def icon_pixmap(name: str, size: int, color: str, dpr: float = 1.0) -> QPixmap:
    pix = QPixmap(int(size * dpr), int(size * dpr))
    pix.setDevicePixelRatio(dpr)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    draw_icon(p, name, QRectF(0, 0, size, size), color)
    p.end()
    return pix


def button_icon(name: str, color: str, size: int = 16) -> QIcon:
    screen = QGuiApplication.primaryScreen()
    dpr = screen.devicePixelRatio() if screen is not None else 1.0
    return QIcon(icon_pixmap(name, size, color, dpr))


def _rounded(
    p: QPainter, rect: QRectF, radius: float, fill: str, border: str = "", width: float = 1
) -> None:
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(qcolor(fill))
    if border:
        p.setPen(QPen(qcolor(border), width))
        rect = rect.adjusted(width / 2, width / 2, -width / 2, -width / 2)
    else:
        p.setPen(Qt.PenStyle.NoPen)
    p.drawRoundedRect(rect, radius, radius)
    p.restore()


def draw_checkbox(p: QPainter, rect: QRectF, state: str, t: th.Theme) -> None:
    """``all`` (ticked), ``some`` (dash), ``none`` (empty), ``locked`` (a lock) or
    ``pick`` (an arrow: open the row and pick its items one by one; no check box)."""
    if state == "locked":
        draw_icon(p, "lock", rect.adjusted(2, 2, -2, -2), t.ink3)
        return
    if state == "pick":
        draw_icon(p, "chevron", rect.adjusted(1, 1, -1, -1), t.accent, 2.4)
        return
    if state in ("all", "some"):
        _rounded(p, rect, 5, t.accent)
        if state == "all":
            draw_icon(p, "tick", rect.adjusted(3, 3, -3, -3), t.accent_ink, 3.2)
        else:
            p.save()
            pen = QPen(qcolor(t.accent_ink), 2.2)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            y = rect.center().y()
            p.drawLine(QPointF(rect.left() + 5, y), QPointF(rect.right() - 5, y))
            p.restore()
    else:
        _rounded(p, rect, 5, t.panel, t.box, 1.5)


def draw_chip(p: QPainter, rect: QRectF, text: str, grade: str, *, icon: str | None = None) -> None:
    t = current()
    fg, bg = th.grade_colors(t, grade)
    _rounded(p, rect, rect.height() / 2, bg)
    x = rect.left() + 9
    if icon:
        draw_icon(p, icon, QRectF(x, rect.center().y() - 6.5, 13, 13), fg, 2.6)
        x += 17
    p.save()
    p.setFont(font(12, 700))
    p.setPen(qcolor(fg))
    fm = QFontMetrics(p.font())
    avail = int(rect.right() - 9 - x)
    p.drawText(
        QRectF(x, rect.top(), avail + 1, rect.height()),
        int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
        fm.elidedText(text, Qt.TextElideMode.ElideRight, avail),
    )
    p.restore()


def chip_width(text: str, *, icon: bool = True) -> int:
    return QFontMetrics(font(12, 700)).horizontalAdvance(text) + 18 + (17 if icon else 0) + 2


def grade_icon_name(grade: str) -> str:
    return {"safe": "safe", "check": "check"}.get(grade, "danger")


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


class IconTile(QWidget):
    """A rounded tile with an icon (rows, detail pane, drive cards)."""

    def __init__(self, name: str, size: int = 36, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.name = name
        self.setFixedSize(size, size)

    def set_icon(self, name: str) -> None:
        self.name = name
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt override
        t = current()
        p = QPainter(self)
        r = QRectF(self.rect())
        _rounded(p, r, r.width() / 4, t.panel2)
        inset = r.width() * 0.25
        draw_icon(p, self.name, r.adjusted(inset, inset, -inset, -inset), t.ink2)
        p.end()


class GradeChip(QWidget):
    """``[icon] 확인 필요 · 게임 (Steam)`` in the grade's colours (text plus icon: a grade
    is never shown by colour alone)."""

    def __init__(self, text: str = "", grade: str = "check", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.text, self.grade = text, grade
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)

    def set(self, text: str, grade: str) -> None:
        self.text, self.grade = text, grade
        self.setAccessibleName(text)
        self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt override
        return QSize(chip_width(self.text), 24)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt override
        return QSize(min(chip_width(self.text), 90), 24)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt override
        p = QPainter(self)
        draw_chip(p, QRectF(self.rect()), self.text, self.grade, icon=grade_icon_name(self.grade))
        p.end()


class UsageBar(QWidget):
    """A drive's used share (red when low on space)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ratio: float | None = None
        self.low = False
        self.setFixedHeight(10)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt override
        p = QPainter(self)
        draw_usage(p, QRectF(self.rect()), self.ratio, self.low)
        p.end()


def draw_usage(p: QPainter, r: QRectF, ratio: float | None, low: bool) -> None:
    t = current()
    _rounded(p, r, r.height() / 2, t.bar)
    if ratio:
        w = max(r.height(), r.width() * min(1.0, ratio))
        p.save()
        clip = QPainterPath()
        clip.addRoundedRect(r, r.height() / 2, r.height() / 2)
        p.setClipPath(clip)
        p.fillRect(
            QRectF(r.left(), r.top(), w, r.height()), qcolor(t.usage_low if low else t.accent)
        )
        p.restore()


class RunBar(QWidget):
    """The scan track: empty (waiting), animated stripes (running), full (done) or a
    short red bar (failed)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.state = "waiting"
        self.offset = 0.0
        self.setFixedHeight(8)
        self._timer = QTimer(self)
        self._timer.setInterval(40)
        self._timer.timeout.connect(self._tick)

    def set_state(self, state: str) -> None:
        self.state = state
        if state == "running":
            self._timer.start()
        else:
            self._timer.stop()
        self.update()

    def _tick(self) -> None:
        self.offset = (self.offset + 1.2) % 28
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt override
        t = current()
        p = QPainter(self)
        r = QRectF(self.rect())
        _rounded(p, r, 4, t.bar)
        clip = QPainterPath()
        clip.addRoundedRect(r, 4, 4)
        p.setClipPath(clip)
        if self.state == "running":
            p.fillRect(r, qcolor(t.accent))
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(qcolor(t.stripe))
            x = -28 + self.offset
            while x < r.width() + 28:
                stripe = QPainterPath()
                stripe.moveTo(x, r.bottom())
                stripe.lineTo(x + 14, r.bottom())
                stripe.lineTo(x + 14 + r.height(), r.top())
                stripe.lineTo(x + r.height(), r.top())
                stripe.closeSubpath()
                p.drawPath(stripe)
                x += 28
        elif self.state == "done":
            p.fillRect(r, qcolor(t.safe))
        elif self.state == "failed":
            p.fillRect(QRectF(r.left(), r.top(), r.width() * 0.08, r.height()), qcolor(t.risk))
        p.end()


class Steps(QWidget):
    """``(1) 파일 목록 읽기  (2) 규칙으로 등급 매기기`` with done / current / todo dots."""

    def __init__(self, labels: Sequence[str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.labels = list(labels)
        self.states = ["todo"] * len(self.labels)
        self.setFixedHeight(22)

    def set_states(self, states: Sequence[str]) -> None:
        self.states = list(states)
        self.update()

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt override
        fm = QFontMetrics(font(13))
        return QSize(sum(fm.horizontalAdvance(s) + 46 for s in self.labels), 22)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt override
        t = current()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        x = 0.0
        fm = QFontMetrics(font(13))
        for n, (label, state) in enumerate(zip(self.labels, self.states, strict=False), 1):
            dot = QRectF(x, 2, 18, 18)
            if state == "done":
                _rounded(p, dot, 9, t.safe)
                draw_icon(p, "tick", dot.adjusted(4, 4, -4, -4), "#FFFFFF", 3.4)
            else:
                if state == "cur":
                    _rounded(p, dot, 9, t.accent)
                    color = t.accent_ink
                else:
                    _rounded(p, dot, 9, t.panel, t.box, 1.5)
                    color = t.ink3
                p.setFont(font(11, 700))
                p.setPen(qcolor(color))
                p.drawText(dot, int(Qt.AlignmentFlag.AlignCenter), str(n))
            p.setFont(font(13, 600 if state == "cur" else 400))
            p.setPen(qcolor(t.ink if state == "cur" else t.ink2))
            w = fm.horizontalAdvance(label) + 4
            p.drawText(QRectF(x + 24, 0, w + 8, 22), int(Qt.AlignmentFlag.AlignVCenter), label)
            x += 24 + w + 20
        p.end()


class BannerFrame(QFrame):
    """An error / warning / info banner (plain text)."""

    def __init__(self, banner: Banner, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.banner = banner
        self.setObjectName("banner")
        self.setProperty("level", banner.level)
        row = QHBoxLayout(self)
        row.setContentsMargins(14, 10, 14, 10)
        row.setSpacing(10)
        tone = {"error": "risk", "warning": "check"}.get(banner.level, "accent")
        icon = IconLabel("alert" if banner.level != "info" else "info", 18, tone)
        row.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
        self.label = plain(banner.text)
        row.addWidget(self.label, 1)


# --- navigation -------------------------------------------------------------------------------


class NavButton(QAbstractButton):
    """A nav rail item: icon and label; checked = the current page."""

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
        self.setFixedHeight(40)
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
        return QSize(48 if self.compact else 220, 40)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt override
        t = current()
        p = QPainter(self)
        r = QRectF(self.rect())
        on = self.isChecked()
        if on:
            _rounded(p, r, 8, t.accent_soft)
        elif self.underMouse() and self.isEnabled():
            _rounded(p, r, 8, t.panel2)
        if self.ring and self.hasFocus():
            _rounded(p, r.adjusted(1, 1, -1, -1), 8, "rgba(0, 0, 0, 0)", t.accent, 2)
        color = t.accent if on else (t.ink2 if self.isEnabled() else t.ink3)
        if not self.isEnabled():
            p.setOpacity(0.7)
        if self.compact:
            draw_icon(
                p, self.icon_name, QRectF(r.center().x() - 9, r.center().y() - 9, 18, 18), color
            )
        else:
            draw_icon(p, self.icon_name, QRectF(12, r.center().y() - 9, 18, 18), color)
            p.setFont(font(14, 600 if on else 400))
            p.setPen(qcolor(color))
            p.drawText(r.adjusted(40, 0, -8, 0), int(Qt.AlignmentFlag.AlignVCenter), self.text())
        p.end()


class _BrandMark(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(30, 30)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt override
        t = current()
        p = QPainter(self)
        _rounded(p, QRectF(self.rect()), 8, t.accent)
        draw_icon(p, "brand", QRectF(6, 6, 18, 18), t.accent_ink)
        p.end()


class NavRail(QFrame):
    """The left rail: brand, the four pages and the trust note."""

    WIDE = 248
    NARROW = 72

    def __init__(
        self, items: Sequence[tuple[str, str, str]], trust: str, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.setObjectName("nav")
        self.setFixedWidth(self.WIDE)
        col = QVBoxLayout(self)
        col.setContentsMargins(12, 20, 12, 20)
        col.setSpacing(4)
        brand = QHBoxLayout()
        brand.setContentsMargins(10, 4, 10, 18)
        brand.setSpacing(10)
        self.mark = _BrandMark()
        self.brand_label = plain("Storage Advisor", "brand", wrap=False)
        brand.addWidget(self.mark)
        brand.addWidget(self.brand_label, 1)
        col.addLayout(brand)
        self.buttons: dict[str, NavButton] = {}
        for key, icon, text in items:
            b = NavButton(icon, text)
            self.buttons[key] = b
            col.addWidget(b)
        col.addStretch(1)
        self.trust = QFrame()
        self.trust.setObjectName("trust")
        tl = QVBoxLayout(self.trust)
        tl.setContentsMargins(12, 12, 12, 12)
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
    """A drive card (painted). A scannable card is a checkable button: a click, Space or
    Enter toggles it and assistive technology reads its checked state. A card that cannot
    be scanned is compact, not checkable and says why."""

    picked = Signal(str, bool)
    HEIGHT = 206
    COMPACT = 150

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
        self.setMinimumWidth(280)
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

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt override
        t = current()
        c = self.card
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        outer = QRectF(self.rect())
        r = outer.adjusted(3, 3, -3, -3)
        on = self.isChecked()
        if on or (self.ring and self.hasFocus()):
            _rounded(p, outer, 15, t.accent_soft)
        border = t.accent if on else (t.box if self.underMouse() and c.scannable else t.line)
        _rounded(p, r, 12, t.panel if c.scannable else t.panel2, border, 2 if on else 1.5)
        x0, y = r.left() + 20, r.top() + 20
        right = r.right() - 20
        tile = QRectF(x0, y, 40, 40)
        _rounded(p, tile, 10, t.panel2 if c.scannable else t.bar)
        draw_icon(p, "drive", tile.adjusted(9, 9, -9, -9), t.ink2)
        if c.scannable:
            box = QRectF(right - 22, y + 9, 22, 22)
            if on:
                _rounded(p, box, 6, t.accent)
                draw_icon(p, "tick", box.adjusted(4, 4, -4, -4), t.accent_ink, 3)
            else:
                _rounded(p, box, 6, t.panel, t.box, 1.5)
        text_x = x0 + 52
        text_w = int(right - 30 - text_x)
        p.setFont(font(16, 600))
        p.setPen(qcolor(t.ink if c.scannable else t.ink2))
        fm = QFontMetrics(p.font())
        p.drawText(
            QRectF(text_x, y, text_w, 22),
            int(Qt.AlignmentFlag.AlignVCenter),
            fm.elidedText(c.name, Qt.TextElideMode.ElideRight, text_w),
        )
        p.setFont(font(12.5))
        p.setPen(qcolor(t.ink3))
        fm = QFontMetrics(p.font())
        p.drawText(
            QRectF(text_x, y + 22, text_w, 18),
            int(Qt.AlignmentFlag.AlignVCenter),
            fm.elidedText(c.meta, Qt.TextElideMode.ElideRight, text_w),
        )
        y += 40 + 16
        width = right - x0
        if not c.scannable:
            draw_icon(p, "lock", QRectF(x0, y + 2, 16, 16), t.ink3)
            p.setFont(font(13))
            p.setPen(qcolor(t.ink2))
            p.drawText(
                QRectF(x0 + 24, y, width - 24, r.bottom() - 16 - y),
                int(
                    Qt.AlignmentFlag.AlignLeft
                    | Qt.AlignmentFlag.AlignTop
                    | Qt.TextFlag.TextWordWrap
                ),
                c.reason,
            )
            p.end()
            return
        big = font(24, 700, tabular=True)
        p.setFont(big)
        p.setPen(qcolor(t.ink))
        fm = QFontMetrics(big)
        free = c.free or "-"
        p.drawText(
            QRectF(x0, y, width, 32),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            free,
        )
        x = x0 + fm.horizontalAdvance(free) + 8
        p.setFont(font(14))
        p.setPen(qcolor(t.ink2))
        label = self.texts["free"]
        p.drawText(QRectF(x, y + 4, width, 28), int(Qt.AlignmentFlag.AlignVCenter), label)
        x += QFontMetrics(font(14)).horizontalAdvance(label) + 6
        if c.low:
            p.setFont(font(14, 600))
            p.setPen(qcolor(t.risk))
            p.drawText(
                QRectF(x, y + 4, width, 28),
                int(Qt.AlignmentFlag.AlignVCenter),
                "· " + self.texts["low"],
            )
        y += 32 + 12
        draw_usage(p, QRectF(x0, y, width, 10), c.ratio, c.low)
        y += 10 + 10
        p.setFont(font(12.5, tabular=True))
        p.setPen(qcolor(t.ink3))
        p.drawText(
            QRectF(x0, y, width, 18),
            int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
            c.usage,
        )
        p.drawText(
            QRectF(x0, y, width, 18),
            int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight),
            c.percent,
        )
        if c.last_scan:
            y += 22
            draw_icon(p, "history", QRectF(x0, y + 2, 14, 14), t.ink3)
            p.drawText(
                QRectF(x0 + 20, y, width - 20, 18), int(Qt.AlignmentFlag.AlignVCenter), c.last_scan
            )
        p.end()


class SkeletonCard(QWidget):
    """A placeholder card while the drives are being read."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(DriveCardWidget.HEIGHT)
        self.setMinimumWidth(280)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt override
        t = current()
        p = QPainter(self)
        r = QRectF(self.rect()).adjusted(3, 3, -3, -3)
        _rounded(p, r, 12, t.panel, t.line, 1.5)
        x0, y = r.left() + 20, r.top() + 20
        _rounded(p, QRectF(x0, y, 40, 40), 10, t.panel2)
        _rounded(p, QRectF(x0 + 52, y + 4, 140, 14), 7, t.bar)
        _rounded(p, QRectF(x0 + 52, y + 26, 90, 10), 5, t.panel2)
        _rounded(p, QRectF(x0, y + 60, 110, 22), 8, t.bar)
        _rounded(p, QRectF(x0, y + 100, r.width() - 40, 10), 5, t.bar)
        _rounded(p, QRectF(x0, y + 122, 160, 10), 5, t.panel2)
        p.end()


class FlowGrid(QWidget):
    """Cards in as many columns as fit (CSS ``repeat(auto-fill, minmax(320px, 1fr))``)."""

    def __init__(self, min_width: int = 320, gap: int = 16, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.min_width, self.gap = min_width, gap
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

    def _columns(self, width: int) -> int:
        return max(1, (width + self.gap) // (self.min_width + self.gap))

    def _row_heights(self, cols: int) -> list[int]:
        """Each row is as tall as its tallest card (cards keep their own height)."""
        heights: list[int] = []
        for start in range(0, len(self.items), cols):
            heights.append(max(w.height() for w in self.items[start : start + cols]))
        return heights

    def hasHeightForWidth(self) -> bool:  # noqa: N802 - Qt override
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802 - Qt override
        if not self.items:
            return 0
        heights = self._row_heights(self._columns(width))
        return sum(heights) + (len(heights) - 1) * self.gap

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt override
        return QSize(
            self.min_width * 2 + self.gap, self.heightForWidth(self.min_width * 2 + self.gap)
        )

    def resizeEvent(self, event: Any) -> None:  # noqa: N802 - Qt override
        super().resizeEvent(event)
        self._relayout()

    def _relayout(self) -> None:
        width = max(self.width(), self.min_width)
        cols = self._columns(width)
        w = (width - (cols - 1) * self.gap) // cols
        heights = self._row_heights(cols)
        tops = [sum(heights[:r]) + r * self.gap for r in range(len(heights))]
        for n, item in enumerate(self.items):
            row, col = divmod(n, cols)
            item.setGeometry(col * (w + self.gap), tops[row], w, item.height())
        self.setMinimumHeight(self.heightForWidth(width))


# --- results ----------------------------------------------------------------------------------


class GradeBin(QAbstractButton):
    """A grade summary that filters the list: icon and grade name, size, count, meaning."""

    HEIGHT = 126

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

    def set_view(self, view: BinView, *, checked: bool, dimmed: bool) -> None:
        self.view = view
        self.dimmed = dimmed
        self.setChecked(checked)
        self.setText(view.label)
        self.setAccessibleName(f"{view.label}: {view.size}, {view.count}. {view.meaning}")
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
        fg, bg = th.grade_colors(t, v.grade.value)
        p = QPainter(self)
        r = QRectF(self.rect())
        if self.ring and self.hasFocus():
            _rounded(p, r, 14, t.accent_soft)
        inner = r.adjusted(2, 2, -2, -2)
        if self.dimmed:
            _rounded(p, inner, 12, t.panel, t.line, 1.5)
        else:
            _rounded(p, inner, 12, bg, fg, 2.5 if self.isChecked() else 1.5)
        x, y = inner.left() + 16, inner.top() + 13
        w = inner.width() - 32
        draw_icon(p, v.icon, QRectF(x, y + 1, 18, 18), fg, 2.4)
        p.setFont(font(14, 700))
        p.setPen(qcolor(fg))
        p.drawText(QRectF(x + 26, y, w - 26, 20), int(Qt.AlignmentFlag.AlignVCenter), v.label)
        y += 24
        big = font(24, 700, tabular=True)
        p.setFont(big)
        p.setPen(qcolor(t.ink))
        p.drawText(QRectF(x, y, w, 32), int(Qt.AlignmentFlag.AlignVCenter), v.size)
        bx = x + QFontMetrics(big).horizontalAdvance(v.size) + 8
        p.setFont(font(13, 500))
        p.setPen(qcolor(t.ink3))
        p.drawText(QRectF(bx, y + 5, w, 28), int(Qt.AlignmentFlag.AlignVCenter), v.count)
        y += 34
        p.setFont(font(12.5))
        p.setPen(qcolor(t.ink2))
        p.drawText(
            QRectF(x, y, w, inner.bottom() - 8 - y),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap),
            v.meaning,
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

    def set_rows(
        self, rows: Sequence[RowView], state: Callable[[str], str], lang: str = "en"
    ) -> None:
        self.beginResetModel()
        self.rows = list(rows)
        self.state = state
        self.lang = lang
        self.max_size = max((r.size for r in self.rows), default=1) or 1
        self.endResetModel()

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
        if role == Qt.ItemDataRole.AccessibleTextRole:
            return f"{row.title}, {row.chip}, {row.size_text}, {state_text(state, self.lang)}"
        if role == Qt.ItemDataRole.DisplayRole:
            return f"{row.title}, {row.chip}, {row.size_text}"
        if role == Qt.ItemDataRole.ToolTipRole:
            return tip(f"{row.title}\n{row.description}")
        return None

    def changed(self) -> None:
        if self.rows:
            self.dataChanged.emit(self.index(0), self.index(len(self.rows) - 1))


class RowDelegate(QStyledItemDelegate):
    """Paints a results row: check box or lock, sub-category icon, title and description,
    the "grade · sub-category" chip, the size with a proportional bar."""

    HEIGHT = 70

    def sizeHint(
        self, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex
    ) -> QSize:  # noqa: N802
        return QSize(400, self.HEIGHT)

    @staticmethod
    def box_rect(rect: QRect) -> QRectF:
        return QRectF(rect.left() + 16, rect.center().y() - 10 + 0.5, 20, 20)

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
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(r, qcolor(t.accent_soft if selected else (t.panel2 if hover else t.panel)))
        p.fillRect(QRectF(r.left(), r.bottom() - 0.5, r.width(), 1), qcolor(t.line))
        ratio = row.size / max_size
        p.fillRect(
            QRectF(r.left(), r.bottom() - 3, max(2.0, r.width() * ratio), 3), qcolor(t.barfill)
        )
        draw_checkbox(p, self.box_rect(option.rect), state, t)
        tile = QRectF(r.left() + 56, r.center().y() - 18, 36, 36)
        _rounded(p, tile, 9, t.panel2)
        draw_icon(p, row.icon, tile.adjusted(9, 9, -9, -9), t.ink2)
        size_w = 96
        size_rect = QRectF(r.right() - 16 - size_w, r.top(), size_w, r.height())
        p.setFont(font(15, 700, tabular=True))
        p.setPen(qcolor(t.ink))
        p.drawText(
            size_rect,
            int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
            row.size_text,
        )
        text_x = tile.right() + 14
        tw = int(size_rect.left() - 12 - text_x)
        p.setFont(font(14.5, 600))
        p.setPen(qcolor(t.ink))
        fm = QFontMetrics(p.font())
        p.drawText(
            QRectF(text_x, r.center().y() - 25, tw, 24),
            int(Qt.AlignmentFlag.AlignVCenter),
            fm.elidedText(row.title, Qt.TextElideMode.ElideRight, tw),
        )
        cw = min(float(chip_width(row.chip)), tw * 0.72)
        chip = QRectF(text_x, r.center().y() + 2, cw, 22)
        draw_chip(p, chip, row.chip, row.grade.value, icon=grade_icon_name(row.grade.value))
        dx = chip.right() + 10
        dw = int(size_rect.left() - 12 - dx)
        if dw > 40:
            p.setFont(font(12.5))
            p.setPen(qcolor(t.ink2))
            fm = QFontMetrics(p.font())
            p.drawText(
                QRectF(dx, chip.top(), dw, chip.height()),
                int(Qt.AlignmentFlag.AlignVCenter),
                fm.elidedText(row.description, Qt.TextElideMode.ElideRight, dw),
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


_TONES = {
    "ok": ("safe", "safe_bg"),
    "warn": ("check", "check_bg"),
    "bad": ("risk", "risk_bg"),
    "info": ("accent", "accent_soft"),
}


def tone_colors(tone: str) -> tuple[str, str]:
    t = current()
    fg, bg = _TONES.get(tone, _TONES["info"])
    return getattr(t, fg), getattr(t, bg)


def draw_tone_chip(p: QPainter, rect: QRectF, text: str, tone: str) -> None:
    fg, bg = tone_colors(tone)
    _rounded(p, rect, rect.height() / 2, bg)
    icon = {"ok": "safe", "warn": "check", "bad": "danger"}.get(tone, "info")
    draw_icon(p, icon, QRectF(rect.left() + 8, rect.center().y() - 6.5, 13, 13), fg, 2.6)
    p.save()
    p.setFont(font(12, 700))
    p.setPen(qcolor(fg))
    p.drawText(rect.adjusted(26, 0, -8, 0), int(Qt.AlignmentFlag.AlignVCenter), text)
    p.restore()


def tone_chip_width(text: str) -> int:
    return QFontMetrics(font(12, 700)).horizontalAdvance(text) + 36


OUTCOME_ROLE = Qt.ItemDataRole.UserRole + 2


class OutcomeDelegate(QStyledItemDelegate):
    """A move result row: outcome chip, item name, reason, path."""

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
        fm = QFontMetrics(p.font())
        p.drawText(
            QRectF(x, r.top() + 8, w, 22),
            int(Qt.AlignmentFlag.AlignVCenter),
            fm.elidedText(row.title, Qt.TextElideMode.ElideRight, w),
        )
        p.setFont(font(12.5))
        p.setPen(qcolor(t.risk if row.tone == "bad" else t.ink2))
        sub = row.reason or row.path
        fm = QFontMetrics(p.font())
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
    """A status chip (``ok`` / ``warn`` / ``bad`` / ``info``) with an icon and text."""

    def __init__(self, text: str, tone: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.text, self.tone = text, tone
        self.setFixedSize(tone_chip_width(text), 24)
        self.setAccessibleName(text)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt override
        p = QPainter(self)
        draw_tone_chip(p, QRectF(self.rect()), self.text, self.tone)
        p.end()


def brush(color: str) -> QBrush:
    return QBrush(qcolor(color))
