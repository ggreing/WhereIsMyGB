"""The visual system of the GUI, without Qt (docs/UI-DESIGN.md).

Every colour the widgets use is a token of :class:`Theme`; :data:`LIGHT` and :data:`DARK`
carry the values of the approved mockup. :func:`stylesheet` turns a theme into the Qt
style sheet of the application (standard widgets); painted widgets (``gui.widgets``) read
the same tokens at paint time, so a live switch between light and dark (Windows setting,
``QStyleHints.colorScheme``) repaints everything from one place.

Sizes are device-independent pixels (Qt scales them for high-DPI screens). Text sizes
follow :data:`TYPE`; spacing is a 4-px grid (:data:`SPACE`).
"""

from __future__ import annotations

from dataclasses import dataclass, fields

__all__ = [
    "DARK",
    "FONT_FAMILIES",
    "LIGHT",
    "MONO_FAMILIES",
    "RADIUS",
    "SPACE",
    "THEMES",
    "TYPE",
    "Theme",
    "TONE_TEXT",
    "contrast",
    "grade_colors",
    "tone_color",
    "points",
    "scheme_name",
    "stylesheet",
]

#: UI font stack: Windows 11's variable Segoe UI, then Segoe UI, then the Korean system font.
FONT_FAMILIES: tuple[str, ...] = ("Segoe UI Variable Text", "Segoe UI", "Malgun Gothic")
#: Paths and commands.
MONO_FAMILIES: tuple[str, ...] = ("Cascadia Mono", "Consolas", "Malgun Gothic")

#: Text sizes in px: ``(size, weight)``.
TYPE: dict[str, tuple[float, int]] = {
    "display": (28, 700),  # page titles
    "title": (26, 700),  # results title
    "dialog": (21, 700),
    "heading": (18, 700),  # detail pane title
    "number": (24, 700),  # free space, bin sizes
    "big": (28, 700),  # detail size
    "stat": (22, 700),  # scan counters
    "lead": (15, 400),
    "body": (14, 400),
    "strong": (14, 600),
    "item": (14.5, 600),  # list row title
    "small": (12.5, 400),
    "label": (13, 600),  # section labels
    "chip": (12, 700),
}
#: Spacing steps in px.
SPACE: dict[str, int] = {"xs": 4, "s": 8, "m": 12, "l": 16, "xl": 20, "2xl": 24, "3xl": 32}
#: Corner radii in px.
RADIUS: dict[str, int] = {"control": 8, "card": 12, "tile": 9, "chip": 999, "dialog": 14}


@dataclass(frozen=True, slots=True)
class Theme:
    """Colour tokens (``#RRGGBB``)."""

    name: str
    bg: str
    """Page background."""
    panel: str
    """Cards, nav rail, list, dialogs."""
    panel2: str
    """Icon tiles, notes, hover."""
    ink: str
    ink2: str
    """Secondary text."""
    ink3: str
    """Tertiary text, meta."""
    line: str
    accent: str
    accent_hover: str
    accent_ink: str
    """Text on the accent colour."""
    accent_soft: str
    """Selected nav item, current row, focus halo."""
    safe: str
    safe_bg: str
    check: str
    check_bg: str
    risk: str
    risk_bg: str
    safe_text: str
    """Grade and status text (and icons) drawn straight on a surface: at least 4.5:1
    against ``panel``, ``panel2``, ``accent_soft``, ``bg`` and the grade's own ``*_bg``."""
    check_text: str
    risk_text: str
    info_text: str
    bar: str
    """Empty track of bars."""
    barfill: str
    """Proportional size bar of a row."""
    box: str
    """Unchecked check box border."""
    usage_low: str
    """Usage bar of a nearly full drive."""
    stripe: str
    """Second colour of the running scan bar."""
    scrim: str
    """``rgba(...)`` behind a modal (unused by native dialogs, kept for parity)."""
    shadow: str
    """``rgba(...)`` of card shadows."""

    def tokens(self) -> dict[str, str]:
        return {f.name: getattr(self, f.name) for f in fields(self)}


LIGHT = Theme(
    name="light",
    bg="#F2F4F7",
    panel="#FFFFFF",
    panel2="#F7F8FA",
    ink="#161A21",
    ink2="#4B5363",
    ink3="#646C7B",
    line="#E1E5EB",
    accent="#0B5CD5",
    accent_hover="#0848A8",
    accent_ink="#FFFFFF",
    accent_soft="#E6EFFD",
    safe="#0F7A43",
    safe_bg="#E2F3E9",
    check="#935200",
    check_bg="#FCEFD9",
    risk="#B3261E",
    risk_bg="#FBE6E3",
    safe_text="#0B6B3A",
    check_text="#8A4D00",
    risk_text="#B3261E",
    info_text="#0B5CD5",
    bar="#E3E7EC",
    barfill="#C7D3E6",
    box="#8F98A6",
    usage_low="#C9372C",
    stripe="#3B7EE6",
    scrim="rgba(14, 20, 30, 0.42)",
    shadow="rgba(20, 30, 50, 0.08)",
)
DARK = Theme(
    name="dark",
    bg="#14171C",
    panel="#1D2127",
    panel2="#252A31",
    ink="#EEF1F5",
    ink2="#B9C1CC",
    ink3="#9CA5B2",
    line="#323943",
    accent="#6AA5FF",
    accent_hover="#8DBAFF",
    accent_ink="#0B1220",
    accent_soft="#1C2C45",
    safe="#62D394",
    safe_bg="#163423",
    check="#F2B866",
    check_bg="#3A2B13",
    risk="#FF8E85",
    risk_bg="#3E1F1C",
    safe_text="#62D394",
    check_text="#F2B866",
    risk_text="#FF8E85",
    info_text="#6AA5FF",
    bar="#2B3139",
    barfill="#36506F",
    box="#7D8796",
    usage_low="#FF8E85",
    stripe="#4F8FEF",
    scrim="rgba(0, 0, 0, 0.55)",
    shadow="rgba(0, 0, 0, 0.35)",
)
THEMES: dict[str, Theme] = {"light": LIGHT, "dark": DARK}


def scheme_name(dark: bool | None, override: str | None = None) -> str:
    """``light`` or ``dark``: ``override`` (``WHEREISMYGB_THEME``) when valid, else the Windows
    setting (``dark`` True / False; None when unknown means light)."""
    if override is not None and override.strip().casefold() in THEMES:
        return override.strip().casefold()
    return "dark" if dark else "light"


def grade_colors(theme: Theme, grade: str) -> tuple[str, str]:
    """``(text, background)`` of a grade (``safe``, ``check``, ``danger``): the text token
    (AA on every surface) and the tint of the grade summaries."""
    if grade == "safe":
        return theme.safe_text, theme.safe_bg
    if grade == "check":
        return theme.check_text, theme.check_bg
    return theme.risk_text, theme.risk_bg


#: Status tones (move outcomes, diagnostics, history) -> text token.
TONE_TEXT = {"ok": "safe_text", "warn": "check_text", "bad": "risk_text", "info": "info_text"}


def tone_color(theme: Theme, tone: str) -> str:
    return str(getattr(theme, TONE_TEXT.get(tone, "info_text")))


def _luminance(color: str) -> float:
    value = color.lstrip("#")
    channels = [int(value[i : i + 2], 16) / 255 for i in (0, 2, 4)]
    linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(a: str, b: str) -> float:
    """WCAG 2.x contrast ratio of two ``#RRGGBB`` colours (1 to 21)."""
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def points(px: float) -> float:
    """Font size in points for ``px`` device-independent pixels (Qt's logical 96 dpi):
    point sizes keep fractional sizes such as 12.5 px, pixel sizes would round them."""
    return px * 0.75


def _px(key: str) -> str:
    return _pt(TYPE[key][0])


def _pt(px: float) -> str:
    return f"{points(px):g}pt"


def stylesheet(t: Theme) -> str:
    """The application style sheet for ``t`` (standard widgets; see module docstring).

    Widgets opt in through object names and the dynamic properties ``role`` (labels) and
    ``kind`` (buttons)."""
    family = ", ".join(f'"{f}"' for f in FONT_FAMILIES)
    mono = ", ".join(f'"{f}"' for f in MONO_FAMILIES)
    return f"""
* {{ font-family: {family}; }}
QWidget {{ color: {t.ink}; font-size: {_px("body")}; }}
QMainWindow, QDialog, QWidget#page, QWidget#content, QStackedWidget#stack {{
    background: {t.bg};
}}
QDialog#confirm, QMessageBox {{ background: {t.panel}; }}
QWidget#transparent, QScrollArea, QScrollArea > QWidget > QWidget#transparent {{
    background: transparent;
}}
QScrollArea {{ border: none; }}
QScrollArea > QWidget#qt_scrollarea_viewport, QScrollArea > QWidget {{ background: transparent; }}
QToolTip {{
    color: {t.ink}; background: {t.panel}; border: 1px solid {t.line};
    padding: 6px 8px; border-radius: 6px;
}}
QLabel {{ background: transparent; }}
QLabel[role="display"] {{ font-size: {_px("display")}; font-weight: 700; }}
QLabel[role="title"] {{ font-size: {_px("title")}; font-weight: 700; }}
QLabel[role="dialog"] {{ font-size: {_px("dialog")}; font-weight: 700; }}
QLabel[role="heading"] {{ font-size: {_px("heading")}; font-weight: 700; }}
QLabel[role="big"] {{ font-size: {_px("big")}; font-weight: 700; }}
QLabel[role="number"] {{ font-size: {_px("number")}; font-weight: 700; }}
QLabel[role="stat"] {{ font-size: {_px("stat")}; font-weight: 700; }}
QLabel[role="lead"] {{ font-size: {_px("lead")}; color: {t.ink2}; }}
QLabel[role="strong"] {{ font-weight: 600; }}
QLabel[role="name"] {{ font-size: {_pt(16)}; font-weight: 600; }}
QLabel[role="secondary"] {{ color: {t.ink2}; }}
QLabel[role="meta"] {{ color: {t.ink3}; font-size: {_px("small")}; }}
QLabel[role="small"] {{ color: {t.ink2}; font-size: {_pt(13)}; }}
QLabel[role="section"] {{ color: {t.ink3}; font-size: {_px("label")}; font-weight: 600; }}
QLabel[role="mono"] {{ color: {t.ink3}; font-family: {mono}; font-size: {_pt(12)}; }}
QLabel[role="code"] {{ color: {t.ink}; font-family: {mono}; font-size: {_pt(12.5)}; }}
QLabel[role="state"] {{ color: {t.accent}; font-size: {_pt(13)}; font-weight: 600; }}
QLabel[role="state"][tone="wait"] {{ color: {t.ink3}; font-weight: 500; }}
QLabel[role="state"][tone="done"] {{ color: {t.safe}; }}
QLabel[role="state"][tone="failed"] {{ color: {t.risk}; }}
QLabel[role="error"] {{ color: {t.risk}; }}
QLabel[role="trust"] {{ color: {t.ink2}; font-size: {_px("small")}; }}
QLabel[role="brand"] {{ font-size: {_pt(15)}; font-weight: 700; }}
QFrame#card, QFrame#panel {{
    background: {t.panel}; border: 1px solid {t.line}; border-radius: 12px;
}}
QFrame#note {{ background: {t.panel2}; border: none; border-radius: 10px; }}
QFrame#hint {{ background: {t.panel}; border: 1px solid {t.line}; border-radius: 10px; }}
QFrame#codebox {{ background: {t.panel2}; border: 1px solid {t.line}; border-radius: 8px; }}
QFrame#banner[level="error"] {{
    background: {t.risk_bg}; border: 1px solid {t.risk}; border-radius: 10px;
}}
QFrame#banner[level="warning"] {{
    background: {t.check_bg}; border: 1px solid {t.check}; border-radius: 10px;
}}
QFrame#banner[level="info"] {{
    background: {t.accent_soft}; border: 1px solid {t.line}; border-radius: 10px;
}}
QFrame#bottombar {{ background: {t.panel}; border: none; border-top: 1px solid {t.line}; }}
QFrame#divider {{ background: {t.line}; border: none; max-height: 1px; min-height: 1px; }}
QFrame#nav {{ background: {t.panel}; border: none; border-right: 1px solid {t.line}; }}
QFrame#trust {{ background: {t.panel2}; border: none; border-radius: 8px; }}
QPushButton {{
    font-size: {_px("body")}; color: {t.ink}; background: {t.panel};
    border: 1px solid {t.line}; border-radius: 8px; padding: 9px 16px;
}}
QPushButton:hover {{ background: {t.panel2}; }}
QPushButton:pressed {{ background: {t.bar}; }}
QPushButton:focus {{ border: 2px solid {t.accent}; padding: 8px 15px; }}
QPushButton:disabled {{ color: {t.ink3}; background: {t.panel2}; border-color: {t.line}; }}
QPushButton[kind="primary"] {{
    color: {t.accent_ink}; background: {t.accent}; border: 1px solid {t.accent};
    font-size: {_px("lead")}; font-weight: 600; padding: 11px 22px;
}}
QPushButton[kind="primary"]:hover {{
    background: {t.accent_hover}; border-color: {t.accent_hover};
}}
QPushButton[kind="primary"]:focus {{
    border: 2px solid {t.ink}; padding: 10px 21px;
}}
QPushButton[kind="primary"]:disabled {{
    color: {t.ink3}; background: {t.bar}; border-color: {t.bar};
}}
QPushButton[kind="link"] {{
    color: {t.accent}; background: transparent; border: none; padding: 4px 6px;
    font-size: {_pt(13)}; font-weight: 600; text-align: left;
}}
QPushButton[kind="link"]:hover {{ color: {t.accent_hover}; text-decoration: underline; }}
QPushButton[kind="link"]:focus {{ border: 1px solid {t.accent}; padding: 3px 5px; }}
QPushButton[kind="link"]:disabled {{ color: {t.ink3}; background: transparent; }}
QFrame#tabbar {{ background: transparent; border: none; border-bottom: 1px solid {t.line}; }}
QPushButton[kind="tab"] {{
    color: {t.ink2}; background: transparent; border: none; border-radius: 0px;
    border-bottom: 3px solid transparent; padding: 6px 2px 5px 2px; font-size: {_pt(14)};
    font-weight: 600;
}}
QPushButton[kind="tab"]:hover {{ color: {t.ink}; background: transparent; }}
QPushButton[kind="tab"]:checked {{
    color: {t.info_text}; border-bottom: 3px solid {t.accent};
}}
QPushButton[kind="tab"]:focus {{ background: {t.accent_soft}; border-radius: 4px; }}
QPushButton[kind="small"] {{ padding: 5px 12px; font-size: {_pt(13)}; }}
QPushButton[kind="small"]:focus {{ padding: 4px 11px; }}
QCheckBox {{ spacing: 8px; background: transparent; }}
QCheckBox::indicator {{
    width: 18px; height: 18px; border-radius: 5px;
    border: 1.5px solid {t.box}; background: {t.panel};
}}
QCheckBox::indicator:checked {{ background: {t.accent}; border-color: {t.accent}; }}
QCheckBox:focus {{ color: {t.accent}; }}
QProgressBar {{
    background: {t.bar}; border: none; border-radius: 2px; max-height: 8px; min-height: 8px;
    text-align: center; color: transparent;
}}
QProgressBar::chunk {{ background: {t.accent}; border-radius: 2px; }}
QListView, QTableWidget, QTreeWidget {{
    background: {t.panel}; border: none; outline: none;
    selection-background-color: {t.accent_soft}; selection-color: {t.ink};
}}
QTableWidget {{ gridline-color: transparent; }}
QTableWidget::item {{ padding: 8px 10px; border-bottom: 1px solid {t.line}; }}
QTableWidget::item:selected {{ background: {t.accent_soft}; color: {t.ink}; }}
QHeaderView {{ background: {t.panel}; border: none; }}
QHeaderView::section {{
    background: {t.panel}; color: {t.ink3}; border: none; border-bottom: 1px solid {t.line};
    padding: 10px; font-size: {_px("small")}; font-weight: 600;
}}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {t.line}; border-radius: 2px; min-height: 32px; }}
QScrollBar::handle:vertical:hover {{ background: {t.box}; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {t.line}; border-radius: 2px; min-width: 32px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QMenu {{
    background: {t.panel}; border: 1px solid {t.line}; border-radius: 8px; padding: 6px;
}}
QMenu::item {{ padding: 8px 16px; border-radius: 4px; color: {t.ink}; }}
QMenu::item:selected {{ background: {t.accent_soft}; color: {t.ink}; }}
QMenu::separator {{ height: 1px; background: {t.line}; margin: 4px 8px; }}
QMessageBox QLabel {{ color: {t.ink}; }}
QFrame#aistrip {{
    background: {t.panel}; border: 1px solid {t.line}; border-radius: 10px;
}}
QLabel[role="ai"] {{ color: {t.info_text}; font-size: {_pt(13)}; font-weight: 600; }}
QLineEdit, QComboBox, QDoubleSpinBox {{
    color: {t.ink}; background: {t.panel}; border: 1px solid {t.box}; border-radius: 8px;
    padding: 7px 10px; selection-background-color: {t.accent_soft}; selection-color: {t.ink};
    min-height: 20px;
}}
QLineEdit:focus, QComboBox:focus, QDoubleSpinBox:focus {{
    border: 2px solid {t.accent}; padding: 6px 9px;
}}
QLineEdit:disabled, QComboBox:disabled, QDoubleSpinBox:disabled {{
    color: {t.ink3}; background: {t.panel2}; border-color: {t.line};
}}
QComboBox::drop-down {{ border: none; width: 24px; }}
QComboBox QAbstractItemView {{
    background: {t.panel}; color: {t.ink}; border: 1px solid {t.line};
    selection-background-color: {t.accent_soft}; selection-color: {t.ink}; outline: none;
}}
QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {{ width: 18px; border: none; }}
QPlainTextEdit#payload {{
    color: {t.ink}; background: {t.panel2}; border: 1px solid {t.line}; border-radius: 8px;
    font-family: {mono}; font-size: {_pt(12)};
}}
QDialog#aidialog {{ background: {t.panel}; }}
"""
