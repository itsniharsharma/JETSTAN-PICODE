"""Tests for cloud_logics.deployment_engine.adapters.ghcr_release_validator.

``urllib.request.urlopen`` is mocked at the module boundary - no real
registry call happens, matching the same convention
test_pypi_release_validator.py already uses for its own urllib-based
adapter.
"""

from __future__ import annotations

import urllib.error

import pytest

from cloud_logics.deployment_engine.adapters.ghcr_release_validator import (
    GHCRAuthenticationError,
    GHCRMalformedResponseError,
    GHCRRegistryError,
    GHCRReleaseValidator,
)
from cloud_logics.deployment_engine.domain import ARTIFACT_TYPE_DOCKER, ReleaseArtifact

_FAKE_TOKEN = "ghp_thisIsAFakeTestTokenNeverRealDoNotFlag123456"  # noqa: S105 - test fixture, not a real credential


def _validator() -> GHCRReleaseValidator:
    return GHCRReleaseValidator(
        registry="ghcr.io", image="itsniharsharma/jetstan-edge", token=_FAKE_TOKEN
    )


def _http_response(mocker, *, digest: str | None):
    response = mocker.MagicMock()
    response.headers = {"Docker-Content-Digest": digest} if digest else {}
    response.__enter__.return_value = response
    return response


# ---- 1. tag exists / 3. digest successfully resolved ----


async def test_resolves_to_a_docker_artifact_with_image_and_digest_when_tag_exists(mocker) -> None:
    # A generic, made-up example digest - deliberately not this project's
    # real Phase 1 image digest, so nothing here could be mistaken for
    # the validator itself hardcoding a specific release's digest (it
    # doesn't - see ghcr_release_validator.py, this is purely test
    # fixture data standing in for whatever the registry responds with).
    digest = "sha256:" + "ab" * 32  # 64 hex chars - correctly shaped, obviously fake
    mocker.patch(
        "cloud_logics.deployment_engine.adapters.ghcr_release_validator.urllib.request.urlopen",
        return_value=_http_response(mocker, digest=digest),
    )

    artifact = await _validator().resolve("0.1.12")

    assert artifact == ReleaseArtifact(
        version="0.1.12",
        artifact_type=ARTIFACT_TYPE_DOCKER,
        image="ghcr.io/itsniharsharma/jetstan-edge:0.1.12",
        digest=digest,
    )


async def test_uses_a_head_request_against_the_manifest_endpoint(mocker) -> None:
    """No manifest body is ever downloaded or parsed - the registry's
    own Docker-Content-Digest response header is the digest, so a HEAD
    request is sufficient (see this module's own docstring)."""
    urlopen = mocker.patch(
        "cloud_logics.deployment_engine.adapters.ghcr_release_validator.urllib.request.urlopen",
        return_value=_http_response(mocker, digest="sha256:abc"),
    )

    await _validator().resolve("0.1.12")

    request = urlopen.call_args.args[0]
    assert request.get_method() == "HEAD"
    assert request.full_url == "https://ghcr.io/v2/itsniharsharma/jetstan-edge/manifests/0.1.12"


# ---- 2. tag does not exist ----


async def test_returns_none_on_a_definitive_404(mocker) -> None:
    error = urllib.error.HTTPError(url="http://x", code=404, msg="not found", hdrs=None, fp=None)
    mocker.patch(
        "cloud_logics.deployment_engine.adapters.ghcr_release_validator.urllib.request.urlopen",
        side_effect=error,
    )

    assert await _validator().resolve("9.9.9") is None


# ---- 4. authentication failure ----


@pytest.mark.parametrize("status_code", [401, 403])
async def test_raises_authentication_error_on_401_or_403(mocker, status_code: int) -> None:
    error = urllib.error.HTTPError(url="http://x", code=status_code, msg="denied", hdrs=None, fp=None)
    mocker.patch(
        "cloud_logics.deployment_engine.adapters.ghcr_release_validator.urllib.request.urlopen",
        side_effect=error,
    )

    with pytest.raises(GHCRAuthenticationError):
        await _validator().resolve("0.1.12")


# ---- 5. registry/network failure ----


async def test_raises_registry_error_on_unexpected_http_status(mocker) -> None:
    error = urllib.error.HTTPError(url="http://x", code=500, msg="server error", hdrs=None, fp=None)
    mocker.patch(
        "cloud_logics.deployment_engine.adapters.ghcr_release_validator.urllib.request.urlopen",
        side_effect=error,
    )

    with pytest.raises(GHCRRegistryError):
        await _validator().resolve("0.1.12")


async def test_raises_registry_error_on_connectivity_failure(mocker) -> None:
    mocker.patch(
        "cloud_logics.deployment_engine.adapters.ghcr_release_validator.urllib.request.urlopen",
        side_effect=urllib.error.URLError("connection refused"),
    )

    with pytest.raises(GHCRRegistryError):
        await _validator().resolve("0.1.12")


async def test_raises_registry_error_on_timeout(mocker) -> None:
    mocker.patch(
        "cloud_logics.deployment_engine.adapters.ghcr_release_validator.urllib.request.urlopen",
        side_effect=TimeoutError("timed out"),
    )

    with pytest.raises(GHCRRegistryError):
        await _validator().resolve("0.1.12")


# ---- 6. malformed registry response ----


async def test_raises_malformed_response_error_when_digest_header_is_missing(mocker) -> None:
    mocker.patch(
        "cloud_logics.deployment_engine.adapters.ghcr_release_validator.urllib.request.urlopen",
        return_value=_http_response(mocker, digest=None),
    )

    with pytest.raises(GHCRMalformedResponseError):
        await _validator().resolve("0.1.12")


# ---- 7. token is never leaked ----


async def test_token_never_appears_in_any_raised_exception(mocker) -> None:
    for status_code, expected_error in (
        (401, GHCRAuthenticationError),
        (500, GHCRRegistryError),
    ):
        error = urllib.error.HTTPError(url="http://x", code=status_code, msg="x", hdrs=None, fp=None)
        mocker.patch(
            "cloud_logics.deployment_engine.adapters.ghcr_release_validator.urllib.request.urlopen",
            side_effect=error,
        )
        with pytest.raises(expected_error) as excinfo:
            await _validator().resolve("0.1.12")
        assert _FAKE_TOKEN not in str(excinfo.value)


async def test_token_never_appears_in_the_resolved_artifact(mocker) -> None:
    mocker.patch(
        "cloud_logics.deployment_engine.adapters.ghcr_release_validator.urllib.request.urlopen",
        return_value=_http_response(mocker, digest="sha256:abc"),
    )

    artifact = await _validator().resolve("0.1.12")

    assert _FAKE_TOKEN not in repr(artifact)
    assert _FAKE_TOKEN not in str(artifact)


async def test_token_is_sent_only_in_the_authorization_header_not_the_url(mocker) -> None:
    urlopen = mocker.patch(
        "cloud_logics.deployment_engine.adapters.ghcr_release_validator.urllib.request.urlopen",
        return_value=_http_response(mocker, digest="sha256:abc"),
    )

    await _validator().resolve("0.1.12")

    request = urlopen.call_args.args[0]
    assert _FAKE_TOKEN not in request.full_url
    assert request.get_header("Authorization") == f"Bearer {_FAKE_TOKEN}"
