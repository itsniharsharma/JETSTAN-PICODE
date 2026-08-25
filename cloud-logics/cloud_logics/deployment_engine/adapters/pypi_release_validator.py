"""PyPI-backed release validator - implements ``ReleaseValidatorPort``.

Mirrors ``jetstan-cli/jetstan_cli/jetstan_deploy.py``'s own
``version_already_published()`` technique (a single GET against PyPI's
JSON API, same package name, same URL shape) - but checks the opposite
direction: ``jetstan_deploy.py`` refuses to *publish* a version that
already exists; this refuses to *deploy* a version that doesn't.

``package_name`` is a constructor argument, not a module constant:
this adapter has no opinion on *which* PyPI distribution a deployment
validates against - that's the composition root's decision (see
``api/deploy.py``'s ``_build_engine``, which currently wires this to
``jetstan_ev_software`` for ``POST /deploy``). Keeping the package
identity out of this file is what lets the same adapter serve a future
agent-release validation path without duplicating this class.

Sibling to ``adapters/ghcr_release_validator.py`` - both implement the
same ``ReleaseValidatorPort.resolve()`` contract. A PyPI release has no
image reference or content digest of its own, so this adapter's own
``ReleaseArtifact`` always carries ``image=None``/``digest=None`` -
that's what a PyPI release *is*, not a gap to fill in later.
"""

from __future__ import annotations

import asyncio
import urllib.error
import urllib.request

from cloud_logics.deployment_engine.domain import ARTIFACT_TYPE_PYPI, ReleaseArtifact

_PYPI_VERSION_URL = "https://pypi.org/pypi/{package}/{version}/json"
_REQUEST_TIMEOUT_SECONDS = 10


class PyPIReleaseValidator:
    """Implements ports.ReleaseValidatorPort - duck-typed via Protocol,
    no base class to inherit from."""

    def __init__(self, package_name: str) -> None:
        self._package_name = package_name

    async def resolve(self, version: str) -> ReleaseArtifact | None:
        # urllib.request.urlopen is blocking; this is an async FastAPI
        # service, so the call runs on a worker thread rather than
        # stalling the event loop for the duration of a network round
        # trip - the same reason jetstan_agent's own
        # control_plane_client.py keeps its one-shot HTTP call this
        # simple (stdlib, no new dependency) while still respecting the
        # caller's concurrency model.
        exists = await asyncio.to_thread(self._check_sync, version)
        if not exists:
            return None
        return ReleaseArtifact(version=version, artifact_type=ARTIFACT_TYPE_PYPI)

    def _check_sync(self, version: str) -> bool:
        """A definitive 404 means "not published" (False). Anything else
        - a timeout, DNS failure, PyPI itself erroring - deliberately
        propagates rather than being swallowed into False: unlike
        jetstan_deploy.py's own "can't confirm, don't block" philosophy
        for its *opposite* check (not-already-published, before a
        publish), silently treating "PyPI is unreachable" as "this
        release doesn't exist" here would block a legitimate deployment
        on a network blip instead of just failing loudly and letting the
        caller retry.
        """
        url = _PYPI_VERSION_URL.format(package=self._package_name, version=version)
        try:
            with urllib.request.urlopen(url, timeout=_REQUEST_TIMEOUT_SECONDS) as response:
                return response.status == 200
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return False
            raise
