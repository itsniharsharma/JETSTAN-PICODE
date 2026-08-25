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
from cloud_logics.deployment_engine.domain import ARTIFACT_TYPE_PYPI, ReleaseArtifact


def _http_response(mocker, status: int):
    response = mocker.MagicMock()
    response.status = status
    response.__enter__.return_value = response
    return response


async def test_resolves_to_a_pypi_artifact_when_pypi_returns_200(mocker) -> None:
    mocker.patch(
        "cloud_logics.deployment_engine.adapters.pypi_release_validator.urllib.request.urlopen",
        return_value=_http_response(mocker, 200),
    )

    artifact = await PyPIReleaseValidator("jetstan_ev_software").resolve("2.5.0")

    assert artifact == ReleaseArtifact(version="2.5.0", artifact_type=ARTIFACT_TYPE_PYPI)
    # A PyPI release has no image reference or digest of its own -
    # confirmed explicitly, not just left implicit (see domain.py's own
    # ReleaseArtifact docstring on why these are None, not a gap).
    assert artifact.image is None
    assert artifact.digest is None


async def test_returns_none_on_a_definitive_404(mocker) -> None:
    error = urllib.error.HTTPError(url="http://x", code=404, msg="not found", hdrs=None, fp=None)
    mocker.patch(
        "cloud_logics.deployment_engine.adapters.pypi_release_validator.urllib.request.urlopen",
        side_effect=error,
    )

    assert await PyPIReleaseValidator("jetstan_ev_software").resolve("9.9.9") is None


async def test_propagates_non_404_http_errors_rather_than_treating_them_as_not_found(mocker) -> None:
    error = urllib.error.HTTPError(url="http://x", code=500, msg="server error", hdrs=None, fp=None)
    mocker.patch(
        "cloud_logics.deployment_engine.adapters.pypi_release_validator.urllib.request.urlopen",
        side_effect=error,
    )

    with pytest.raises(urllib.error.HTTPError):
        await PyPIReleaseValidator("jetstan_ev_software").resolve("2.5.0")


async def test_propagates_connectivity_errors_rather_than_blocking_silently(mocker) -> None:
    """A network blip must not masquerade as 'this release does not
    exist' and silently block a legitimate deployment - see the
    adapter's own docstring."""
    mocker.patch(
        "cloud_logics.deployment_engine.adapters.pypi_release_validator.urllib.request.urlopen",
        side_effect=urllib.error.URLError("connection refused"),
    )

    with pytest.raises(urllib.error.URLError):
        await PyPIReleaseValidator("jetstan_ev_software").resolve("2.5.0")


async def test_checks_the_constructor_supplied_package_name_not_a_hardcoded_one(mocker) -> None:
    """The regression this whole feature was built to fix: this adapter
    must validate whichever distribution it was constructed with (e.g.
    the vehicle-software package), never a package name baked into this
    module - see api/deploy.py's own _VEHICLE_SOFTWARE_PACKAGE_NAME."""
    urlopen = mocker.patch(
        "cloud_logics.deployment_engine.adapters.pypi_release_validator.urllib.request.urlopen",
        return_value=_http_response(mocker, 200),
    )

    await PyPIReleaseValidator("jetstan_ev_software").resolve("0.0.1")

    requested_url = urlopen.call_args.args[0]
    assert "jetstan_ev_software" in requested_url
    assert "jetstan-agent" not in requested_url
