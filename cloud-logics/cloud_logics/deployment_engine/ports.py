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

from cloud_logics.deployment_engine.domain import DeploymentFilters, MatchedDevice


class ReleaseValidatorPort(Protocol):
    """Answers "does this release actually exist" - today that means
    "is it published on PyPI" (see adapters/pypi_release_validator.py),
    but service.py has no idea that's how the answer is produced."""

    async def release_exists(self, version: str) -> bool: ...


class DeviceSelectorPort(Protocol):
    """The Device Selection Engine. Returns only what a deployment needs
    to know about a matched device (MatchedDevice)."""

    async def find_matching(self, filters: DeploymentFilters) -> list[MatchedDevice]: ...


class DeploymentPublisherPort(Protocol):
    """Publishes the deployment event - reuses the existing OTA runtime's
    own MQTT message contract (see adapters/mqtt_deployment_publisher.py);
    this port has no idea what "MQTT" even is."""

    async def publish(self, *, release_version: str) -> bool:
        """True if the publish succeeded, False otherwise - never
        raises, so the engine can report failure as a plain result
        value (DeploymentResult.published), not an exception it has to
        interpret."""
        ...
