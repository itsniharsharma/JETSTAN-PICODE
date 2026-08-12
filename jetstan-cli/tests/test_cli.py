"""Tests for jetstan_cli.cli.

Covers the top-level ``jetstan`` command surface itself: ``--help``
(Typer's own), ``--version``, and ``health`` (plus its failure paths).
``batch``, ``deploy``, and ``release`` each have their own dedicated
test file (test_batch_cli.py, test_deploy_cli.py, test_release_cli.py).
"""

from __future__ import annotations

import httpx
import pytest
from typer.testing import CliRunner

from jetstan_cli.cli import app

runner = CliRunner()


@pytest.fixture(autouse=True)
def _api_env(monkeypatch):
    monkeypatch.setenv("JETSTAN_API", "http://127.0.0.1:8123")


def test_help_exits_cleanly_and_lists_health() -> None:
    result = runner.invoke(app, ["--help"])

    assert result.exit_code == 0
    assert "health" in result.output


def test_version_prints_something_and_exits_cleanly() -> None:
    result = runner.invoke(app, ["--version"])

    assert result.exit_code == 0
    assert result.output.strip()


def test_bare_invocation_shows_help_instead_of_erroring() -> None:
    result = runner.invoke(app, [])

    assert "Usage" in result.output


def test_health_reports_healthy_when_control_plane_responds_200(mocker) -> None:
    mocker.patch(
        "jetstan_cli.cli.httpx.get",
        return_value=httpx.Response(200, request=httpx.Request("GET", "http://x/health")),
    )

    result = runner.invoke(app, ["health"])

    assert result.exit_code == 0
    assert "Control Plane Healthy" in result.output


def test_health_reports_unreachable_on_connection_error(mocker) -> None:
    mocker.patch("jetstan_cli.cli.httpx.get", side_effect=httpx.ConnectError("refused"))

    result = runner.invoke(app, ["health"])

    assert result.exit_code == 1
    assert "Control Plane Unreachable" in result.output


def test_health_reports_unreachable_on_timeout(mocker) -> None:
    mocker.patch("jetstan_cli.cli.httpx.get", side_effect=httpx.TimeoutException("timed out"))

    result = runner.invoke(app, ["health"])

    assert result.exit_code == 1
    assert "Control Plane Unreachable" in result.output


def test_health_reports_unreachable_on_non_200_status(mocker) -> None:
    mocker.patch(
        "jetstan_cli.cli.httpx.get",
        return_value=httpx.Response(503, request=httpx.Request("GET", "http://x/health")),
    )

    result = runner.invoke(app, ["health"])

    assert result.exit_code == 1
    assert "Control Plane Unreachable" in result.output


def test_health_fails_cleanly_when_api_url_not_configured(monkeypatch) -> None:
    monkeypatch.delenv("JETSTAN_API", raising=False)

    result = runner.invoke(app, ["health"])

    assert result.exit_code == 1
    assert "JETSTAN_API" in result.output
