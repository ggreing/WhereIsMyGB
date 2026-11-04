"""Smoke tests for the ``stadv`` Typer application."""

from __future__ import annotations

import pytest
from typer.testing import CliRunner

from fixtures.doctor import fake_probes as probes
from storage_advisor import __version__
from storage_advisor.cli import doctor_cmd
from storage_advisor.cli.app import app

runner = CliRunner()


def test_version_prints_package_version() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0, result.output
    assert result.output.strip() == f"stadv {__version__}"


def test_no_args_shows_help() -> None:
    result = runner.invoke(app, [])
    assert "doctor" in result.output


def test_doctor_exits_zero_and_reports_probes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor_cmd, "probes_factory", probes)
    result = runner.invoke(app, ["doctor", "--lang", "en"])
    assert result.exit_code == 0, result.output
    for label in ("Runtime", "Operating system", "Elevation", "LongPathsEnabled"):
        assert label in result.output


def test_doctor_survives_elevation_probe_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom() -> bool:
        raise OSError("token query failed")

    monkeypatch.setattr(doctor_cmd, "probes_factory", lambda: probes(elevated=boom))
    result = runner.invoke(app, ["doctor", "--lang", "en"])
    assert result.exit_code == 0, result.output
    assert "unknown" in result.output
