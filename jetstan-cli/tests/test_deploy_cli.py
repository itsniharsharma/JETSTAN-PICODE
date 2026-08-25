"""Tests for jetstan_cli.commands.deploy - the `jetstan deploy` command.

`httpx.request` is mocked at the `api_client` module boundary - `deploy`
routes every call through `jetstan_cli.api_client.request` (see that
module's docstring), the same shared plumbing `batch` uses, so this
mocks the same boundary `test_batch_cli.py` already does. No business
logic is exercised here (there is none, by design) - these tests prove
argument parsing, the right endpoint gets called, and the API's
response/errors are reported faithfully.

v1 scope: `jetstan deploy` is a single flat command - there is no
`jetstan deploy list`/`show` to test (see
cloud_logics/deployment_engine/service.py's own docstring on why there
is no deployment history to list or show).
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


def _response(status_code: int, json_body: dict) -> httpx.Response:
    return httpx.Response(status_code, json=json_body, request=httpx.Request("POST", "http://x"))


def test_deploy_reports_success(mocker) -> None:
    request = mocker.patch(
        "jetstan_cli.api_client.httpx.request",
        return_value=_response(200, {"release": "2.5.0", "matched_device_count": 3, "published": True}),
    )

    result = runner.invoke(app, ["deploy", "--release", "2.5.0", "--batch", "QA"])

    assert result.exit_code == 0
    assert "Deployed 2.5.0 to 3 device(s)" in result.output
    method, url = request.call_args.args
    assert method == "POST"
    assert url.endswith("/deploy")
    assert request.call_args.kwargs["json"]["release"] == "2.5.0"
    assert request.call_args.kwargs["json"]["batch"] == "QA"


def test_deploy_defaults_artifact_to_pypi(mocker) -> None:
    """Requirement 27: --artifact is never required, and its absence
    must mean 'pypi', matching cloud-logics' own DeployRequest default -
    every existing `jetstan deploy` invocation before this feature
    existed must keep behaving identically."""
    request = mocker.patch(
        "jetstan_cli.api_client.httpx.request",
        return_value=_response(200, {"release": "2.5.0", "matched_device_count": 3, "published": True}),
    )

    runner.invoke(app, ["deploy", "--release", "2.5.0", "--batch", "QA"])

    assert request.call_args.kwargs["json"]["artifact_type"] == "pypi"


def test_deploy_artifact_docker_produces_the_correct_api_request(mocker) -> None:
    """Requirement 26: --artifact docker maps to artifact_type: "docker"
    in the request body cloud-logics' POST /deploy expects."""
    request = mocker.patch(
        "jetstan_cli.api_client.httpx.request",
        return_value=_response(
            200, {"release": "0.1.12", "matched_device_count": 2, "published": True}
        ),
    )

    result = runner.invoke(
        app, ["deploy", "--batch", "BATCH-001", "--release", "0.1.12", "--artifact", "docker"]
    )

    assert result.exit_code == 0
    body = request.call_args.kwargs["json"]
    assert body["release"] == "0.1.12"
    assert body["artifact_type"] == "docker"
    assert body["batch"] == "BATCH-001"


def test_deploy_rejects_an_unknown_artifact_value(mocker) -> None:
    request = mocker.patch("jetstan_cli.api_client.httpx.request")

    result = runner.invoke(
        app, ["deploy", "--release", "0.1.12", "--batch", "QA", "--artifact", "npm"]
    )

    assert result.exit_code == 1
    assert "--artifact" in result.output
    request.assert_not_called()


def test_deploy_composes_multiple_filters(mocker) -> None:
    request = mocker.patch(
        "jetstan_cli.api_client.httpx.request",
        return_value=_response(200, {"release": "2.5.0", "matched_device_count": 3, "published": True}),
    )

    runner.invoke(
        app,
        [
            "deploy",
            "--release",
            "2.5.0",
            "--batch",
            "QA",
            "--division",
            "PB",
            "--model",
            "Activa-E",
        ],
    )

    body = request.call_args.kwargs["json"]
    assert body["batch"] == "QA"
    assert body["division"] == "PB"
    assert body["model"] == "Activa-E"


def test_deploy_reports_publish_failure(mocker) -> None:
    mocker.patch(
        "jetstan_cli.api_client.httpx.request",
        return_value=_response(200, {"release": "2.5.0", "matched_device_count": 3, "published": False}),
    )

    result = runner.invoke(app, ["deploy", "--release", "2.5.0", "--batch", "QA"])

    assert result.exit_code == 1
    assert "MQTT publish failed" in result.output


def test_deploy_requires_release() -> None:
    result = runner.invoke(app, ["deploy", "--batch", "QA"])

    assert result.exit_code != 0
    assert "release" in result.output.lower()


def test_deploy_reports_release_not_found(mocker) -> None:
    mocker.patch(
        "jetstan_cli.api_client.httpx.request",
        return_value=_response(404, {"detail": "Release '9.9.9' is not published."}),
    )

    result = runner.invoke(app, ["deploy", "--release", "9.9.9", "--batch", "QA"])

    assert result.exit_code == 1
    assert "not published" in result.output


def test_deploy_reports_no_matching_devices(mocker) -> None:
    mocker.patch(
        "jetstan_cli.api_client.httpx.request",
        return_value=_response(404, {"detail": "No devices match the given filters."}),
    )

    result = runner.invoke(app, ["deploy", "--release", "2.5.0", "--batch", "QA"])

    assert result.exit_code == 1
    assert "No devices match" in result.output


def test_deploy_reports_unreachable_control_plane(mocker) -> None:
    mocker.patch("jetstan_cli.api_client.httpx.request", side_effect=httpx.ConnectError("refused"))

    result = runner.invoke(app, ["deploy", "--release", "2.5.0", "--batch", "QA"])

    assert result.exit_code == 1
    assert "cannot reach the Control Plane" in result.output


def test_deploy_fails_cleanly_when_api_url_not_configured(monkeypatch) -> None:
    monkeypatch.delenv("JETSTAN_API", raising=False)

    result = runner.invoke(app, ["deploy", "--release", "2.5.0", "--batch", "QA"])

    assert result.exit_code == 1
    assert "JETSTAN_API" in result.output


def test_help_lists_the_deploy_command() -> None:
    result = runner.invoke(app, ["--help"])

    assert result.exit_code == 0
    assert "deploy" in result.output


def test_there_is_no_deploy_list_or_show_subcommand() -> None:
    """Explicit proof the list/show CLI surface is gone, not just unused."""
    list_result = runner.invoke(app, ["deploy", "list"])
    show_result = runner.invoke(app, ["deploy", "show", "1"])

    assert list_result.exit_code != 0
    assert show_result.exit_code != 0
