"""Typer application for the ``stadv`` command (thin layer: parse, call services, render)."""

from __future__ import annotations

import platform
import sys
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from storage_advisor import __version__
from storage_advisor.cli import clean_cmd, history_cmd, report_cmd, scan_cmd
from storage_advisor.platform import win_env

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


def _fmt_flag(value: bool | None) -> str:
    if value is None:
        return "unknown / not applicable"
    return "yes" if value else "no"


@app.command()
def doctor() -> None:
    """Show environment diagnostics (placeholder: more checks will follow)."""
    try:
        elevated: bool | None = win_env.is_elevated()
    except OSError:
        elevated = None

    table = Table(show_header=False, box=None, pad_edge=False)
    table.add_column("check", style="bold")
    table.add_column("value")
    table.add_row("stadv", __version__)
    table.add_row("Python", sys.version.split()[0])
    table.add_row("Platform", platform.platform())
    table.add_row("Elevated (admin)", _fmt_flag(elevated))
    table.add_row("LongPathsEnabled", _fmt_flag(win_env.long_paths_enabled()))
    Console().print(table)


# Each command module owns its own file so commands can be developed independently.
scan_cmd.register(app)
report_cmd.register(app)
clean_cmd.register(app)
history_cmd.register(app)


def main() -> None:
    """Console-script entry point for ``stadv``."""
    app()
