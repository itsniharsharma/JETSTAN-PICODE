"""Pure domain types for the deployment engine.

Deliberately minimal for v1: the engine has exactly four
responsibilities (validate release, resolve devices, publish MQTT,
report success/failure - see ``service.py``) and persists nothing.
There is no deployment log, no deployment id, no history - a
deployment's entire lifetime is one function call, and
``DeploymentResult`` is its entire output, never written anywhere.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class DeploymentFilters:
    """Composable, AND-only metadata filters. AND-only is sufficient for
    every example in this module's spec (Batch=QA AND Division=PB AND
    Model=Activa-E) - OR/NOT composition was never asked for and isn't
    built speculatively."""

    batch: str | None = None
    division: str | None = None
    subdivision: str | None = None
    model: str | None = None
    manufactured_after: datetime | None = None

    def is_empty(self) -> bool:
        return not any(
            (self.batch, self.division, self.subdivision, self.model, self.manufactured_after)
        )


@dataclass(frozen=True)
class MatchedDevice:
    """The minimum a deployment needs to know about a device it matched."""

    device_uuid: str
    serial_number: str


# String constants, not an Enum: this module has never needed one
# elsewhere (see this file's own "deliberately minimal" docstring), and
# a plain string is exactly what ReleaseValidatorPort's docstring (see
# ports.py) already documents as the valid value set - these constants
# just give both adapters (and their tests) one spelling to share
# instead of each hand-typing "pypi"/"docker" independently.
ARTIFACT_TYPE_PYPI = "pypi"
ARTIFACT_TYPE_DOCKER = "docker"


@dataclass(frozen=True)
class ReleaseArtifact:
    """What a release validator resolved a version to - the concrete
    thing that actually exists, if it does (see
    ``ReleaseValidatorPort.resolve()`` in ``ports.py``, which returns
    ``None`` instead of this type when it doesn't).

    ``image``/``digest`` are ``None`` for a PyPI artifact - that's not a
    missing value, it's what a PyPI release *is*: a name+version pip can
    resolve on its own, with no separate registry reference or content
    digest the way a Docker/GHCR artifact has. Only
    ``GHCRReleaseValidator`` ever populates them (see
    ``adapters/ghcr_release_validator.py``).
    """

    version: str
    artifact_type: str
    image: str | None = None
    digest: str | None = None


@dataclass(frozen=True)
class DeploymentResult:
    """The engine's entire output - success or failure, per its own
    fourth and final responsibility. Not persisted anywhere.

    ``artifact`` defaults to ``None`` so existing hand-constructed
    ``DeploymentResult(...)`` call sites (tests, mainly) that predate
    ``ReleaseArtifact`` keep working unchanged - a real call through
    ``DeploymentEngine.deploy()`` always populates it (resolving to
    ``None`` already raises ``ReleaseNotFoundError`` before a
    ``DeploymentResult`` is ever built - see ``service.py``)."""

    release_version: str
    matched_device_count: int
    published: bool
    artifact: ReleaseArtifact | None = None
