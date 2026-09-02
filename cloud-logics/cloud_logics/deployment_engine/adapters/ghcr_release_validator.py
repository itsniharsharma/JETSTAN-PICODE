"""GHCR-backed release validator - implements ``ReleaseValidatorPort``.

Sibling to ``adapters/pypi_release_validator.py``, not a replacement -
that module's own docstring already anticipated exactly this. Resolves
a version to a concrete ``ghcr.io`` image reference *and* its immutable
digest: PyPI only ever needs to answer "does this version exist" (a
version tag never moves once published), but a Docker/GHCR tag is
mutable - the same ``:0.1.12`` tag can point at different content over
time - so a deployment that will eventually need to verify what it
actually installed needs the digest, not just the tag, resolved at the
moment of deployment (see this project's Phase 2 design notes: "version
-> image reference -> immutable digest").

Uses the OCI Distribution (Docker Registry HTTP API v2) spec directly
against the registry - the same protocol ``docker pull``/``docker
manifest inspect`` themselves speak - via stdlib ``urllib``, matching
``pypi_release_validator.py``'s own "no new HTTP client dependency for
one registry call" choice. A plain HEAD request against the manifest
endpoint is enough: the registry's own ``Docker-Content-Digest``
response header *is* the immutable digest - there is no need to
download or parse the manifest body at all.

---- GHCR authentication: the real Bearer-token exchange, not a shortcut ----

This is the Docker Registry v2 / OCI Distribution "Bearer token" flow -
the exact mechanism ``docker login``/``docker pull`` themselves use
against GHCR, not a GHCR-specific shortcut:

1. Request the manifest with no ``Authorization`` header at all.
2. For a private package, GHCR never returns ``200`` to that - it
   answers ``401`` (occasionally ``403``) with a
   ``WWW-Authenticate: Bearer realm="...",service="...",scope="..."``
   challenge. The registry itself names the exact ``realm``/``scope`` a
   pull needs; this module never hardcodes them.
3. Exchange the configured GitHub PAT for a short-lived, scope-limited
   *registry access token*: ``GET {realm}?service=...&scope=...`` with
   HTTP Basic Auth (``username:token``) - the same credential pair
   ``docker login ghcr.io -u <username> --password-stdin`` sends.
4. Retry the manifest request, now with
   ``Authorization: Bearer <token from step 3>`` - never the raw PAT.

An earlier version of this module skipped straight to step 4, sending
``Authorization: Bearer <PAT>`` directly against the manifest endpoint.
That is not what a GitHub PAT is: it authenticates you to GitHub's own
REST/GraphQL APIs, not to the registry's token-scoped resource API, and
GHCR correctly rejects it there (confirmed against a real private
package, ``itsniharsharma/jetstan-edge``: ``docker login``/``docker
pull`` - which perform exactly the 4-step exchange above - succeeded
from the same account/token while the old direct-Bearer-PAT code
received ``403``). The token is never included in any exception
message, log line, or returned value anywhere in this module - only the
registry host, image name, version, and HTTP status code ever appear in
an error. See this module's own tests for the explicit "token never
leaks" assertions, including that the manifest request's final
``Authorization`` header carries the *exchanged* token, never the PAT.
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Mapping

from cloud_logics.deployment_engine.domain import ARTIFACT_TYPE_DOCKER, ReleaseArtifact

_DIGEST_HEADER = "Docker-Content-Digest"
_WWW_AUTHENTICATE_HEADER = "WWW-Authenticate"
_ACCEPT_HEADER = ", ".join(
    (
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
    )
)
_REQUEST_TIMEOUT_SECONDS = 10
# Matches the standard `key="value"` auth-param shape a Bearer challenge
# uses (RFC 7235-ish; GHCR's own challenges are always this simple,
# comma-separated, no escaped quotes) - deliberately not a full RFC 7235
# parser, just enough to pull out realm/service/scope.
_CHALLENGE_PARAM_PATTERN = re.compile(r'(\w+)="([^"]*)"')


class GHCRAuthenticationError(RuntimeError):
    """The configured GHCR credentials were rejected (401/403) - either
    by the token endpoint during the Bearer-token exchange, or by the
    manifest endpoint after a token was obtained. Never includes the
    PAT's value - only the registry/image/status code."""


class GHCRRegistryError(RuntimeError):
    """The registry was unreachable, timed out, returned an unexpected
    status, or its authentication challenge/token response could not be
    used (missing/unparseable ``WWW-Authenticate`` header, a token
    response with no usable token) - this adapter has no more specific
    handling for any of these."""


class GHCRMalformedResponseError(RuntimeError):
    """The registry answered 200 but without a usable
    Docker-Content-Digest header - a response this adapter cannot trust
    enough to hand back as a resolved artifact."""


class GHCRReleaseValidator:
    """Implements ports.ReleaseValidatorPort - duck-typed via Protocol,
    no base class to inherit from (mirrors PyPIReleaseValidator).

    ``registry``/``image``/``username``/``token`` are constructor
    arguments, not module constants - same reasoning as
    ``PyPIReleaseValidator``'s own ``package_name``: this adapter has no
    opinion on *which* GHCR package it validates against, only the
    composition root (``api/deploy.py``'s ``_build_engine``) decides
    that, via ``GHCRConfig.from_env()`` (see ``config/settings.py``).
    ``username`` is required for the Bearer-token exchange's Basic Auth
    step (see module docstring) - the same ``GHCR_USERNAME`` value
    ``jetstan_agent``'s own ``DockerConfig`` already requires on the
    device side, for the same reason (``docker login`` needs a username
    too).
    """

    def __init__(self, *, registry: str, image: str, username: str, token: str) -> None:
        self._registry = registry
        self._image = image
        self._username = username
        self._token = token

    async def resolve(self, version: str) -> ReleaseArtifact | None:
        # Blocking urllib calls moved off the event loop - identical
        # reasoning to PyPIReleaseValidator.resolve()'s own comment.
        return await asyncio.to_thread(self._resolve_sync, version)

    # ---- manifest requests ----

    def _manifest_url(self, version: str) -> str:
        return f"https://{self._registry}/v2/{self._image}/manifests/{version}"

    def _manifest_request(self, version: str, *, bearer_token: str | None) -> urllib.request.Request:
        headers = {"Accept": _ACCEPT_HEADER}
        if bearer_token is not None:
            headers["Authorization"] = f"Bearer {bearer_token}"
        return urllib.request.Request(self._manifest_url(version), headers=headers, method="HEAD")

    def _resolve_sync(self, version: str) -> ReleaseArtifact | None:
        try:
            with self._open(self._manifest_request(version, bearer_token=None)) as response:
                return self._artifact_from_headers(version, response.headers)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            if exc.code in (401, 403):
                # Anonymous access was refused - the expected outcome for
                # a private package (see module docstring). Exchange the
                # configured PAT for a real registry access token using
                # the challenge GHCR itself just handed back, then retry
                # - never assume the realm/scope ourselves.
                return self._resolve_with_bearer_exchange(version, exc)
            raise GHCRRegistryError(
                f"GHCR returned HTTP {exc.code} for {self._registry}/{self._image}:{version}."
            ) from exc
        except urllib.error.URLError as exc:
            raise GHCRRegistryError(f"Could not reach {self._registry}: {exc.reason}") from exc
        except TimeoutError as exc:
            raise GHCRRegistryError(
                f"{self._registry} did not respond within {_REQUEST_TIMEOUT_SECONDS}s."
            ) from exc

    def _resolve_with_bearer_exchange(
        self, version: str, challenge: urllib.error.HTTPError
    ) -> ReleaseArtifact | None:
        token = self._exchange_token(challenge)

        try:
            with self._open(self._manifest_request(version, bearer_token=token)) as response:
                return self._artifact_from_headers(version, response.headers)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            if exc.code in (401, 403):
                raise GHCRAuthenticationError(
                    f"GHCR rejected the exchanged registry token for "
                    f"{self._registry}/{self._image} (HTTP {exc.code}) - the configured "
                    f"GHCR_USERNAME/GHCR_TOKEN pair was accepted by the token endpoint but "
                    f"the resulting token was not accepted for this pull."
                ) from exc
            raise GHCRRegistryError(
                f"GHCR returned HTTP {exc.code} for {self._registry}/{self._image}:{version} "
                f"after a successful token exchange."
            ) from exc
        except urllib.error.URLError as exc:
            raise GHCRRegistryError(f"Could not reach {self._registry}: {exc.reason}") from exc
        except TimeoutError as exc:
            raise GHCRRegistryError(
                f"{self._registry} did not respond within {_REQUEST_TIMEOUT_SECONDS}s."
            ) from exc

    def _artifact_from_headers(self, version: str, headers: Mapping[str, str]) -> ReleaseArtifact:
        digest = headers.get(_DIGEST_HEADER)
        if not digest:
            raise GHCRMalformedResponseError(
                f"GHCR responded without a {_DIGEST_HEADER} header for "
                f"{self._registry}/{self._image}:{version}."
            )
        return ReleaseArtifact(
            version=version,
            artifact_type=ARTIFACT_TYPE_DOCKER,
            image=f"{self._registry}/{self._image}:{version}",
            digest=digest,
        )

    # ---- Bearer-token exchange (step 2-3 of the flow above) ----

    def _exchange_token(self, challenge: urllib.error.HTTPError) -> str:
        """Trade the configured PAT for a short-lived registry access
        token, using whichever realm/service/scope GHCR itself named in
        its own challenge - never hardcoded, so this works against any
        spec-compliant registry, not just GHCR's own currently-known
        values.
        """
        header_value = challenge.headers.get(_WWW_AUTHENTICATE_HEADER) if challenge.headers else None
        params = dict(_CHALLENGE_PARAM_PATTERN.findall(header_value)) if header_value else {}
        realm = params.get("realm")
        if not realm:
            raise GHCRRegistryError(
                f"GHCR's HTTP {challenge.code} response for {self._registry}/{self._image} did "
                f"not include a usable {_WWW_AUTHENTICATE_HEADER} challenge - cannot negotiate "
                f"a registry access token."
            )

        query = {k: v for k, v in (("service", params.get("service")), ("scope", params.get("scope"))) if v}
        token_url = f"{realm}?{urllib.parse.urlencode(query)}" if query else realm

        basic_credentials = base64.b64encode(f"{self._username}:{self._token}".encode()).decode()
        request = urllib.request.Request(
            token_url,
            headers={"Authorization": f"Basic {basic_credentials}", "Accept": "application/json"},
        )
        try:
            with self._open(request) as token_response:
                body = json.loads(token_response.read())
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise GHCRAuthenticationError(
                    f"GHCR's token endpoint rejected the configured GHCR_USERNAME/GHCR_TOKEN "
                    f"for {self._registry}/{self._image} (HTTP {exc.code})."
                ) from exc
            raise GHCRRegistryError(
                f"GHCR's token endpoint returned HTTP {exc.code} for {self._registry}/{self._image}."
            ) from exc
        except urllib.error.URLError as exc:
            raise GHCRRegistryError(f"Could not reach the GHCR token endpoint: {exc.reason}") from exc
        except TimeoutError as exc:
            raise GHCRRegistryError(
                f"The GHCR token endpoint did not respond within {_REQUEST_TIMEOUT_SECONDS}s."
            ) from exc
        except json.JSONDecodeError as exc:
            raise GHCRRegistryError(
                f"GHCR's token endpoint returned a non-JSON response for {self._registry}/{self._image}."
            ) from exc

        token = body.get("token") or body.get("access_token")
        if not token:
            raise GHCRRegistryError(
                f"GHCR's token endpoint response for {self._registry}/{self._image} did not "
                f"include a usable token."
            )
        return token

    @staticmethod
    def _open(request: urllib.request.Request):
        return urllib.request.urlopen(request, timeout=_REQUEST_TIMEOUT_SECONDS)
