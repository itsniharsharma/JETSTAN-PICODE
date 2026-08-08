"""The provisioning workflow itself.

Ties together deployment-group validation, hardware-fingerprint
deduplication, serial allocation, and persistence - the orchestration
``api/devices.py`` calls into. This is the one place that encodes the
actual rules from the architecture design:

1. The deployment group must exist.
2. A hardware fingerprint that's already provisioned returns its
   existing identity - it never creates a second device.
3. Otherwise, allocate the next serial in the group and persist a new
   device.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from typing import Any

from psycopg_pool import AsyncConnectionPool

from cloud_logics.deployment_groups.repository import get_group_by_name
from cloud_logics.provisioning.fingerprint import compute_identity_hash
from cloud_logics.provisioning.repository import (
    Device,
    DeviceAlreadyExistsError,
    allocate_serial_number,
    create_device,
    get_device_by_identity_hash,
)
from cloud_logics.provisioning.serial import format_serial

logger = logging.getLogger(__name__)

_SCHEMA_VERSION = 1


class DeploymentGroupNotFoundError(RuntimeError):
    """Raised when provisioning names a deployment group that doesn't exist."""


@dataclass(frozen=True)
class ProvisionResult:
    device: Device
    created: bool
    """True if this call created the device; False if it already existed
    (see api/devices.py, which turns this into 201 vs. 200)."""


async def provision_device(
    pool: AsyncConnectionPool,
    *,
    deployment_group: str,
    hardware_fingerprint: dict[str, Any],
    agent_version: str,
    division: str | None = None,
    subdivision: str | None = None,
    model: str | None = None,
    factory_id: str | None = None,
) -> ProvisionResult:
    group = await get_group_by_name(pool, deployment_group)
    if group is None:
        raise DeploymentGroupNotFoundError(deployment_group)

    identity_hash = compute_identity_hash(hardware_fingerprint)

    existing = await get_device_by_identity_hash(pool, identity_hash)
    if existing is not None:
        if existing.deployment_group_name != deployment_group:
            # Not an error (see this module's docstring, rule 2: the
            # existing identity always wins) - just worth an operator
            # knowing about, since it means this physical device was
            # provisioned into a different group than what was just
            # requested.
            logger.warning(
                "Device %s re-provisioning requested group '%s' but is "
                "already provisioned in '%s' - returning existing identity.",
                existing.device_uuid,
                deployment_group,
                existing.deployment_group_name,
            )
        return ProvisionResult(device=existing, created=False)

    serial = await allocate_serial_number(pool, group.id)
    serial_number = format_serial(group.name, serial)

    try:
        device = await create_device(
            pool,
            device_uuid=str(uuid.uuid4()),
            deployment_group_id=group.id,
            serial_number=serial_number,
            identity_hash=identity_hash,
            hardware_fingerprint=hardware_fingerprint,
            agent_version=agent_version,
            schema_version=_SCHEMA_VERSION,
            division=division,
            subdivision=subdivision,
            model=model,
            factory_id=factory_id,
        )
    except DeviceAlreadyExistsError:
        # Lost a race with a concurrent provisioning request for the
        # same physical device (see repository.py's docstring on this
        # exception) - the row that won is the correct identity to
        # return, not an error to surface to this caller. The serial
        # number allocated above goes unused; an occasional skipped
        # serial is an accepted cost of not holding a lock across two
        # separate statements, not a correctness problem.
        existing = await get_device_by_identity_hash(pool, identity_hash)
        assert existing is not None  # noqa: S101 - the row that won the race must exist
        return ProvisionResult(device=existing, created=False)

    return ProvisionResult(device=device, created=True)
