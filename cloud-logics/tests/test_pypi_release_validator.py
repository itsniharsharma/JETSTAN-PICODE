"""Tests for cloud_logics.deployment_engine.adapters.pypi_release_validator.

``urllib.request.urlopen`` is mocked at the module boundary - no real
network call happens, matching the same convention
jetstan-agent/tests/test_control_plane_client.py already uses for its
own urllib-based adapter.
"""

from __future__ import annotations

import urllib.error

import pytest

from cloud_logics.deployment_engine.adapters.pypi_release_validator import PyPIReleaseValidator


def _http_response(mocker, status: int):
    response = mocker.MagicMock()
    response.status = status
    response.__enter__.return_value = response
    return response


async def test_returns_true_when_pypi_returns_200(mocker) -> None:
    mocker.patch(
        "cloud_logics.deployment_engine.adapters.pypi_release_validator.urllib.request.urlopen",
        return_value=_http_response(mocker, 200),
    )

    assert await PyPIReleaseValidator().release_exists("2.5.0") is True


async def test_returns_false_on_a_definitive_404(mocker) -> None:
    error = urllib.error.HTTPError(url="http://x", code=404, msg="not found", hdrs=None, fp=None)
    mocker.patch(
        "cloud_logics.deployment_engine.adapters.pypi_release_validator.urllib.request.urlopen",
        side_effect=error,
    )

    assert await PyPIReleaseValidator().release_exists("9.9.9") is False


async def test_propagates_non_404_http_errors_rather_than_treating_them_as_not_found(mocker) -> None:
    error = urllib.error.HTTPError(url="http://x", code=500, msg="server error", hdrs=None, fp=None)
    mocker.patch(
        "cloud_logics.deployment_engine.adapters.pypi_release_validator.urllib.request.urlopen",
        side_effect=error,
    )

    with pytest.raises(urllib.error.HTTPError):
        await PyPIReleaseValidator().release_exists("2.5.0")


async def test_propagates_connectivity_errors_rather_than_blocking_silently(mocker) -> None:
    """A network blip must not masquerade as 'this release does not
    exist' and silently block a legitimate deployment - see the
    adapter's own docstring."""
    mocker.patch(
        "cloud_logics.deployment_engine.adapters.pypi_release_validator.urllib.request.urlopen",
        side_effect=urllib.error.URLError("connection refused"),
    )

    with pytest.raises(urllib.error.URLError):
        await PyPIReleaseValidator().release_exists("2.5.0")
