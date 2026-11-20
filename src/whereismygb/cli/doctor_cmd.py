"""``whereismygb doctor [--export PATH] [--volume X:] [--json] [--plain] [--lang L]``
(DESIGN §10.1).

Prints the read-only checks of ``doctor.checks`` grouped by section, each with a text
status (OK / WARN / FAIL / INFO), a value and a hint. ``--export PATH`` also writes the
masked diagnostics bundle (``doctor.export``) to a ``.json`` or ``.zip`` file. ``--volume``
limits the Recycle Bin checks to the named drives (default: the system drive and the
drives of scanned roots; other drives are never enumerated).

Exit status: 0 when no check FAILs, 1 when one does; 2 for an unusable ``--export`` name,
3 when the ``--export`` location is refused.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Annotated

import typer
from rich.console import Console
from rich.text import Text

from whereismygb.cli._text import clean as _clean
from whereismygb.cli.report_cmd import _ensure_utf8_stdout
from whereismygb.core.appdirs import resolve_dirs
from whereismygb.core.errors import ExitCode, WhereIsMyGBError
from whereismygb.doctor import export
from whereismygb.doctor.checks import (
    SECTIONS,
    STATUS_LABELS,
    DoctorProbes,
    DoctorReport,
    doctor_json,
    normalize_volume,
    run_doctor,
)
from whereismygb.locales import detect_lang, tr

__all__ = ["probes_factory", "register"]

#: Builds the system probes (tests replace it with fakes).
probes_factory: Callable[[], DoctorProbes] = DoctorProbes


def _print(console: Console, report: DoctorReport, lang: str, plain: bool) -> None:
    for section in SECTIONS:
        checks = [c for c in report.checks if c.section == section]
        if not checks:
            continue
        console.print(Text(tr(lang, f"doctor_section.{section}"), style="" if plain else "bold"))
        for c in checks:
            line = f"  {STATUS_LABELS[c.status]:<4}  {c.title}: {c.value}"
            console.print(Text(_clean(line)))
            if c.hint:
                console.print(Text(_clean(f"        -> {c.hint}")))
        console.print()
    counts = report.counts()
    console.print(
        tr(
            lang,
            "doctor_summary",
            ok=counts["ok"],
            warn=counts["warn"],
            fail=counts["fail"],
            info=counts["info"],
        )
    )


def doctor(
    export_path: Annotated[
        str | None,
        typer.Option(
            "--export",
            help="Write a masked diagnostics bundle (.json or .zip) to this file.",
            show_default=False,
            metavar="PATH",
        ),
    ] = None,
    volume: Annotated[
        list[str] | None,
        typer.Option(
            "--volume",
            help="Check the Recycle Bin of these drives only (e.g. C:). Default: the system "
            "drive and the drives of scanned folders.",
            show_default=False,
        ),
    ] = None,
    lang: Annotated[
        str | None, typer.Option("--lang", help="en or ko.", show_default=False)
    ] = None,
    plain: Annotated[bool, typer.Option("--plain", help="No styling.")] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Print the checks as JSON.")] = False,
) -> None:
    """Check this PC and whereismygb's own setup (read-only). Exit 1 when a check fails."""
    _ensure_utf8_stdout()
    try:
        language = detect_lang(lang)
        volumes = [normalize_volume(v) for v in (volume or [])]
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from None
    console = Console(no_color=plain, highlight=False)
    target = None
    if export_path is not None:
        try:
            target = export.check_export_target(export_path)
        except WhereIsMyGBError as exc:
            console.print(Text(f"error: {_clean(exc.message)}"))
            raise typer.Exit(int(exc.exit_code)) from None
    report = run_doctor(probes_factory(), lang=language, volumes=volumes)
    doc = doctor_json(report, lang=language)
    if as_json:
        typer.echo(json.dumps(doc, ensure_ascii=False, indent=2))
    else:
        _print(console, report, language, plain)
    if target is not None:
        try:
            dirs = resolve_dirs()
        except WhereIsMyGBError:
            dirs = None
        try:
            bundle = export.build_bundle(doc, dirs, export.masker_for_system())
            export.write_bundle(target, bundle)
        except OSError as exc:
            console.print(Text(f"error: cannot write {_clean(str(target))}: {exc}"))
            raise typer.Exit(int(ExitCode.ERROR)) from None
        if not as_json:
            console.print(Text(tr(language, "doctor_exported", path=_clean(str(target)))))
    if report.failed:
        raise typer.Exit(int(ExitCode.ERROR))


def register(app: typer.Typer) -> None:
    """Attach the ``doctor`` command to ``app``."""
    app.command("doctor")(doctor)
