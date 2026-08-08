"""Tests for jetstan_cli.commands.batch - the `jetstan batch ...` sub-app.

`httpx.request` is mocked at the module boundary (`jetstan_cli.commands.
batch.httpx.request`) - same convention test_cli.py already uses for
`health`'s `httpx.get`. No business logic is exercised here (there is
none, by design - see the module's own docstring); these tests only
prove the CLI parses arguments correctly, calls the right endpoint, and
reports the API's response and errors faithfully.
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


def _response(status_code: int, json_body: dict | list) -> httpx.Response:
    return httpx.Response(
        status_code, json=json_body, request=httpx.Request("GET", "http://x")
    )


def test_create_batch_prints_confirmation_on_success(mocker) -> None:
    mocker.patch(
        "jetstan_cli.commands.batch.httpx.request",
        return_value=_response(201, {"batch_id": "MFG-20260807-L01", "created_at": "2026-08-07T00:00:00Z"}),
    )

    result = runner.invoke(app, ["batch", "create", "MFG-20260807-L01"])

    assert result.exit_code == 0
    assert "Created batch 'MFG-20260807-L01'" in result.output


def test_create_batch_reports_conflict_error(mocker) -> None:
    mocker.patch(
        "jetstan_cli.commands.batch.httpx.request",
        return_value=_response(409, {"detail": "Batch 'MFG-20260807-L01' already exists."}),
    )

    result = runner.invoke(app, ["batch", "create", "MFG-20260807-L01"])

    assert result.exit_code == 1
    assert "already exists" in result.output


def test_list_batches_prints_each_batch(mocker) -> None:
    mocker.patch(
        "jetstan_cli.commands.batch.httpx.request",
        return_value=_response(
            200,
            [
                {"batch_id": "MFG-20260807-L01", "created_at": "2026-08-07T00:00:00Z"},
                {"batch_id": "MFG-20260901-L02", "created_at": "2026-09-01T00:00:00Z"},
            ],
        ),
    )

    result = runner.invoke(app, ["batch", "list"])

    assert result.exit_code == 0
    assert "MFG-20260807-L01" in result.output
    assert "MFG-20260901-L02" in result.output


def test_list_batches_reports_when_none_exist(mocker) -> None:
    mocker.patch("jetstan_cli.commands.batch.httpx.request", return_value=_response(200, []))

    result = runner.invoke(app, ["batch", "list"])

    assert result.exit_code == 0
    assert "No batches yet" in result.output


def test_show_batch_prints_details(mocker) -> None:
    mocker.patch(
        "jetstan_cli.commands.batch.httpx.request",
        return_value=_response(200, {"batch_id": "MFG-20260807-L01", "created_at": "2026-08-07T00:00:00Z"}),
    )

    result = runner.invoke(app, ["batch", "show", "MFG-20260807-L01"])

    assert result.exit_code == 0
    assert "MFG-20260807-L01" in result.output


def test_show_batch_reports_not_found(mocker) -> None:
    mocker.patch(
        "jetstan_cli.commands.batch.httpx.request",
        return_value=_response(404, {"detail": "Batch 'x' does not exist."}),
    )

    result = runner.invoke(app, ["batch", "show", "x"])

    assert result.exit_code == 1
    assert "does not exist" in result.output


def test_assign_prints_transition_on_success(mocker) -> None:
    mocker.patch(
        "jetstan_cli.commands.batch.httpx.request",
        return_value=_response(
            200,
            {
                "device_serial_number": "MFG-20260807-L01-000001",
                "from_batch_id": "MFG-20260807-L01",
                "to_batch_id": "MFG-20260901-L02",
                "changed": True,
            },
        ),
    )

    result = runner.invoke(
        app, ["batch", "assign", "--device", "MFG-20260807-L01-000001", "--to", "MFG-20260901-L02"]
    )

    assert result.exit_code == 0
    assert "MFG-20260807-L01 -> MFG-20260901-L02" in result.output


def test_assign_reports_no_op_when_already_in_target_batch(mocker) -> None:
    mocker.patch(
        "jetstan_cli.commands.batch.httpx.request",
        return_value=_response(
            200,
            {
                "device_serial_number": "MFG-20260807-L01-000001",
                "from_batch_id": "MFG-20260807-L01",
                "to_batch_id": "MFG-20260807-L01",
                "changed": False,
            },
        ),
    )

    result = runner.invoke(
        app, ["batch", "assign", "--device", "MFG-20260807-L01-000001", "--to", "MFG-20260807-L01"]
    )

    assert result.exit_code == 0
    assert "already in batch" in result.output


def test_assign_reports_device_not_found(mocker) -> None:
    mocker.patch(
        "jetstan_cli.commands.batch.httpx.request",
        return_value=_response(404, {"detail": "Device 'x' does not exist."}),
    )

    result = runner.invoke(app, ["batch", "assign", "--device", "x", "--to", "MFG-20260807-L01"])

    assert result.exit_code == 1
    assert "does not exist" in result.output


def test_batch_commands_report_unreachable_control_plane(mocker) -> None:
    mocker.patch(
        "jetstan_cli.commands.batch.httpx.request", side_effect=httpx.ConnectError("refused")
    )

    result = runner.invoke(app, ["batch", "list"])

    assert result.exit_code == 1
    assert "cannot reach the Control Plane" in result.output


def test_batch_commands_fail_cleanly_when_api_url_not_configured(monkeypatch) -> None:
    monkeypatch.delenv("JETSTAN_API", raising=False)

    result = runner.invoke(app, ["batch", "list"])

    assert result.exit_code == 1
    assert "JETSTAN_API" in result.output


def test_help_lists_the_batch_subcommand() -> None:
    result = runner.invoke(app, ["--help"])

    assert result.exit_code == 0
    assert "batch" in result.output
