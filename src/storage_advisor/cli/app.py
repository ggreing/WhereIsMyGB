"""Typer application for the ``stadv`` command (thin layer: parse, call services, render)."""

from __future__ import annotations

from typing import Annotated

import typer

from storage_advisor import __version__
from storage_advisor.cli import clean_cmd, doctor_cmd, history_cmd, report_cmd, scan_cmd

app = typer.Typer(
    name="stadv",
    help="Explain what on this PC can be safely recycled, and why. (pre-alpha)",
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_show_locals=False,
)


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"stadv {__version__}")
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


def main() -> None:
    """Console-script entry point for ``stadv``."""
    app()
