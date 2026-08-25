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
download or parse the manifest body at all, so there is no JSON to
malform in the first place (see ``GHCRMalformedResponseError`` below,
whose only real trigger is a 200 response missing that header).

GHCR accepts a Personal Access Token (``read:packages`` scope, or a
fine-grained token with equivalent Packages: Read permission) directly
as a Bearer token against its v2 API for a private package the token's
owner can read - no separate OAuth token-exchange round trip needed
(this is GHCR's own documented shortcut; some other OCI registries
require the full challenge/response flow, GHCR does not for this case).

The token is never included in any exception message, log line, or
returned value anywhere in this module - only the registry host, image
name, version, and HTTP status code ever appear in an error. See this
module's own tests for the explicit "token never leaks" assertions.
"""

from __future__ import annotations

import asyncio
import urllib.error
import urllib.request

from cloud_logics.deployment_engine.domain import ARTIFACT_TYPE_DOCKER, ReleaseArtifact

_DIGEST_HEADER = "Docker-Content-Digest"
_ACCEPT_HEADER = ", ".join(
    (
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
    )
)
_REQUEST_TIMEOUT_SECONDS = 10


class GHCRAuthenticationError(RuntimeError):
    """The configured GHCR_TOKEN was rejected (401/403). Never includes
    the token's value - only the registry/image/status code."""


class GHCRRegistryError(RuntimeError):
    """The registry was unreachable, timed out, or returned an
    unexpected status this adapter has no more specific handling for."""


class GHCRMalformedResponseError(RuntimeError):
    """The registry answered 200 but without a usable
    Docker-Content-Digest header - a response this adapter cannot trust
    enough to hand back as a resolved artifact."""


class GHCRReleaseValidator:
    """Implements ports.ReleaseValidatorPort - duck-typed via Protocol,
    no base class to inherit from (mirrors PyPIReleaseValidator).

    ``registry``/``image``/``token`` are constructor arguments, not
    module constants - same reasoning as PyPIReleaseValidator's own
    ``package_name``: this adapter has no opinion on *which* GHCR
    package it validates against, only the composition root
    (``api/deploy.py``'s ``_build_engine``) decides that, via
    ``GHCRConfig.from_env()`` (see ``config/settings.py``).
    """

    def __init__(self, *, registry: str, image: str, token: str) -> None:
        self._registry = registry
        self._image = image
        self._token = token

    async def resolve(self, version: str) -> ReleaseArtifact | None:
        # Blocking urllib call moved off the event loop - identical
        # reasoning to PyPIReleaseValidator.resolve()'s own comment.
        return await asyncio.to_thread(self._resolve_sync, version)

    def _manifest_url(self, version: str) -> str:
        return f"https://{self._registry}/v2/{self._image}/manifests/{version}"

    def _resolve_sync(self, version: str) -> ReleaseArtifact | None:
        request = urllib.request.Request(
            self._manifest_url(version),
            headers={
                "Authorization": f"Bearer {self._token}",
                "Accept": _ACCEPT_HEADER,
            },
            method="HEAD",
        )
        try:
            with urllib.request.urlopen(request, timeout=_REQUEST_TIMEOUT_SECONDS) as response:
                digest = response.headers.get(_DIGEST_HEADER)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            if exc.code in (401, 403):
                raise GHCRAuthenticationError(
                    f"GHCR rejected the configured credentials for "
                    f"{self._registry}/{self._image} (HTTP {exc.code})."
                ) from exc
            raise GHCRRegistryError(
                f"GHCR returned HTTP {exc.code} for {self._registry}/{self._image}:{version}."
            ) from exc
        except urllib.error.URLError as exc:
            raise GHCRRegistryError(f"Could not reach {self._registry}: {exc.reason}") from exc
        except TimeoutError as exc:
            raise GHCRRegistryError(
                f"{self._registry} did not respond within {_REQUEST_TIMEOUT_SECONDS}s."
            ) from exc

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
