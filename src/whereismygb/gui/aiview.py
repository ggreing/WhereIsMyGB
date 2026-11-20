"""Texts and view models of the AI parts of the GUI, without Qt (DESIGN §10.5 〔AI GUI
결정〕, docs/UI-DESIGN.md).

The settings page, the results page's AI line and the two consent dialogs show what these
functions compute. Everything is plain text (``locales.tr``; paths through
``core.text.clean``). Nothing here can change a grade or a selection: the AI only adds
display text (ADR-0001), and none of these texts is used by the move confirmation.
"""

from __future__ import annotations

import ntpath
import re
from dataclasses import dataclass

from whereismygb.core.sizes import format_size
from whereismygb.core.text import clean
from whereismygb.llm.models import SPACE_MARGIN, ModelSpec
from whereismygb.llm.pricing import ModelPrice
from whereismygb.llm.runner import RunStatus
from whereismygb.locales import MESSAGES, tr

from .aiservice import AIError, ConsentRequest, ModelStatus, model_page_url

__all__ = [
    "CloudConsentContent",
    "ModelConsentContent",
    "StripView",
    "cloud_consent",
    "cloud_model_name",
    "error_strip",
    "error_text",
    "model_consent",
    "model_lines",
    "model_name",
    "notice_strip",
    "price_text",
    "progress_strip",
    "provider_label",
    "status_strip",
]


def provider_label(provider: str, lang: str) -> str:
    return tr(lang, f"gui.ai.provider.{provider}")


def model_name(spec: ModelSpec) -> str:
    """``Qwen3.5-2B · Q4_K_M`` from the GGUF file name."""
    stem = spec.file.removesuffix(".gguf")
    head, _, quant = stem.rpartition("-")
    return f"{head} · {quant}" if head and quant.upper().startswith("Q") else stem


def cloud_model_name(model: str) -> str:
    """``claude-opus-5-5`` -> ``Claude Opus 5.5`` (other ids are shown as they are)."""
    m = re.fullmatch(r"claude-([a-z]+)-(\d+)(?:-(\d+))?", model)
    if m is None:
        return model
    version = m.group(2) + (f".{m.group(3)}" if m.group(3) else "")
    return f"Claude {m.group(1).capitalize()} {version}"


def _usd(value: float) -> str:
    return f"{value:.2f}" if value >= 0.1 or value == 0 else f"{value:.3f}".rstrip("0")


def price_text(price: ModelPrice, lang: str) -> str:
    """``Claude Opus 5.5 · 100만 토큰당 입력 $4 / 출력 $20``."""

    def num(v: float) -> str:
        return f"{v:g}" if v >= 1 else f"{v:.2f}"

    return tr(
        lang,
        "gui.ai.price",
        name=cloud_model_name(price.model),
        inp=num(price.input_per_mtok),
        out=num(price.output_per_mtok),
    )


def _drive(folder: str) -> str:
    drive = ntpath.splitdrive(folder)[0]
    return drive if drive else folder


def model_lines(status: ModelStatus, lang: str) -> tuple[str, str, str]:
    """``(name line, state line, location line)`` of the local model."""
    name = tr(lang, "gui.ai.model.name", name=model_name(status.spec))
    if status.installed:
        state = tr(lang, "gui.ai.model.installed", size=format_size(status.spec.size))
    elif status.partial:
        state = tr(lang, "gui.ai.model.partial", size=format_size(status.partial))
    else:
        state = tr(lang, "gui.ai.model.missing")
    where = tr(lang, "gui.ai.model.where", folder=clean(status.folder)) if status.folder else ""
    return name, state, where


@dataclass(frozen=True, slots=True)
class ModelConsentContent:
    window_title: str
    title: str
    lead: str
    rows: tuple[tuple[str, str], ...]
    link_label: str
    link_url: str
    problem: str
    """"" or why the download cannot work now (not enough space)."""
    confirm_label: str
    cancel_label: str


def model_consent(status: ModelStatus, lang: str) -> ModelConsentContent:
    """The consent before the model download: name, size, licence (with the model page),
    location, free space on that drive, and that it comes from huggingface.co once."""
    spec = status.spec
    free = (
        format_size(status.free_bytes)
        if status.free_bytes is not None
        else tr(lang, "gui.ai.dl.unknown")
    )
    need = spec.size - status.partial + SPACE_MARGIN
    problem = ""
    if status.free_bytes is not None and status.free_bytes < need:
        problem = tr(lang, "gui.ai.dl.not_enough", size=format_size(need))
    return ModelConsentContent(
        window_title=tr(lang, "gui.ai.dl.window"),
        title=tr(lang, "gui.ai.dl.title"),
        lead=tr(lang, "gui.ai.dl.lead"),
        rows=(
            (tr(lang, "gui.ai.dl.model"), model_name(spec)),
            (tr(lang, "gui.ai.dl.size"), format_size(spec.size)),
            (tr(lang, "gui.ai.dl.license"), spec.license),
            (tr(lang, "gui.ai.dl.where"), clean(status.folder)),
            (tr(lang, "gui.ai.dl.free", drive=_drive(clean(status.folder))), free),
        ),
        link_label=tr(lang, "gui.ai.dl.page"),
        link_url=model_page_url(spec),
        problem=problem,
        confirm_label=tr(lang, "gui.ai.dl.confirm"),
        cancel_label=tr(lang, "gui.cancel"),
    )


@dataclass(frozen=True, slots=True)
class CloudConsentContent:
    window_title: str
    title: str
    lead: str
    rows: tuple[tuple[str, str], ...]
    payload: str
    """Shown verbatim, as plain text."""
    note: str
    confirm_label: str
    cancel_label: str


def cloud_consent(req: ConsentRequest, lang: str) -> CloudConsentContent:
    """The consent before the first request to a non-bundled endpoint."""
    provider = tr(lang, f"gui.ai.consent.provider.{req.provider}")
    if req.endpoint_class == "loopback" and req.estimate_usd is None:
        cost = tr(lang, "gui.ai.consent.free")
    elif req.estimate_usd is None:
        cost = tr(lang, "gui.ai.consent.unknown_cost")
    else:
        cost = tr(
            lang,
            "gui.ai.consent.cost_value",
            cost=_usd(req.estimate_usd),
            cap=_usd(req.cost_cap_usd or 0.0),
        )
    return CloudConsentContent(
        window_title=tr(lang, "gui.ai.consent.window"),
        title=tr(lang, "gui.ai.consent.title", provider=provider),
        lead=tr(lang, "gui.ai.consent.lead"),
        rows=(
            (tr(lang, "gui.ai.consent.where"), f"{provider} · {clean(req.host)}"),
            (
                tr(lang, "gui.ai.consent.items"),
                tr(lang, "gui.ai.consent.items_value", n=req.items, requests=req.requests),
            ),
            (tr(lang, "gui.ai.consent.cost"), cost),
            *(
                ((tr(lang, "gui.ai.consent.key"), tr(lang, "gui.ai.consent.key_value")),)
                if req.sends_key
                else ()
            ),
        ),
        payload=req.payload,
        note=tr(lang, "gui.ai.consent.note"),
        confirm_label=tr(lang, "gui.ai.consent.confirm"),
        cancel_label=tr(lang, "gui.cancel"),
    )


# --- the results page's AI line ----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StripView:
    """One state of the AI line above the results list."""

    kind: str
    """``notice``, ``progress``, ``message``, ``error`` or ``hidden``."""
    text: str = ""
    detail: str = ""
    """Behind "Details" (errors only)."""
    settings: bool = False
    """Offer "Open settings"."""
    stop: bool = False
    close: bool = False


HIDDEN = StripView("hidden")


def notice_strip(count: int, size: int, lang: str) -> StripView:
    if count <= 0:
        return HIDDEN
    text = tr(lang, "gui.ai.notice", n=count, size=format_size(size))
    return StripView("notice", text, settings=True, close=True)


def progress_strip(k: int, n: int, lang: str, *, stopping: bool = False) -> StripView:
    if stopping:
        return StripView("progress", tr(lang, "gui.ai.stopping"))
    if n <= 0:
        return StripView("progress", tr(lang, "gui.ai.preparing"), stop=True)
    return StripView("progress", tr(lang, "gui.ai.progress", n=n, k=min(k, n)), stop=True)


def error_text(key: str, detail: str, lang: str) -> str:
    """The message of an :class:`AIError` key (unknown keys: the generic one)."""
    if key in MESSAGES["en"]:
        text = MESSAGES.get(lang, MESSAGES["en"]).get(key) or MESSAGES["en"][key]
        if "{detail}" in text:
            return text.format(detail=clean(detail))
        return text
    return tr(lang, "ai.status.internal")


def error_strip(exc: AIError, lang: str) -> StripView:
    """A plain line; the reason behind "Details". A missing model or key is not a
    failure of the AI but a setting: those lines offer "Open settings" instead."""
    if exc.key in ("ai.engine.missing_model", "ai.error.no_key", "ai.error.config"):
        return StripView(
            "message", error_text(exc.key, exc.detail, lang), settings=True, close=True
        )
    return StripView(
        "error",
        tr(lang, "gui.ai.failed"),
        detail=error_text(exc.key, exc.detail, lang),
        settings=True,
        close=True,
    )


def status_strip(status: RunStatus, done: int, lang: str) -> StripView:
    """The line after a run ended (``llm.runner.RunStatus``)."""
    code = status.code
    skipped = (
        " " + tr(lang, "ai.status.skipped_by_cap", n=status.skipped_by_cap)
        if status.skipped_by_cap
        else ""
    )
    if code in ("done", "no_candidates"):
        if done == 0:
            return HIDDEN
        return StripView("message", tr(lang, "gui.ai.done", n=done) + skipped, close=True)
    if code == "cancelled":
        return StripView("message", tr(lang, "gui.ai.stopped", n=done), close=True)
    if code == "error":
        detail = tr(
            lang,
            "ai.status.error",
            detail=error_text(f"ai.error.{status.error}", status.message, lang),
        )
    elif code in ("no_consent", "unknown_price", "cost_cap"):
        detail = tr(lang, f"ai.status.{code}")
    else:
        detail = tr(lang, "ai.status.internal")
    if done:
        detail = f"{detail} {tr(lang, 'gui.ai.stopped', n=done)}"
    return StripView("error", tr(lang, "gui.ai.failed"), detail=detail, settings=True, close=True)
