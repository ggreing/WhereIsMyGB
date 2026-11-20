"""Typer application for the ``whereismygb`` command (thin layer: parse, call services, render)."""

from __future__ import annotations

import sys
from typing import Annotated

import typer

from whereismygb import __version__
from whereismygb.cli import clean_cmd, doctor_cmd, history_cmd, report_cmd, scan_cmd
from whereismygb.locales import detect_lang, tr

app = typer.Typer(
    name="whereismygb",
    help="Explain what on this PC can be safely recycled, and why. (pre-alpha)",
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_show_locals=False,
)


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"whereismygb {__version__}")
        raise typer.Exit


@app.callback()
def _root(
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            callback=_version_callback,
            is_eager=True,
            help="Show the version and exit.",
        ),
    ] = False,
) -> None:
    """Explain what on this PC can be safely recycled, and why. (pre-alpha)"""


# Each command module owns its own file so commands can be developed independently.
scan_cmd.register(app)
report_cmd.register(app)
clean_cmd.register(app)
history_cmd.register(app)
doctor_cmd.register(app)


@app.command("gui")
def _gui(
    lang: Annotated[
        str | None, typer.Option("--lang", help="en or ko.", show_default=False)
    ] = None,
) -> None:
    """Open the desktop window (needs the gui extra: pip install "whereismygb[gui]")."""
    # Imported here: the CLI itself never imports Qt (gui.app imports it only when run).
    # The console exe does not bundle the GUI at all: say which program to use instead.
    try:
        from whereismygb.gui.app import main as gui_main
    except ImportError:
        try:
            language = detect_lang(lang)
        except ValueError:
            language = detect_lang()
        frozen = bool(getattr(sys, "frozen", False))
        key = "gui_unavailable.frozen" if frozen else "gui_unavailable.install"
        typer.echo(tr(language, key), err=True)
        raise typer.Exit(1) from None

    code = gui_main(["--lang", lang] if lang is not None else [])
    if code:
        raise typer.Exit(code)


def main() -> None:
    """Console-script entry point for ``whereismygb``."""
    app()
