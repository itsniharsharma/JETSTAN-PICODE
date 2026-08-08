"""PyPI-backed release validator - implements ``ReleaseValidatorPort``.

Mirrors ``jetstan-cli/jetstan_cli/jetstan_deploy.py``'s own
``version_already_published()`` technique (a single GET against PyPI's
JSON API, same package name, same URL shape) - but checks the opposite
direction: ``jetstan_deploy.py`` refuses to *publish* a version that
already exists; this refuses to *deploy* a version that doesn't.
"""

from __future__ import annotations

import asyncio
import urllib.error
import urllib.request

_PACKAGE_NAME = "jetstan-agent"
_PYPI_VERSION_URL = "https://pypi.org/pypi/{package}/{version}/json"
_REQUEST_TIMEOUT_SECONDS = 10


class PyPIReleaseValidator:
    """Implements ports.ReleaseValidatorPort - duck-typed via Protocol,
    no base class to inherit from."""

    async def release_exists(self, version: str) -> bool:
        # urllib.request.urlopen is blocking; this is an async FastAPI
        # service, so the call runs on a worker thread rather than
        # stalling the event loop for the duration of a network round
        # trip - the same reason jetstan_agent's own
        # control_plane_client.py keeps its one-shot HTTP call this
        # simple (stdlib, no new dependency) while still respecting the
        # caller's concurrency model.
        return await asyncio.to_thread(self._check_sync, version)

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
        url = _PYPI_VERSION_URL.format(package=_PACKAGE_NAME, version=version)
        try:
            with urllib.request.urlopen(url, timeout=_REQUEST_TIMEOUT_SECONDS) as response:
                return response.status == 200
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return False
            raise
