"""Ports: the interfaces ``service.py`` depends on, and nothing else.

Every adapter in ``adapters/`` implements one of these. ``service.py``
never imports psycopg, paho-mqtt, or ``urllib`` directly - only these
``Protocol``s. ``Protocol`` (structural typing), not ``abc.ABC``: an
adapter satisfies a port by having the right methods, with no explicit
base class to inherit from.

Exactly three ports for v1 - one per responsibility the engine actually
has (validate, resolve, publish). There is deliberately no repository
port for releases or deployments: nothing is persisted (see
``domain.py``'s own docstring).
"""

from __future__ import annotations

from typing import Protocol

from cloud_logics.deployment_engine.domain import (
    DeploymentFilters,
    MatchedDevice,
    ReleaseArtifact,
)


class ReleaseValidatorPort(Protocol):
    """Resolves a requested version to the concrete ``ReleaseArtifact``
    it maps to, or ``None`` if no such release exists - "does this
    release exist" is exactly "resolve() is not None", but the port can
    now also carry an image reference and immutable digest for artifact
    types that have one (Docker/GHCR - see
    adapters/ghcr_release_validator.py), not just a bare version string
    (PyPI - see adapters/pypi_release_validator.py). service.py has no
    idea *how* either answer is produced."""

    async def resolve(self, version: str) -> ReleaseArtifact | None: ...


class DeviceSelectorPort(Protocol):
    """The Device Selection Engine. Returns only what a deployment needs
    to know about a matched device (MatchedDevice)."""

    async def find_matching(self, filters: DeploymentFilters) -> list[MatchedDevice]: ...


class DeploymentPublisherPort(Protocol):
    """Publishes the deployment event - reuses the existing OTA runtime's
    own MQTT message contract (see adapters/mqtt_deployment_publisher.py);
    this port has no idea what "MQTT" even is.

    Takes the whole resolved ``ReleaseArtifact``, not just a version
    string: a Docker deployment message needs ``image``/``digest`` too
    (see mqtt_deployment_publisher.py's own docstring on the two
    distinct message shapes this produces), and this port has no
    business deciding which fields matter - that's entirely the
    adapter's call, keyed off ``artifact.artifact_type``.
    """

    async def publish(self, *, artifact: ReleaseArtifact) -> bool:
        """True if the publish succeeded, False otherwise - never
        raises, so the engine can report failure as a plain result
        value (DeploymentResult.published), not an exception it has to
        interpret."""
        ...
