"""The visual system of the GUI, without Qt (DESIGN.md, docs/UI-DESIGN.md).

The window is drawn like a motherboard's silkscreen (ADR-0015): a matte board, hairline
outlines, gold only on things you can press and three flat debug-LED colours for grades.
Every colour the widgets use is a token of :class:`Theme`; :data:`LIGHT` (white-edition
board) and :data:`DARK` (matte black board) carry the values of ``DESIGN.md``.
:func:`stylesheet` turns a theme into the Qt style sheet of the application (standard
widgets); painted widgets (``gui.widgets``) read the same tokens at paint time, so a live
switch between light and dark (Windows setting, ``QStyleHints.colorScheme``) repaints
everything from one place.

Sizes are device-independent pixels (Qt scales them for high-DPI screens). Text sizes
follow :data:`TYPE`; spacing is a 4-px grid (:data:`SPACE`).
"""

from __future__ import annotations

from dataclasses import dataclass, fields

__all__ = [
    "DARK",
    "FIGURE_FAMILIES",
    "FONT_FAMILIES",
    "LABEL_FAMILIES",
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

#: Body text: Windows 11's variable Segoe UI, then Segoe UI, then the Korean system font.
FONT_FAMILIES: tuple[str, ...] = ("Segoe UI Variable Text", "Segoe UI", "Malgun Gothic")
#: Silkscreen labels, headings and buttons: DIN lettering (Bahnschrift, semi-condensed).
LABEL_FAMILIES: tuple[str, ...] = ("Bahnschrift SemiCondensed", "Bahnschrift", "Malgun Gothic")
#: Figures (sizes, counts): Bahnschrift at normal width, tabular digits.
FIGURE_FAMILIES: tuple[str, ...] = ("Bahnschrift", "Malgun Gothic")
#: Paths, rule ids and commands.
MONO_FAMILIES: tuple[str, ...] = ("Cascadia Mono", "Consolas", "Malgun Gothic")

#: Text sizes in px: ``(size, weight)``.
TYPE: dict[str, tuple[float, int]] = {
    "display": (22, 600),  # page titles (label face)
    "title": (22, 600),  # results title (label face)
    "dialog": (20, 600),
    "heading": (18, 600),  # detail column title (label face)
    "number": (24, 600),  # figures: free space, grade sizes
    "big": (28, 600),  # detail size (figure)
    "stat": (22, 600),  # scan counters (figure)
    "lead": (14, 400),
    "body": (14, 400),
    "strong": (14, 600),
    "item": (14, 600),  # list row title
    "small": (12.5, 400),
    "label": (11.5, 600),  # silkscreen labels (label face, letter-spaced)
    "chip": (12.5, 600),  # grade / status word next to its LED
}
#: Spacing steps in px.
SPACE: dict[str, int] = {"xs": 4, "s": 8, "m": 12, "l": 16, "xl": 24, "2xl": 32}
#: Corner radii in px: footprints, tables and inputs are square; buttons and check boxes
#: are solder pads.
RADIUS: dict[str, int] = {"none": 0, "pad": 2}


@dataclass(frozen=True, slots=True)
class Theme:
    """Colour tokens (``#RRGGBB``). DESIGN.md names in brackets."""

    name: str
    bg: str
    """Page background [board]."""
    panel: str
    """Nav rail, table body, bottom bar, dialogs [zone]."""
    panel2: str
    """Hover and pressed fill [pad]."""
    ink: str
    """Text [silk]."""
    ink2: str
    """Secondary text [silk-2]."""
    ink3: str
    """Tertiary text, meta [silk-3]."""
    line: str
    """Row and zone separators [trace]."""
    rule: str
    """Footprint outlines, secondary button borders [rule]."""
    accent: str
    """Fill of pressable things: primary button, checked box, active nav pad [gold]."""
    accent_hover: str
    accent_ink: str
    """Text on gold [gold-ink]."""
    accent_soft: str
    """Selected row [gold-soft]."""
    link: str
    """Link text and keyboard focus outlines (gold, darker in light mode) [gold-text]."""
    safe: str
    """LED fills: safe, check, risk."""
    safe_bg: str
    check: str
    check_bg: str
    risk: str
    risk_bg: str
    safe_text: str
    """Grade and status text drawn straight on a surface: at least 4.5:1 against
    ``panel``, ``panel2``, ``accent_soft``, ``bg`` and the grade's own ``*_bg``."""
    check_text: str
    risk_text: str
    info_text: str
    """Neutral status text (info tone, AI labels)."""
    bar: str
    """Empty track of bars and segments."""
    barfill: str
    """Thin size bar of a table row."""
    box: str
    """Unchecked check box outline (3:1 against the surfaces)."""
    usage_low: str
    """Used segments of a nearly full drive."""
    stripe: str
    """Used segments of a drive and the moving block of the running scan bar."""
    scrim: str
    """``rgba(...)`` behind a modal (unused by native dialogs, kept for parity)."""
    shadow: str
    """``rgba(...)``: unused (the board is flat), kept for parity."""

    def tokens(self) -> dict[str, str]:
        return {f.name: getattr(self, f.name) for f in fields(self)}


LIGHT = Theme(
    name="light",
    bg="#F3F4F2",
    panel="#FBFBFA",
    panel2="#E9ECE9",
    ink="#121413",
    ink2="#3F4542",
    ink3="#5B625E",
    line="#D6DAD7",
    rule="#9AA19D",
    accent="#C9962F",
    accent_hover="#B8862A",
    accent_ink="#121413",
    accent_soft="#F1E6CC",
    link="#7A5810",
    safe="#0B6E37",
    safe_bg="#E3EFE6",
    check="#8A5800",
    check_bg="#F4EBD8",
    risk="#B42318",
    risk_bg="#F7E4E1",
    safe_text="#0B6E37",
    check_text="#8A5800",
    risk_text="#B42318",
    info_text="#3F4542",
    bar="#E2E5E2",
    barfill="#9AA19D",
    box="#737B77",
    usage_low="#B42318",
    stripe="#3F4542",
    scrim="rgba(14, 16, 15, 0.42)",
    shadow="rgba(0, 0, 0, 0)",
)
DARK = Theme(
    name="dark",
    bg="#111312",
    panel="#161918",
    panel2="#1D2120",
    ink="#E9ECEA",
    ink2="#AEB5B1",
    ink3="#8C938F",
    line="#2C312F",
    rule="#4A514D",
    accent="#D4A84B",
    accent_hover="#E2B961",
    accent_ink="#141210",
    accent_soft="#2A2518",
    link="#D4A84B",
    safe="#4CC985",
    safe_bg="#13221A",
    check="#F0AE3C",
    check_bg="#261F10",
    risk="#FF6B5E",
    risk_bg="#2B1715",
    safe_text="#4CC985",
    check_text="#F0AE3C",
    risk_text="#FF6B5E",
    info_text="#AEB5B1",
    bar="#232826",
    barfill="#5E6662",
    box="#6E7672",
    usage_low="#FF6B5E",
    stripe="#AEB5B1",
    scrim="rgba(0, 0, 0, 0.55)",
    shadow="rgba(0, 0, 0, 0)",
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
    (AA on every surface) and the grade's tint (legend hover, banners)."""
    if grade == "safe":
        return theme.safe_text, theme.safe_bg
    if grade == "check":
        return theme.check_text, theme.check_bg
    return theme.risk_text, theme.risk_bg


def led_color(theme: Theme, grade: str) -> str:
    """The flat LED fill of a grade (``safe``, ``check``, ``danger``)."""
    return {"safe": theme.safe, "check": theme.check}.get(grade, theme.risk)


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


def _families(names: tuple[str, ...]) -> str:
    return ", ".join(f'"{f}"' for f in names)


def stylesheet(t: Theme) -> str:
    """The application style sheet for ``t`` (standard widgets; see module docstring).

    Widgets opt in through object names and the dynamic properties ``role`` (labels) and
    ``kind`` (buttons). Nothing is rounded beyond a 2-px solder pad and nothing casts a
    shadow."""
    body = _families(FONT_FAMILIES)
    label = _families(LABEL_FAMILIES)
    figure = _families(FIGURE_FAMILIES)
    mono = _families(MONO_FAMILIES)
    return f"""
* {{ font-family: {body}; }}
QWidget {{ color: {t.ink}; font-size: {_px("body")}; }}
QMainWindow, QWidget#page, QWidget#content, QStackedWidget#stack {{ background: {t.bg}; }}
QDialog {{ background: {t.panel}; }}
QDialog#confirm, QDialog#aidialog {{ background: {t.panel}; border: 1px solid {t.rule}; }}
QMessageBox {{ background: {t.panel}; }}
QWidget#transparent, QScrollArea, QScrollArea > QWidget > QWidget#transparent {{
    background: transparent;
}}
QScrollArea {{ border: none; }}
QScrollArea > QWidget#qt_scrollarea_viewport, QScrollArea > QWidget {{ background: transparent; }}
QToolTip {{
    color: {t.ink}; background: {t.panel}; border: 1px solid {t.rule};
    padding: 5px 8px; border-radius: 0px;
}}
QLabel {{ background: transparent; }}
QLabel[role="display"], QLabel[role="title"] {{
    font-family: {label}; font-size: {_px("display")}; font-weight: 600;
}}
QLabel[role="dialog"] {{ font-family: {label}; font-size: {_px("dialog")}; font-weight: 600; }}
QLabel[role="heading"] {{ font-family: {label}; font-size: {_px("heading")}; font-weight: 600; }}
QLabel[role="name"] {{ font-family: {label}; font-size: {_pt(16)}; font-weight: 600; }}
QLabel[role="brand"] {{ font-family: {label}; font-size: {_pt(16)}; font-weight: 600; }}
QLabel[role="big"] {{ font-family: {figure}; font-size: {_px("big")}; font-weight: 600; }}
QLabel[role="number"] {{ font-family: {figure}; font-size: {_px("number")}; font-weight: 600; }}
QLabel[role="stat"] {{ font-family: {figure}; font-size: {_px("stat")}; font-weight: 600; }}
QLabel[role="figure"] {{ font-family: {figure}; font-size: {_pt(15)}; font-weight: 600; }}
QLabel[role="lead"] {{ font-size: {_px("lead")}; color: {t.ink2}; }}
QLabel[role="strong"] {{ font-weight: 600; }}
QLabel[role="secondary"] {{ color: {t.ink2}; }}
QLabel[role="meta"] {{ color: {t.ink3}; font-size: {_px("small")}; }}
QLabel[role="small"] {{ color: {t.ink2}; font-size: {_pt(13)}; }}
QLabel[role="section"] {{
    color: {t.ink3}; font-family: {label}; font-size: {_px("label")}; font-weight: 600;
}}
QLabel[role="mono"] {{ color: {t.ink3}; font-family: {mono}; font-size: {_pt(12)}; }}
QLabel[role="code"] {{ color: {t.ink}; font-family: {mono}; font-size: {_pt(12)}; }}
QLabel[role="state"] {{
    color: {t.ink}; font-family: {label}; font-size: {_pt(13)}; font-weight: 600;
}}
QLabel[role="state"][tone="wait"] {{ color: {t.ink3}; }}
QLabel[role="state"][tone="done"] {{ color: {t.safe_text}; }}
QLabel[role="state"][tone="failed"] {{ color: {t.risk_text}; }}
QLabel[role="error"] {{ color: {t.risk_text}; }}
QLabel[role="trust"] {{ color: {t.ink3}; font-size: {_pt(12)}; }}
QFrame#card {{ background: transparent; border: 1px solid {t.rule}; border-radius: 0px; }}
QFrame#panel {{ background: {t.panel}; border: 1px solid {t.line}; border-radius: 0px; }}
QFrame#section {{ background: transparent; border: none; border-top: 1px solid {t.line}; }}
QFrame#note {{ background: transparent; border: 1px solid {t.line}; border-radius: 0px; }}
QFrame#spec {{
    background: transparent; border: none; border-top: 1px solid {t.line};
    border-bottom: 1px solid {t.line};
}}
QFrame#codebox {{ background: {t.panel}; border: 1px solid {t.line}; border-radius: 0px; }}
QFrame#detailcol {{ background: transparent; border: none; border-left: 1px solid {t.line}; }}
QFrame#banner[level="error"] {{
    background: {t.risk_bg}; border: 1px solid {t.risk}; border-radius: 0px;
}}
QFrame#banner[level="warning"] {{
    background: {t.check_bg}; border: 1px solid {t.check}; border-radius: 0px;
}}
QFrame#banner[level="info"] {{
    background: {t.panel}; border: 1px solid {t.rule}; border-radius: 0px;
}}
QFrame#bottombar {{ background: {t.panel}; border: none; border-top: 1px solid {t.line}; }}
QFrame#divider {{ background: {t.line}; border: none; max-height: 1px; min-height: 1px; }}
QFrame#nav {{ background: {t.panel}; border: none; border-right: 1px solid {t.line}; }}
QFrame#aistrip {{
    background: transparent; border: none; border-top: 1px solid {t.line};
    border-bottom: 1px solid {t.line};
}}
QPushButton {{
    font-family: {label}; font-size: {_pt(14)}; font-weight: 600; color: {t.ink};
    background: transparent; border: 1px solid {t.rule}; border-radius: 2px; padding: 8px 16px;
}}
QPushButton:hover {{ background: {t.panel2}; border-color: {t.ink3}; }}
QPushButton:pressed {{ background: {t.bar}; }}
QPushButton:focus {{ border: 2px solid {t.link}; padding: 7px 15px; }}
QPushButton:disabled {{ color: {t.ink3}; background: transparent; border-color: {t.line}; }}
QPushButton::menu-indicator {{ subcontrol-position: right center; right: 10px; }}
QPushButton[kind="primary"] {{
    color: {t.accent_ink}; background: {t.accent}; border: 1px solid {t.accent};
    font-size: {_pt(15)}; padding: 10px 22px;
}}
QPushButton[kind="primary"]:hover {{
    background: {t.accent_hover}; border-color: {t.accent_hover};
}}
QPushButton[kind="primary"]:focus {{ border: 2px solid {t.ink}; padding: 9px 21px; }}
QPushButton[kind="primary"]:disabled {{
    color: {t.ink3}; background: {t.panel2}; border-color: {t.line};
}}
QPushButton[kind="link"] {{
    color: {t.link}; background: transparent; border: none; padding: 4px 6px;
    font-size: {_pt(13)}; text-align: left;
}}
QPushButton[kind="link"]:hover {{ text-decoration: underline; }}
QPushButton[kind="link"]:focus {{ border: 1px solid {t.link}; padding: 3px 5px; }}
QPushButton[kind="link"]:disabled {{ color: {t.ink3}; background: transparent; }}
QFrame#tabbar {{ background: transparent; border: none; border-bottom: 1px solid {t.line}; }}
QPushButton[kind="tab"] {{
    color: {t.ink2}; background: transparent; border: none; border-radius: 0px;
    border-bottom: 2px solid transparent; padding: 6px 2px 6px 2px; font-size: {_pt(14)};
}}
QPushButton[kind="tab"]:hover {{ color: {t.ink}; background: transparent; }}
QPushButton[kind="tab"]:checked {{ color: {t.ink}; border-bottom: 2px solid {t.accent}; }}
QPushButton[kind="tab"]:focus {{ background: {t.panel2}; }}
QPushButton[kind="small"] {{ padding: 5px 12px; font-size: {_pt(13)}; }}
QPushButton[kind="menu"] {{ padding-right: 34px; }}
QPushButton[kind="menu"]:focus {{ padding-right: 33px; }}
QPushButton[kind="small"]:focus {{ padding: 4px 11px; }}
QCheckBox {{ spacing: 10px; background: transparent; }}
QProgressBar {{
    background: {t.bar}; border: none; border-radius: 0px; max-height: 4px; min-height: 4px;
    text-align: center; color: transparent;
}}
QProgressBar::chunk {{ background: {t.stripe}; border-radius: 0px; }}
QListView, QTableWidget, QTreeWidget {{
    background: {t.panel}; border: none; outline: none;
    selection-background-color: {t.accent_soft}; selection-color: {t.ink};
}}
QTableWidget {{ gridline-color: transparent; }}
QTableWidget::item {{ padding: 8px 10px; border-bottom: 1px solid {t.line}; }}
QTableWidget::item:selected {{ background: {t.accent_soft}; color: {t.ink}; }}
QHeaderView {{ background: {t.panel}; border: none; }}
QHeaderView::section {{
    background: {t.panel}; color: {t.ink3}; border: none; border-bottom: 1px solid {t.rule};
    padding: 9px 10px; font-family: {label}; font-size: {_px("label")}; font-weight: 600;
}}
QScrollBar:vertical {{ background: transparent; width: 8px; margin: 0px; }}
QScrollBar::handle:vertical {{ background: {t.rule}; border-radius: 0px; min-height: 32px; }}
QScrollBar::handle:vertical:hover {{ background: {t.ink3}; }}
QScrollBar:horizontal {{ background: transparent; height: 8px; margin: 0px; }}
QScrollBar::handle:horizontal {{ background: {t.rule}; border-radius: 0px; min-width: 32px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QMenu {{
    background: {t.panel}; border: 1px solid {t.rule}; border-radius: 0px; padding: 4px;
}}
QMenu::item {{ padding: 8px 16px; border-radius: 0px; color: {t.ink}; }}
QMenu::item:selected {{ background: {t.accent_soft}; color: {t.ink}; }}
QMenu::separator {{ height: 1px; background: {t.line}; margin: 4px 8px; }}
QMessageBox QLabel {{ color: {t.ink}; }}
QLabel[role="ai"] {{ color: {t.info_text}; font-size: {_pt(13)}; font-weight: 600; }}
QLineEdit, QComboBox, QDoubleSpinBox {{
    color: {t.ink}; background: {t.panel}; border: 1px solid {t.rule}; border-radius: 0px;
    padding: 7px 10px; selection-background-color: {t.accent_soft}; selection-color: {t.ink};
    min-height: 20px;
}}
QLineEdit:focus, QComboBox:focus, QDoubleSpinBox:focus {{
    border: 2px solid {t.link}; padding: 6px 9px;
}}
QLineEdit:disabled, QComboBox:disabled, QDoubleSpinBox:disabled {{
    color: {t.ink3}; background: transparent; border-color: {t.line};
}}
QComboBox::drop-down {{ border: none; width: 24px; }}
QComboBox QAbstractItemView {{
    background: {t.panel}; color: {t.ink}; border: 1px solid {t.rule};
    selection-background-color: {t.accent_soft}; selection-color: {t.ink}; outline: none;
}}
QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {{ width: 18px; border: none; }}
QPlainTextEdit#payload {{
    color: {t.ink}; background: {t.bg}; border: 1px solid {t.line}; border-radius: 0px;
    font-family: {mono}; font-size: {_pt(12)};
}}
"""
