"""Tests for jetstan_cli.api_client - the shared HTTP plumbing `batch`
and `deploy` both route through (see test_batch_cli.py/test_deploy_cli.py
for the CLI-level coverage of the same code, exercised through Typer).
These test the module directly, without going through a CLI invocation,
covering exactly the parts a CLI-level test can't isolate: that
`request()` builds the URL from `path` correctly and passes `**kwargs`
through untouched.
"""

from __future__ import annotations

import httpx
import pytest
import typer

from jetstan_cli.api_client import exit_on_error, request


@pytest.fixture(autouse=True)
def _api_env(monkeypatch):
    monkeypatch.setenv("JETSTAN_API", "http://127.0.0.1:8123")


def test_request_builds_the_url_from_base_and_path(mocker) -> None:
    http_request = mocker.patch(
        "jetstan_cli.api_client.httpx.request",
        return_value=httpx.Response(200, request=httpx.Request("GET", "http://x")),
    )

    request("GET", "/batches")

    http_request.assert_called_once_with(
        "GET", "http://127.0.0.1:8123/batches", timeout=10.0
    )


def test_request_forwards_extra_kwargs(mocker) -> None:
    http_request = mocker.patch(
        "jetstan_cli.api_client.httpx.request",
        return_value=httpx.Response(200, request=httpx.Request("POST", "http://x")),
    )

    request("POST", "/batches", json={"batch_id": "MFG-1"})

    assert http_request.call_args.kwargs["json"] == {"batch_id": "MFG-1"}


def test_request_exits_when_api_url_not_configured(monkeypatch) -> None:
    monkeypatch.delenv("JETSTAN_API", raising=False)

    with pytest.raises(typer.Exit) as exc_info:
        request("GET", "/batches")

    assert exc_info.value.exit_code == 1


def test_request_exits_when_control_plane_unreachable(mocker) -> None:
    mocker.patch("jetstan_cli.api_client.httpx.request", side_effect=httpx.ConnectError("refused"))

    with pytest.raises(typer.Exit) as exc_info:
        request("GET", "/batches")

    assert exc_info.value.exit_code == 1


def test_exit_on_error_is_a_no_op_for_a_successful_response() -> None:
    response = httpx.Response(200, request=httpx.Request("GET", "http://x"))

    exit_on_error(response)  # must not raise


def test_exit_on_error_raises_for_a_json_error_body() -> None:
    response = httpx.Response(404, json={"detail": "not found"}, request=httpx.Request("GET", "http://x"))

    with pytest.raises(typer.Exit) as exc_info:
        exit_on_error(response)

    assert exc_info.value.exit_code == 1


def test_exit_on_error_falls_back_to_raw_text_for_a_non_json_error_body() -> None:
    response = httpx.Response(500, text="internal server error", request=httpx.Request("GET", "http://x"))

    with pytest.raises(typer.Exit):
        exit_on_error(response)
