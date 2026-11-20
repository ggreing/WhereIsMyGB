"""Qt widgets of the AI parts of the GUI (DESIGN §10.5 〔AI GUI 결정〕, docs/UI-DESIGN.md).

* :class:`SettingsPage`: the "Settings" page with the "AI sub-categories" section (on /
  off, which AI, the local model, a Claude key, an OpenAI-compatible server, the spending
  limit). Every change is saved at once through the window's ``AIService``.
* :class:`ModelConsentDialog` / :class:`CloudConsentDialog`: the consent before the model
  download and before the first request to a non-bundled endpoint. Cancel is the default
  button of both.
* :class:`AIStrip`: the one-line AI notice / progress / error above the results list.
* :class:`ChoiceButton`: a painted radio button (a round indicator with a dot, so it never
  reads as a check box; capsule / pill shapes stay out).

All text is plain text (``PlainText`` labels, ``setPlainText``). A stored API key is
never read back: the page shows only whether one is saved. Model downloads and removals
run on the window's AI runner (daemon threads), never on the GUI thread.
"""

from __future__ import annotations

import dataclasses
import threading
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QFocusEvent, QPainter, QPaintEvent
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from whereismygb.core.sizes import format_size
from whereismygb.llm.backend import origin_of
from whereismygb.llm.settings import PROVIDERS, AISettings
from whereismygb.locales import tr

from . import widgets as wd
from .aiservice import AIError, ModelStatus
from .aiview import (
    CloudConsentContent,
    ModelConsentContent,
    StripView,
    error_text,
    model_consent,
    model_lines,
    price_text,
)

if TYPE_CHECKING:
    from .window import MainWindow

__all__ = [
    "AIStrip",
    "ChoiceButton",
    "CloudConsentDialog",
    "ModelConsentDialog",
    "SettingsPage",
]

plain = wd.plain


Margins = tuple[int, int, int, int]


def _vbox(
    widget: QWidget | None = None, margins: Margins = (0, 0, 0, 0), spacing: int = 0
) -> QVBoxLayout:
    box = QVBoxLayout(widget) if widget is not None else QVBoxLayout()
    box.setContentsMargins(*margins)
    box.setSpacing(spacing)
    return box


def _hbox(
    widget: QWidget | None = None, margins: Margins = (0, 0, 0, 0), spacing: int = 0
) -> QHBoxLayout:
    box = QHBoxLayout(widget) if widget is not None else QHBoxLayout()
    box.setContentsMargins(*margins)
    box.setSpacing(spacing)
    return box


def _button(text: str, kind: str = "", slot: Callable[[], None] | None = None) -> QPushButton:
    b = QPushButton(wd.amp(text))
    if kind:
        b.setProperty("kind", kind)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    if slot is not None:
        b.clicked.connect(lambda _=False: slot())
    return b


def _frame(name: str) -> QFrame:
    f = QFrame()
    f.setObjectName(name)
    return f


# --- a radio button without a circle ------------------------------------------------------------


class ChoiceButton(QRadioButton):
    """One choice of an exclusive list: a round indicator (a ring, filled with a dot when
    chosen) and its label. Keyboard focus draws a ring around the row; the mouse does not."""

    BOX = 18

    def __init__(self, label: str, parent: QWidget | None = None) -> None:
        super().__init__(wd.amp(label), parent)
        self.label = label
        self.ring = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(label)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setMinimumHeight(32)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt override
        return QSize(30 + wd.metrics(14, 600).horizontalAdvance(self.label) + 12, 32)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt override
        return self.sizeHint()

    def hitButton(self, pos: Any) -> bool:  # noqa: N802 - Qt override
        return bool(self.rect().contains(pos))

    def focusInEvent(self, event: QFocusEvent) -> None:  # noqa: N802 - Qt override
        self.ring = event.reason() in wd.KEYBOARD_REASONS
        super().focusInEvent(event)

    def focusOutEvent(self, event: QFocusEvent) -> None:  # noqa: N802 - Qt override
        self.ring = False
        super().focusOutEvent(event)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt override
        t = wd.current()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect())
        box = QRectF(2, r.center().y() - self.BOX / 2, self.BOX, self.BOX)
        on = self.isChecked()
        enabled = self.isEnabled()
        if self.ring and self.hasFocus():
            wd._rounded(p, r.adjusted(0.5, 0.5, -0.5, -0.5), 6, "rgba(0, 0, 0, 0)", t.accent, 2)
        half = self.BOX / 2
        if on:
            color = t.accent if enabled else t.box
            wd._rounded(p, box, half, t.panel, color, 2)
            dot = box.adjusted(5, 5, -5, -5)
            wd._rounded(p, dot, dot.width() / 2, color)
        else:
            hover = self.underMouse() and enabled
            wd._rounded(p, box, half, t.panel, t.accent if hover else t.box, 1.5)
        p.setFont(wd.font(14, 600 if on else 400))
        p.setPen(wd.qcolor(t.ink if enabled else t.ink3))
        p.drawText(
            r.adjusted(box.right() + 10, 0, -4, 0),
            int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
            self.label,
        )
        p.end()


# --- the results page's AI line -----------------------------------------------------------------


class AIStrip(QFrame):
    """The one-line AI notice, progress or error above the results list. Only its texts
    and buttons change; it is never rebuilt."""

    def __init__(
        self,
        lang: str,
        *,
        on_settings: Callable[[], None],
        on_stop: Callable[[], None],
        on_close: Callable[[], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("aistrip")
        self.lang = lang
        col = _vbox(self, (14, 8, 8, 8), 4)
        row = _hbox(spacing=10)
        self.icon = wd.IconLabel("ai", 16, "info_text")
        row.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignVCenter)
        self.label = plain("", "small")
        self.label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        row.addWidget(self.label, 1)
        self.details_button = _button(tr(lang, "gui.ai.details"), "link")
        self.details_button.setCheckable(True)
        self.settings_button = _button(tr(lang, "gui.ai.open_settings"), "link", on_settings)
        self.stop_button = _button(tr(lang, "gui.ai.stop"), "link", on_stop)
        self.close_button = _button("", "link", on_close)
        self.close_button.setIcon(wd.button_icon("close", wd.current().ink3, 14))
        self.close_button.setAccessibleName(tr(lang, "gui.ai.dismiss"))
        self.close_button.setToolTip(wd.tip(tr(lang, "gui.ai.dismiss")))
        for b in (self.details_button, self.settings_button, self.stop_button, self.close_button):
            row.addWidget(b, 0, Qt.AlignmentFlag.AlignVCenter)
        col.addLayout(row)
        self.detail = plain("", "meta")
        self.detail.setContentsMargins(26, 0, 0, 2)
        self.detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        col.addWidget(self.detail)
        self.details_button.toggled.connect(self.detail.setVisible)
        self.view = StripView("hidden")
        self.show_view(self.view)

    def show_view(self, view: StripView) -> None:
        self.view = view
        if view.kind == "hidden":
            self.hide()
            return
        self.label.setText(view.text)
        self.label.setProperty("role", "small")
        error = view.kind == "error"
        self.icon.set_icon("alert" if error else "ai", "check_text" if error else "info_text")
        self.details_button.setVisible(bool(view.detail))
        self.details_button.setChecked(False)
        self.detail.setText(view.detail)
        self.detail.hide()
        self.settings_button.setVisible(view.settings)
        self.stop_button.setVisible(view.stop)
        self.close_button.setVisible(view.close)
        self.setAccessibleName(view.text)
        self.show()

    def restyle(self) -> None:
        """Button icons carry colours: redo them after a theme switch."""
        self.close_button.setIcon(wd.button_icon("close", wd.current().ink3, 14))


# --- consent dialogs ----------------------------------------------------------------------------


def _rows_grid(rows: tuple[tuple[str, str], ...]) -> tuple[QFrame, list[QLabel]]:
    box = _frame("note")
    grid = QGridLayout(box)
    grid.setContentsMargins(16, 12, 16, 12)
    grid.setHorizontalSpacing(16)
    grid.setVerticalSpacing(6)
    values: list[QLabel] = []
    for n, (label, value) in enumerate(rows):
        grid.addWidget(plain(label, "meta", wrap=False), n, 0, Qt.AlignmentFlag.AlignTop)
        long = len(value) > 40
        # a long value (a folder path) may wrap after each backslash (display only)
        v = plain(value.replace("\\", "\\​") if long else value, "strong", wrap=long)
        v.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        values.append(v)
        grid.addWidget(v, n, 1)
    grid.setColumnStretch(1, 1)
    return box, values


def _dialog_buttons(
    dialog: QDialog, cancel_label: str, confirm_label: str
) -> tuple[QHBoxLayout, QPushButton, QPushButton]:
    buttons = _hbox(spacing=10)
    buttons.addStretch(1)
    cancel = _button(cancel_label)
    confirm = _button(confirm_label, "primary")
    buttons.addWidget(cancel)
    buttons.addWidget(confirm)
    confirm.setAutoDefault(False)
    confirm.setDefault(False)
    cancel.setAutoDefault(True)
    cancel.setDefault(True)
    confirm.clicked.connect(dialog.accept)
    cancel.clicked.connect(dialog.reject)
    cancel.setFocus()
    return buttons, cancel, confirm


def _fit(dialog: QDialog, width: int) -> None:
    """Size ``dialog`` for ``width``: wrapped labels need their height for that width,
    which a plain ``adjustSize`` does not ask for (the parts would overlap)."""
    layout = dialog.layout()
    if layout is None:
        return
    height = layout.totalHeightForWidth(width) if layout.hasHeightForWidth() else 0
    height = max(height, layout.totalSizeHint().height())
    dialog.setMinimumHeight(height)
    dialog.resize(width, height)


class ModelConsentDialog(QDialog):
    """Before the local model is downloaded (see module docstring)."""

    def __init__(
        self,
        content: ModelConsentContent,
        open_url: Callable[[str], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.content = content
        self.setObjectName("aidialog")
        self.setWindowTitle(content.window_title)
        self.setModal(True)
        self.setMinimumWidth(540)
        self.setMaximumWidth(680)
        layout = _vbox(self, (28, 28, 28, 22), 14)
        self.title = plain(content.title, "dialog")
        layout.addWidget(self.title)
        self.lead = plain(content.lead, "secondary")
        layout.addWidget(self.lead)
        grid, self.values = _rows_grid(content.rows)
        layout.addWidget(grid)
        self.page_button = _button(content.link_label, "link", lambda: open_url(content.link_url))
        self.page_button.setToolTip(wd.tip(content.link_url))
        layout.addWidget(self.page_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.problem = plain(content.problem, "error")
        self.problem.setVisible(bool(content.problem))
        layout.addWidget(self.problem)
        buttons, self.cancel_button, self.confirm_button = _dialog_buttons(
            self, content.cancel_label, content.confirm_label
        )
        self.confirm_button.setEnabled(not content.problem)
        layout.addLayout(buttons)
        self.cancel_button.setFocus()
        _fit(self, 600)


class CloudConsentDialog(QDialog):
    """Before the first request to a non-bundled endpoint: provider and host, the items,
    the worst-case cost and the exact first request (see module docstring)."""

    def __init__(self, content: CloudConsentContent, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.content = content
        self.setObjectName("aidialog")
        self.setWindowTitle(content.window_title)
        self.setModal(True)
        self.setMinimumWidth(600)
        self.setMaximumWidth(760)
        layout = _vbox(self, (28, 28, 28, 22), 14)
        self.title = plain(content.title, "dialog")
        layout.addWidget(self.title)
        grid, self.values = _rows_grid(content.rows)
        layout.addWidget(grid)
        self.lead = plain(content.lead, "secondary")
        layout.addWidget(self.lead)
        self.payload = QPlainTextEdit()
        self.payload.setObjectName("payload")
        self.payload.setReadOnly(True)
        self.payload.setPlainText(content.payload)
        self.payload.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.payload.setFixedHeight(230)
        self.payload.setTabChangesFocus(True)
        self.payload.document().setDocumentMargin(8)
        layout.addWidget(self.payload)
        self.note = plain(content.note, "meta")
        layout.addWidget(self.note)
        buttons, self.cancel_button, self.confirm_button = _dialog_buttons(
            self, content.cancel_label, content.confirm_label
        )
        layout.addLayout(buttons)
        self.cancel_button.setFocus()
        _fit(self, 700)
        self.scroll_to_items()

    def scroll_to_items(self) -> None:
        """Bring the user's own data (after the fixed system prompt) to the top of the box;
        the whole request stays there to scroll through."""
        text = self.content.payload
        at = text.find("\n\n")
        if at < 0:
            return
        cursor = self.payload.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        self.payload.setTextCursor(cursor)
        self.payload.ensureCursorVisible()
        cursor.setPosition(at + 2)
        self.payload.setTextCursor(cursor)
        self.payload.ensureCursorVisible()

    def showEvent(self, event: Any) -> None:  # noqa: N802 - Qt override
        super().showEvent(event)
        self.scroll_to_items()


# --- the settings page --------------------------------------------------------------------------


def _field_label(text: str) -> QLabel:
    label = plain(text, "strong", wrap=False)
    label.setMinimumWidth(150)
    return label


class SettingsPage(QWidget):
    """The settings page (see module docstring)."""

    def __init__(self, win: MainWindow) -> None:
        super().__init__()
        self.setObjectName("page")
        self.win = win
        lang = win.lang
        self.lang = lang
        self.settings = AISettings()
        self.status: ModelStatus | None = None
        self._loading = False
        self.downloading = False
        self._download_cancel: threading.Event | None = None
        self._download_gen = 0
        outer = _vbox(self)
        content = QWidget()
        col = _vbox(content, (48, 40, 48, 32), 20)
        head = _vbox(spacing=6)
        self.title = plain(tr(lang, "gui.settings.title"), "display")
        self.sub = plain(tr(lang, "gui.settings.subtitle"), "lead")
        head.addWidget(self.title)
        head.addWidget(self.sub)
        col.addLayout(head)

        card = _frame("card")
        card.setMaximumWidth(860)
        cc = _vbox(card, (24, 20, 24, 24), 12)
        cc.addWidget(plain(tr(lang, "gui.ai.section"), "name", wrap=False))
        self.enable = QCheckBox(wd.amp(tr(lang, "gui.ai.enable")))
        self.enable.setCursor(Qt.CursorShape.PointingHandCursor)
        self.enable.toggled.connect(self._enable_toggled)
        cc.addWidget(self.enable)
        self.enable_hint = plain(tr(lang, "gui.ai.enable_hint"), "secondary")
        self.enable_hint.setContentsMargins(26, 0, 0, 0)
        cc.addWidget(self.enable_hint)
        self.off_note = plain(tr(lang, "gui.ai.off_note"), "meta")
        self.off_note.setContentsMargins(26, 0, 0, 0)
        cc.addWidget(self.off_note)
        cc.addWidget(_frame("divider"))

        cc.addWidget(plain(tr(lang, "gui.ai.provider"), "section"))
        self.provider_group = QButtonGroup(self)
        self.provider_group.setExclusive(True)
        self.choices: dict[str, ChoiceButton] = {}
        self.provider_hints: dict[str, QLabel] = {}
        for n, provider in enumerate(PROVIDERS):
            b = ChoiceButton(tr(lang, f"gui.ai.provider.{provider}"))
            self.provider_group.addButton(b, n)
            self.choices[provider] = b
            choice = _vbox(spacing=0)
            choice.addWidget(b)
            hint = plain(tr(lang, f"gui.ai.provider_hint.{provider}"), "meta")
            hint.setContentsMargins(30, 0, 0, 2)
            self.provider_hints[provider] = hint
            choice.addWidget(hint)
            cc.addLayout(choice)
        self.provider_group.idClicked.connect(self._provider_clicked)

        cc.addWidget(_frame("divider"))
        self.local_panel = self._local_panel()
        cc.addWidget(self.local_panel)
        self.claude_panel = self._claude_panel()
        cc.addWidget(self.claude_panel)
        self.openai_panel = self._openai_panel()
        cc.addWidget(self.openai_panel)
        self.cost_panel = self._cost_panel()
        cc.addWidget(self.cost_panel)
        self.error = plain("", "error")
        self.error.hide()
        cc.addWidget(self.error)
        col.addWidget(card)
        col.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidget(content)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content.setObjectName("transparent")
        outer.addWidget(scroll)

    # -- panels --------------------------------------------------------------------------

    def _local_panel(self) -> QWidget:
        lang = self.lang
        w = QWidget()
        box = _vbox(w, spacing=6)
        box.addWidget(plain(tr(lang, "gui.ai.model.title"), "section"))
        self.model_name = plain("", "strong")
        self.model_state = plain("", "secondary")
        self.model_where = plain("", "mono")
        self.model_where.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.engine_note = plain(tr(lang, "ai.engine.missing_engine"), "meta")
        for label in (self.model_name, self.model_state, self.model_where, self.engine_note):
            box.addWidget(label)
        buttons = _hbox(margins=(0, 6, 0, 0), spacing=8)
        self.download_button = _button(
            tr(lang, "gui.ai.model.download"), "small", self.ask_download
        )
        self.download_button.setIcon(wd.button_icon("download", wd.current().ink2, 14))
        self.remove_button = _button("", "small", self.remove_model)
        self.move_button = _button(tr(lang, "gui.ai.model.move"), "small", self.move_model)
        self.move_hint = plain(tr(lang, "gui.ai.model.move_first"), "meta")
        self.move_hint.hide()
        self.move_button.setIcon(wd.button_icon("folder", wd.current().ink2, 14))
        for b in (self.download_button, self.remove_button, self.move_button):
            buttons.addWidget(b)
        buttons.addStretch(1)
        box.addLayout(buttons)
        box.addWidget(self.move_hint)
        progress = _hbox(margins=(0, 4, 0, 0), spacing=12)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 1000)
        self.progress_bar.setTextVisible(False)
        self.progress_label = plain("", "meta", wrap=False)
        self.cancel_download_button = _button(tr(lang, "gui.cancel"), "small", self.cancel_download)
        progress.addWidget(self.progress_bar, 1)
        progress.addWidget(self.progress_label)
        progress.addWidget(self.cancel_download_button)
        self.progress_row = QWidget()
        self.progress_row.setLayout(progress)
        self.progress_row.hide()
        box.addWidget(self.progress_row)
        self.model_message = plain("", "meta")
        self.model_message.hide()
        box.addWidget(self.model_message)
        return w

    def _key_row(self, provider: str, label_key: str) -> tuple[QGridLayout, QLineEdit, QLabel]:
        lang = self.lang
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(4)
        grid.addWidget(_field_label(tr(lang, label_key)), 0, 0)
        field = QLineEdit()
        field.setEchoMode(QLineEdit.EchoMode.Password)
        field.setPlaceholderText(tr(lang, "gui.ai.key.placeholder"))
        field.setClearButtonEnabled(False)
        field.setAccessibleName(tr(lang, label_key))
        field.returnPressed.connect(lambda: self.save_key(provider))
        row = _hbox(spacing=8)
        row.addWidget(field, 1)
        row.addWidget(
            _button(tr(lang, "gui.ai.key.save"), "small", lambda: self.save_key(provider))
        )
        row.addWidget(
            _button(tr(lang, "gui.ai.key.delete"), "small", lambda: self.delete_key(provider))
        )
        grid.addLayout(row, 0, 1)
        status = plain("", "meta")
        grid.addWidget(status, 1, 1)
        grid.setColumnStretch(1, 1)
        return grid, field, status

    def _claude_panel(self) -> QWidget:
        lang = self.lang
        w = QWidget()
        box = _vbox(w, spacing=10)
        grid, self.claude_key, self.claude_key_status = self._key_row("anthropic", "gui.ai.key")
        box.addLayout(grid)
        model = _hbox(spacing=12)
        model.addWidget(_field_label(tr(lang, "gui.ai.model_pick")))
        self.claude_model = QComboBox()
        self.claude_model.setAccessibleName(tr(lang, "gui.ai.model_pick"))
        self.claude_model.activated.connect(lambda _i: self._claude_model_chosen())
        model.addWidget(self.claude_model, 1)
        box.addLayout(model)
        self.sdk_note = plain(tr(lang, "gui.ai.sdk_missing"), "error")
        box.addWidget(self.sdk_note)
        self.claude_note = plain(tr(lang, "gui.ai.masked"), "meta")
        box.addWidget(self.claude_note)
        return w

    def _openai_panel(self) -> QWidget:
        lang = self.lang
        w = QWidget()
        box = _vbox(w, spacing=10)
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(10)
        grid.addWidget(_field_label(tr(lang, "gui.ai.url")), 0, 0)
        self.base_url = QLineEdit()
        self.base_url.setPlaceholderText(tr(lang, "gui.ai.url.placeholder"))
        self.base_url.setAccessibleName(tr(lang, "gui.ai.url"))
        self.base_url.editingFinished.connect(self._openai_edited)
        grid.addWidget(self.base_url, 0, 1)
        grid.addWidget(_field_label(tr(lang, "gui.ai.model_name")), 1, 0)
        self.model_field = QLineEdit()
        self.model_field.setAccessibleName(tr(lang, "gui.ai.model_name"))
        self.model_field.editingFinished.connect(self._openai_edited)
        grid.addWidget(self.model_field, 1, 1)
        grid.setColumnStretch(1, 1)
        box.addLayout(grid)
        key, self.openai_key, self.openai_key_status = self._key_row(
            "openai_compat", "gui.ai.key_optional"
        )
        box.addLayout(key)
        box.addWidget(plain(tr(lang, "gui.ai.remote_note"), "meta"))
        return w

    def _cost_panel(self) -> QWidget:
        lang = self.lang
        w = QWidget()
        box = _vbox(w, spacing=4)
        row = _hbox(spacing=12)
        row.addWidget(_field_label(tr(lang, "gui.ai.cap")))
        self.cost_cap = QDoubleSpinBox()
        self.cost_cap.setPrefix("$")
        self.cost_cap.setDecimals(2)
        self.cost_cap.setRange(0.01, 1000.0)
        self.cost_cap.setSingleStep(0.5)
        self.cost_cap.setAccessibleName(tr(lang, "gui.ai.cap"))
        self.cost_cap.setMinimumWidth(120)
        self.cost_cap.editingFinished.connect(self._cap_edited)
        row.addWidget(self.cost_cap)
        row.addStretch(1)
        box.addLayout(row)
        hint = plain(tr(lang, "gui.ai.cap_hint"), "meta")
        hint.setContentsMargins(162, 0, 0, 0)
        box.addWidget(hint)
        return w

    def restyle(self) -> None:
        """Button icons carry colours: redo them after a theme switch."""
        self.download_button.setIcon(wd.button_icon("download", wd.current().ink2, 14))
        self.move_button.setIcon(wd.button_icon("folder", wd.current().ink2, 14))

    # -- state ---------------------------------------------------------------------------

    @property
    def service(self) -> Any:
        return self.win.ai_service

    def refresh(self) -> None:
        """Read the settings, the key states and the model status again (all local and
        quick) and show them."""
        lang = self.lang
        service = self.service
        self._loading = True
        try:
            s = service.settings()
            self.settings = s
            self.enable.setChecked(s.enabled)
            self.choices[s.provider].setChecked(True)
            self.off_note.setVisible(not s.enabled)
            self.local_panel.setVisible(s.provider == "bundled")
            self.claude_panel.setVisible(s.provider == "anthropic")
            self.openai_panel.setVisible(s.provider == "openai_compat")
            self.cost_panel.setVisible(s.provider != "bundled")
            self.cost_cap.setValue(s.cost_cap_usd)
            if s.provider == "bundled":
                self._show_model(service.model_status(s))
            elif s.provider == "anthropic":
                self._fill_claude(s)
            else:
                self.base_url.setText(s.base_url or "")
                self.model_field.setText(s.model or "")
            origin = origin_of(s.base_url or "")
            self.openai_key.setEnabled(bool(origin))
            for provider, status, where in (
                ("anthropic", self.claude_key_status, None),
                ("openai_compat", self.openai_key_status, origin),
            ):
                if provider == "openai_compat" and not origin:
                    status.setText(tr(lang, "gui.ai.key.url_first"))
                    status.setProperty("role", "meta")
                    status.style().polish(status)
                    continue
                saved = service.has_key(provider, where)
                status.setText(tr(lang, "gui.ai.key.saved" if saved else "gui.ai.key.none"))
                status.setProperty("role", "ai" if saved else "meta")
                status.style().polish(status)
        finally:
            self._loading = False

    def _fill_claude(self, s: AISettings) -> None:
        lang = self.lang
        table = self.service.price_table()
        models = sorted(
            table.selectable("anthropic"),
            key=lambda m: (-table.models[m].output_per_mtok, m),
        )
        current = s.model if s.model in models else (table.default_model or models[0])
        self.claude_model.clear()
        for m in models:
            self.claude_model.addItem(price_text(table.models[m], lang), m)
        self.claude_model.setCurrentIndex(max(0, models.index(current) if current in models else 0))
        sdk = self.service.sdk_available()
        self.sdk_note.setVisible(not sdk)

    def _show_model(self, status: ModelStatus) -> None:
        lang = self.lang
        self.status = status
        name, state, where = model_lines(status, lang)
        self.model_name.setText(name)
        self.model_state.setText(state)
        self.model_where.setText(where)
        self.model_where.setVisible(bool(where))
        self.engine_note.setVisible(not status.engine_found)
        busy = self.downloading
        self.download_button.setText(
            wd.amp(tr(lang, "gui.ai.model.resume" if status.partial else "gui.ai.model.download"))
        )
        self.download_button.setVisible(not status.installed)
        self.download_button.setEnabled(not busy)
        self.remove_button.setText(
            wd.amp(tr(lang, "gui.ai.model.remove", size=format_size(status.on_disk)))
        )
        self.remove_button.setVisible(status.on_disk > 0 and not busy)
        # Moving the folder would strand a model already there: delete it first.
        holds = status.installed or status.on_disk > 0
        self.move_button.setEnabled(not busy and not holds)
        self.move_button.setToolTip(wd.tip(tr(lang, "gui.ai.model.move_first")) if holds else "")
        self.move_hint.setVisible(holds and not busy)
        if status.folder_error:
            self._model_error(error_text(status.folder_error, "", lang))

    def _model_error(self, text: str) -> None:
        self.model_message.setText(text)
        self.model_message.setProperty("role", "error")
        self.model_message.style().polish(self.model_message)
        self.model_message.show()

    def _model_info(self, text: str) -> None:
        self.model_message.setText(text)
        self.model_message.setProperty("role", "meta")
        self.model_message.style().polish(self.model_message)
        self.model_message.show()

    def _save(self, **changes: Any) -> bool:
        s = dataclasses.replace(self.settings, **changes)
        if s == self.settings:
            return True
        try:
            self.service.save_settings(s)
        except AIError as exc:
            self.error.setText(error_text(exc.key, exc.detail, self.lang))
            self.error.show()
            return False
        self.error.hide()
        self.settings = s
        self.win.ai.invalidate()
        return True

    # -- reactions -----------------------------------------------------------------------

    def _enable_toggled(self, on: bool) -> None:
        if self._loading:
            return
        if self._save(enabled=on):
            self.off_note.setVisible(not on)
            if not on:
                self.win.ai.stop()
        else:
            self._loading = True
            self.enable.setChecked(self.settings.enabled)
            self._loading = False

    def _provider_clicked(self, n: int) -> None:
        if self._loading:
            return
        provider = PROVIDERS[n]
        if provider == self.settings.provider:
            return
        table = self.service.price_table()
        model = self.settings.model
        in_table = model is not None and table.get(model) is not None
        claude = model is not None and in_table and table.models[model].provider == "anthropic"
        if provider == "anthropic" and not claude or provider == "openai_compat" and in_table:
            model = None
        self._save(provider=provider, model=model)
        self.refresh()

    def _claude_model_chosen(self) -> None:
        model = self.claude_model.currentData()
        if isinstance(model, str):
            self._save(model=model)

    def _openai_edited(self) -> None:
        if self._loading:
            return
        url = self.base_url.text().strip() or None
        model = self.model_field.text().strip() or None
        if self._save(base_url=url, model=model):
            self.refresh()  # a key belongs to one server address: show this one's

    def _cap_edited(self) -> None:
        if self._loading:
            return
        value = round(float(self.cost_cap.value()), 2)
        if abs(value - self.settings.cost_cap_usd) >= 0.005:
            self._save(cost_cap_usd=value, cost_cap_explicit=True)

    def save_key(self, provider: str) -> None:
        field = self.claude_key if provider == "anthropic" else self.openai_key
        status = self.claude_key_status if provider == "anthropic" else self.openai_key_status
        text = field.text()
        field.clear()  # the key never stays in the widget
        if not text.strip():
            return
        origin = self._key_origin(provider)
        if provider == "openai_compat" and not origin:
            return
        try:
            self.service.set_key(provider, text, origin)
        except ValueError:
            status.setText(tr(self.lang, "gui.ai.key.bad"))
            status.setProperty("role", "error")
            status.style().polish(status)
            return
        except AIError as exc:
            status.setText(error_text(exc.key, exc.detail, self.lang))
            status.setProperty("role", "error")
            status.style().polish(status)
            return
        self.win.ai.invalidate()
        self.refresh()

    def _key_origin(self, provider: str) -> str | None:
        """The server address an ``openai_compat`` key belongs to (None for Claude)."""
        if provider != "openai_compat":
            return None
        return origin_of(self.settings.base_url or "") or None

    def delete_key(self, provider: str) -> None:
        origin = self._key_origin(provider)
        if provider == "openai_compat" and not origin:
            return
        try:
            self.service.delete_key(provider, origin)
        except AIError as exc:
            status = self.claude_key_status if provider == "anthropic" else self.openai_key_status
            status.setText(error_text(exc.key, exc.detail, self.lang))
            return
        self.win.ai.invalidate()
        self.refresh()

    # -- the model -----------------------------------------------------------------------

    def ask_download(self) -> None:
        if self.downloading:
            return
        status = self.service.model_status(self.settings)
        self._show_model(status)
        if status.installed:
            return
        if not self.win.ask_model_download(model_consent(status, self.lang)):
            return
        self.start_download()

    def start_download(self) -> None:
        cancel = threading.Event()
        self._download_cancel = cancel
        self._download_gen += 1
        gen = self._download_gen
        self.downloading = True
        self.model_message.hide()
        self.progress_bar.setValue(0)
        self.progress_label.setText("")
        self.progress_row.show()
        self.cancel_download_button.setEnabled(True)
        self.download_button.setEnabled(False)
        self.remove_button.hide()
        self.move_button.setEnabled(False)
        service = self.service
        last = [-1]

        def task(progress: Callable[[object], None]) -> None:
            def step(have: int, total: int) -> None:
                permille = have * 1000 // max(total, 1)
                if permille != last[0]:  # at most 1,000 updates, whatever the chunk size
                    last[0] = permille
                    progress((have, total))

            service.download_model(step, cancel)

        self.win.ai_runner.run(
            task,
            done=lambda _r: self._download_done(gen, None),
            failed=lambda exc: self._download_done(gen, exc),
            progress=lambda value: self._download_progress(gen, value),
        )

    def _download_progress(self, gen: int, value: object) -> None:
        if gen != self._download_gen or not isinstance(value, tuple):
            return
        have, total = value
        self.progress_bar.setValue(int(have * 1000 // max(int(total), 1)))
        self.progress_label.setText(
            tr(self.lang, "gui.ai.model.progress", done=format_size(have), total=format_size(total))
        )

    def _download_done(self, gen: int, exc: BaseException | None) -> None:
        if gen != self._download_gen or self.win.closing:
            return
        self.downloading = False
        self._download_cancel = None
        self.progress_row.hide()
        self._show_model(self.service.model_status(self.settings))
        if exc is None:
            self._model_info(tr(self.lang, "gui.ai.model.done"))
            self.win.ai.invalidate()
        elif isinstance(exc, AIError):
            self._model_error(error_text(exc.key, exc.detail, self.lang))
        else:
            self._model_error(error_text("ai.model.io", "", self.lang))

    def cancel_download(self) -> None:
        if self._download_cancel is not None:
            self._download_cancel.set()
            self.cancel_download_button.setEnabled(False)

    def remove_model(self) -> None:
        if self.downloading:
            return
        self.remove_button.setEnabled(False)
        service = self.service

        def done(freed: object) -> None:
            self.remove_button.setEnabled(True)
            if self.win.closing:
                return
            self._show_model(service.model_status(self.settings))
            self._model_info(
                tr(self.lang, "gui.ai.model.removed", size=format_size(int(freed or 0)))  # type: ignore[call-overload]
            )
            self.win.ai.invalidate()

        def failed(exc: BaseException) -> None:
            self.remove_button.setEnabled(True)
            if isinstance(exc, AIError):
                self._model_error(error_text(exc.key, exc.detail, self.lang))
            else:
                self._model_error(error_text("ai.model.io", "", self.lang))

        self.win.ai_runner.run(lambda _p: service.remove_model(), done=done, failed=failed)

    def move_model(self) -> None:
        status = self.status
        if self.downloading or (status is not None and (status.installed or status.on_disk)):
            return  # never strand a model: delete it before choosing another place
        folder = self.win.pick_folder(tr(self.lang, "gui.ai.model.move_title"))
        if not folder:
            return
        problem = self.service.check_model_folder(folder)
        if problem is not None:
            self._model_error(error_text(problem, "", self.lang))
            return
        if self._save(model_dir=folder):
            self._show_model(self.service.model_status(self.settings))
            self._model_info(tr(self.lang, "gui.ai.model.moved"))
