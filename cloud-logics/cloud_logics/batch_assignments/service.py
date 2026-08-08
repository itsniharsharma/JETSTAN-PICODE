"""The batch-reassignment workflow itself.

The one place that encodes the actual rule from Module 2's design:

1. The device (identified by serial number) must already exist.
2. The target batch must already exist.
3. Reassigning a device to the batch it's already in is a no-op - the
   same "already there, nothing to do" contract
   ``jetstan_agent/updater.py`` already uses for a same-version OTA
   push - and never creates a redundant history row.
4. Otherwise, the reassignment and its history record happen atomically
   (see ``repository.py``'s ``record_assignment``): a crash between
   updating ``devices.current_batch_id`` and recording the transition
   must never be possible, or a device's current batch and its history
   trail could silently disagree.
"""

from __future__ import annotations

from dataclasses import dataclass

from psycopg_pool import AsyncConnectionPool

from cloud_logics.batch_assignments.repository import record_assignment
from cloud_logics.deployment_groups.repository import get_group_by_name
from cloud_logics.provisioning.repository import Device, get_device_by_serial_number


class DeviceNotFoundError(RuntimeError):
    """Raised when the named device serial number doesn't exist."""


class BatchNotFoundError(RuntimeError):
    """Raised when the named target batch doesn't exist."""


@dataclass(frozen=True)
class AssignResult:
    device: Device
    from_batch_name: str
    to_batch_name: str
    changed: bool
    """False if the device was already in the target batch - see this
    module's docstring, rule 3."""


async def assign_device(
    pool: AsyncConnectionPool, *, device_serial_number: str, to_batch_id: str
) -> AssignResult:
    device = await get_device_by_serial_number(pool, device_serial_number)
    if device is None:
        raise DeviceNotFoundError(f"Device '{device_serial_number}' does not exist.")

    target_batch = await get_group_by_name(pool, to_batch_id)
    if target_batch is None:
        raise BatchNotFoundError(f"Batch '{to_batch_id}' does not exist.")

    # Defensive fallback, not the expected path: schema.py's backfill
    # guarantees every device has a current_batch_id, so current_batch_name
    # is always populated by the time this runs against a real database.
    current_batch_name = device.current_batch_name or device.deployment_group_name
    current_batch_id = device.current_batch_id or device.deployment_group_id

    if current_batch_id == target_batch.id:
        return AssignResult(
            device=device,
            from_batch_name=current_batch_name,
            to_batch_name=target_batch.name,
            changed=False,
        )

    await record_assignment(
        pool,
        device_uuid=device.device_uuid,
        from_batch_id=current_batch_id,
        to_batch_id=target_batch.id,
    )

    updated_device = await get_device_by_serial_number(pool, device_serial_number)
    assert updated_device is not None  # noqa: S101 - just updated, must still exist

    return AssignResult(
        device=updated_device,
        from_batch_name=current_batch_name,
        to_batch_name=target_batch.name,
        changed=True,
    )
