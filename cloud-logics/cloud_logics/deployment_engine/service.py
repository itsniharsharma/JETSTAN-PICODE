"""The deployment engine itself.

v1 scope, exactly four responsibilities, nothing more:

1. Validate the release.
2. Resolve devices using metadata filters.
3. Publish the MQTT deployment message.
4. Return success or failure.

Deliberately not built: any form of deployment log, registry, history,
or audit trail. There is no deployment id, no ``created_by``, nothing
persisted anywhere - a call to ``deploy()`` either succeeds or raises,
and its only lasting effect is the MQTT message itself (which the
existing agent, not this module, acts on). If a deployment record ever
becomes a real requirement again, it is a new, explicitly-scoped
module - not something to quietly rebuild here.

Pure orchestration: every dependency (release validation, device
selection, MQTT publish) is injected as a Protocol-typed port (see
ports.py). This module never imports psycopg, paho-mqtt, FastAPI, or
urllib - swapping cloud-logics's host (FastAPI today, AWS Lambda or a
background worker tomorrow) never requires a change here, only which
adapters get wired up at the edge (see cloud_logics/api/deploy.py).

The engine's responsibility ends at "publish succeeded or failed" - it
never performs OTA itself. Installing, succeeding, failing, or rolling
back on-device is the existing agent's job, entirely outside this
module.
"""

from __future__ import annotations

from dataclasses import dataclass

from cloud_logics.deployment_engine.domain import DeploymentFilters, DeploymentResult
from cloud_logics.deployment_engine.errors import (
    NoFiltersProvidedError,
    NoMatchingDevicesError,
    ReleaseNotFoundError,
)
from cloud_logics.deployment_engine.ports import (
    DeploymentPublisherPort,
    DeviceSelectorPort,
    ReleaseValidatorPort,
)


@dataclass(frozen=True)
class DeploymentEngine:
    """One instance per set of wired adapters (see api/deploy.py's
    composition) - not a singleton or a module-level global."""

    release_validator: ReleaseValidatorPort
    device_selector: DeviceSelectorPort
    publisher: DeploymentPublisherPort

    async def deploy(self, *, release_version: str, filters: DeploymentFilters) -> DeploymentResult:
        artifact = await self.release_validator.resolve(release_version)
        if artifact is None:
            raise ReleaseNotFoundError(f"Release '{release_version}' is not published.")

        if filters.is_empty():
            raise NoFiltersProvidedError(
                "At least one filter (batch/division/subdivision/model/mfg-after) is required."
            )

        matched = await self.device_selector.find_matching(filters)
        if not matched:
            raise NoMatchingDevicesError("No devices match the given filters.")

        published = await self.publisher.publish(artifact=artifact)

        return DeploymentResult(
            release_version=artifact.version,
            matched_device_count=len(matched),
            published=published,
            artifact=artifact,
        )
