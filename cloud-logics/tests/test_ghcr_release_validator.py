"""Tests for cloud_logics.deployment_engine.adapters.ghcr_release_validator.

``urllib.request.urlopen`` is mocked at the module boundary - no real
registry call happens. The validator now performs the real Docker
Registry v2 / OCI Distribution "Bearer token" exchange (see that
module's own docstring), so most tests here simulate the full sequence:
(1) an unauthenticated manifest request that GHCR refuses with a
``WWW-Authenticate`` challenge, (2) a token-endpoint exchange using that
challenge, (3) a retried manifest request carrying the *exchanged*
token. ``mocker.patch(..., side_effect=[...])`` drives each call in
that fixed order.
"""

from __future__ import annotations

import json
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
_FAKE_USERNAME = "itsniharsharma"
_FAKE_EXCHANGED_TOKEN = "exchanged-registry-token-not-the-pat"  # noqa: S105 - test fixture
_CHALLENGE = (
    'Bearer realm="https://ghcr.io/token",service="ghcr.io",'
    'scope="repository:itsniharsharma/jetstan-edge:pull"'
)


def _validator() -> GHCRReleaseValidator:
    return GHCRReleaseValidator(
        registry="ghcr.io",
        image="itsniharsharma/jetstan-edge",
        username=_FAKE_USERNAME,
        token=_FAKE_TOKEN,
    )


def _manifest_response(mocker, *, digest: str | None):
    response = mocker.MagicMock()
    response.headers = {"Docker-Content-Digest": digest} if digest else {}
    response.__enter__.return_value = response
    return response


def _token_response(mocker, *, body: dict):
    response = mocker.MagicMock()
    response.read.return_value = json.dumps(body).encode()
    response.__enter__.return_value = response
    return response


def _challenge_error(*, status_code: int = 401, www_authenticate: str | None = _CHALLENGE):
    hdrs = {"WWW-Authenticate": www_authenticate} if www_authenticate else {}
    return urllib.error.HTTPError(url="https://ghcr.io/x", code=status_code, msg="denied", hdrs=hdrs, fp=None)


# ---- 1. public/already-authorized package: first attempt succeeds directly ----


async def test_resolves_directly_when_the_first_unauthenticated_attempt_succeeds(mocker) -> None:
    digest = "sha256:" + "ab" * 32  # 64 hex chars - correctly shaped, obviously fake
    mocker.patch(
        "cloud_logics.deployment_engine.adapters.ghcr_release_validator.urllib.request.urlopen",
        return_value=_manifest_response(mocker, digest=digest),
    )

    artifact = await _validator().resolve("0.1.12")

    assert artifact == ReleaseArtifact(
        version="0.1.12",
        artifact_type=ARTIFACT_TYPE_DOCKER,
        image="ghcr.io/itsniharsharma/jetstan-edge:0.1.12",
        digest=digest,
    )


async def test_first_attempt_is_an_unauthenticated_head_request(mocker) -> None:
    """No Authorization header at all on the first attempt - the whole
    point is to let GHCR's own 401 challenge name the realm/scope,
    never to guess or hardcode them (see module docstring)."""
    urlopen = mocker.patch(
        "cloud_logics.deployment_engine.adapters.ghcr_release_validator.urllib.request.urlopen",
        return_value=_manifest_response(mocker, digest="sha256:abc"),
    )

    await _validator().resolve("0.1.12")

    request = urlopen.call_args.args[0]
    assert request.get_method() == "HEAD"
    assert request.full_url == "https://ghcr.io/v2/itsniharsharma/jetstan-edge/manifests/0.1.12"
    assert request.get_header("Authorization") is None


# ---- 2. private package (the real-world case): full Bearer-token exchange ----


async def test_full_bearer_exchange_on_a_private_package(mocker) -> None:
    """The exact sequence for a private package: unauthenticated HEAD ->
    401 with a WWW-Authenticate challenge -> token exchange (Basic auth
    with username:PAT) -> retried HEAD with the exchanged Bearer token
    -> digest resolved. This is the sequence docker login/docker pull
    themselves perform."""
    digest = "sha256:" + "cd" * 32
    urlopen = mocker.patch(
        "cloud_logics.deployment_engine.adapters.ghcr_release_validator.urllib.request.urlopen",
        side_effect=[
            _challenge_error(),
            _token_response(mocker, body={"token": _FAKE_EXCHANGED_TOKEN}),
            _manifest_response(mocker, digest=digest),
        ],
    )

    artifact = await _validator().resolve("0.1.15")

    assert artifact == ReleaseArtifact(
        version="0.1.15",
        artifact_type=ARTIFACT_TYPE_DOCKER,
        image="ghcr.io/itsniharsharma/jetstan-edge:0.1.15",
        digest=digest,
    )
    assert urlopen.call_count == 3

    # Step 1: unauthenticated.
    first_request = urlopen.call_args_list[0].args[0]
    assert first_request.get_header("Authorization") is None

    # Step 2: token exchange hits the realm/service/scope GHCR itself
    # named, authenticated with Basic(username:PAT) - never Bearer.
    token_request = urlopen.call_args_list[1].args[0]
    assert token_request.full_url == (
        "https://ghcr.io/token?service=ghcr.io&"
        "scope=repository%3Aitsniharsharma%2Fjetstan-edge%3Apull"
    )
    assert token_request.get_header("Authorization").startswith("Basic ")

    # Step 3: the retried manifest request carries the EXCHANGED token,
    # never the raw PAT - this is the exact bug being fixed.
    retried_request = urlopen.call_args_list[2].args[0]
    assert retried_request.get_header("Authorization") == f"Bearer {_FAKE_EXCHANGED_TOKEN}"


async def test_token_exchange_falls_back_to_access_token_field(mocker) -> None:
    """Some OCI-spec-compliant registries use `access_token` instead of
    `token` (the spec permits either) - support both."""
    mocker.patch(
        "cloud_logics.deployment_engine.adapters.ghcr_release_validator.urllib.request.urlopen",
        side_effect=[
            _challenge_error(),
            _token_response(mocker, body={"access_token": _FAKE_EXCHANGED_TOKEN}),
            _manifest_response(mocker, digest="sha256:abc"),
        ],
    )

    artifact = await _validator().resolve("0.1.15")

    assert artifact is not None


# ---- 3. tag does not exist ----


async def test_returns_none_on_a_definitive_404_before_any_auth_attempt(mocker) -> None:
    error = urllib.error.HTTPError(url="http://x", code=404, msg="not found", hdrs=None, fp=None)
    mocker.patch(
        "cloud_logics.deployment_engine.adapters.ghcr_release_validator.urllib.request.urlopen",
        side_effect=error,
    )

    assert await _validator().resolve("9.9.9") is None


async def test_returns_none_on_a_404_after_a_successful_token_exchange(mocker) -> None:
    """A private package that exists, but not at this tag: the exchange
    succeeds (real credentials), the retried manifest request 404s."""
    mocker.patch(
        "cloud_logics.deployment_engine.adapters.ghcr_release_validator.urllib.request.urlopen",
        side_effect=[
            _challenge_error(),
            _token_response(mocker, body={"token": _FAKE_EXCHANGED_TOKEN}),
            urllib.error.HTTPError(url="http://x", code=404, msg="not found", hdrs=None, fp=None),
        ],
    )

    assert await _validator().resolve("9.9.9") is None


# ---- 4. authentication genuinely rejected ----


@pytest.mark.parametrize("status_code", [401, 403])
async def test_raises_authentication_error_when_the_token_endpoint_rejects_the_pat(
    mocker, status_code: int
) -> None:
    """The real failure mode a bad/insufficiently-scoped GHCR_TOKEN
    produces: the token endpoint itself (Basic auth with username:PAT)
    refuses the exchange."""
    mocker.patch(
        "cloud_logics.deployment_engine.adapters.ghcr_release_validator.urllib.request.urlopen",
        side_effect=[
            _challenge_error(),
            _challenge_error(status_code=status_code, www_authenticate=None),
        ],
    )

    with pytest.raises(GHCRAuthenticationError):
        await _validator().resolve("0.1.15")


@pytest.mark.parametrize("status_code", [401, 403])
async def test_raises_authentication_error_when_the_exchanged_token_is_still_refused(
    mocker, status_code: int
) -> None:
    """A successful token exchange whose resulting token still can't
    pull this image (e.g. insufficient scope granted)."""
    mocker.patch(
        "cloud_logics.deployment_engine.adapters.ghcr_release_validator.urllib.request.urlopen",
        side_effect=[
            _challenge_error(),
            _token_response(mocker, body={"token": _FAKE_EXCHANGED_TOKEN}),
            urllib.error.HTTPError(url="http://x", code=status_code, msg="denied", hdrs=None, fp=None),
        ],
    )

    with pytest.raises(GHCRAuthenticationError):
        await _validator().resolve("0.1.15")


# ---- 5. registry/network/challenge failures ----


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


async def test_raises_registry_error_when_401_has_no_www_authenticate_challenge(mocker) -> None:
    """A 401 with nothing this adapter can use to negotiate a token is
    a registry-behavior problem, not a "your credentials were rejected"
    problem - the credentials were never even tried."""
    mocker.patch(
        "cloud_logics.deployment_engine.adapters.ghcr_release_validator.urllib.request.urlopen",
        side_effect=_challenge_error(www_authenticate=None),
    )

    with pytest.raises(GHCRRegistryError, match="WWW-Authenticate"):
        await _validator().resolve("0.1.15")


async def test_raises_registry_error_when_token_endpoint_response_has_no_token(mocker) -> None:
    mocker.patch(
        "cloud_logics.deployment_engine.adapters.ghcr_release_validator.urllib.request.urlopen",
        side_effect=[
            _challenge_error(),
            _token_response(mocker, body={"unexpected": "shape"}),
        ],
    )

    with pytest.raises(GHCRRegistryError, match="token"):
        await _validator().resolve("0.1.15")


async def test_raises_registry_error_when_token_endpoint_returns_non_json(mocker) -> None:
    bad_response = mocker.MagicMock()
    bad_response.read.return_value = b"not json"
    bad_response.__enter__.return_value = bad_response
    mocker.patch(
        "cloud_logics.deployment_engine.adapters.ghcr_release_validator.urllib.request.urlopen",
        side_effect=[_challenge_error(), bad_response],
    )

    with pytest.raises(GHCRRegistryError):
        await _validator().resolve("0.1.15")


# ---- 6. malformed manifest response ----


async def test_raises_malformed_response_error_when_digest_header_is_missing(mocker) -> None:
    mocker.patch(
        "cloud_logics.deployment_engine.adapters.ghcr_release_validator.urllib.request.urlopen",
        return_value=_manifest_response(mocker, digest=None),
    )

    with pytest.raises(GHCRMalformedResponseError):
        await _validator().resolve("0.1.12")


async def test_raises_malformed_response_error_after_a_successful_exchange_if_digest_missing(
    mocker,
) -> None:
    mocker.patch(
        "cloud_logics.deployment_engine.adapters.ghcr_release_validator.urllib.request.urlopen",
        side_effect=[
            _challenge_error(),
            _token_response(mocker, body={"token": _FAKE_EXCHANGED_TOKEN}),
            _manifest_response(mocker, digest=None),
        ],
    )

    with pytest.raises(GHCRMalformedResponseError):
        await _validator().resolve("0.1.15")


# ---- 7. the PAT is never leaked, and is never sent as a Bearer token ----


async def test_pat_never_appears_in_any_raised_exception(mocker) -> None:
    scenarios = [
        ([_challenge_error(www_authenticate=None)], GHCRRegistryError),
        (
            [_challenge_error(), _challenge_error(status_code=401, www_authenticate=None)],
            GHCRAuthenticationError,
        ),
        (
            [urllib.error.HTTPError(url="http://x", code=500, msg="x", hdrs=None, fp=None)],
            GHCRRegistryError,
        ),
    ]
    for side_effect, expected_error in scenarios:
        mocker.patch(
            "cloud_logics.deployment_engine.adapters.ghcr_release_validator.urllib.request.urlopen",
            side_effect=side_effect,
        )
        with pytest.raises(expected_error) as excinfo:
            await _validator().resolve("0.1.12")
        assert _FAKE_TOKEN not in str(excinfo.value)


async def test_pat_never_appears_in_the_resolved_artifact(mocker) -> None:
    mocker.patch(
        "cloud_logics.deployment_engine.adapters.ghcr_release_validator.urllib.request.urlopen",
        return_value=_manifest_response(mocker, digest="sha256:abc"),
    )

    artifact = await _validator().resolve("0.1.12")

    assert _FAKE_TOKEN not in repr(artifact)
    assert _FAKE_TOKEN not in str(artifact)


async def test_pat_is_sent_only_to_the_token_endpoint_via_basic_auth_never_as_bearer(mocker) -> None:
    """The exact bug being fixed: the PAT must never appear as
    `Authorization: Bearer <PAT>` against the manifest endpoint - only
    Base64-encoded inside a Basic-auth header, and only to the token
    endpoint."""
    import base64

    urlopen = mocker.patch(
        "cloud_logics.deployment_engine.adapters.ghcr_release_validator.urllib.request.urlopen",
        side_effect=[
            _challenge_error(),
            _token_response(mocker, body={"token": _FAKE_EXCHANGED_TOKEN}),
            _manifest_response(mocker, digest="sha256:abc"),
        ],
    )

    await _validator().resolve("0.1.15")

    expected_basic = "Basic " + base64.b64encode(f"{_FAKE_USERNAME}:{_FAKE_TOKEN}".encode()).decode()
    all_requests = [call.args[0] for call in urlopen.call_args_list]
    auth_headers = [req.get_header("Authorization") for req in all_requests]

    assert expected_basic in auth_headers
    assert f"Bearer {_FAKE_TOKEN}" not in auth_headers
    for req in all_requests:
        assert _FAKE_TOKEN not in req.full_url
