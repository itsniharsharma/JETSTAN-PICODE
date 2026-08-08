"""Persistence for devices.

Raw parameterized SQL via psycopg, no ORM - matches the rest of this
service. Three operations, each mapping directly to one step of the
provisioning workflow (see ``service.py``): look up by identity hash
(dedup check), atomically allocate the next serial within a group, and
insert the new row.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool


class DeviceAlreadyExistsError(RuntimeError):
    """Raised on a concurrent duplicate insert (same identity_hash).

    Distinct from the ordinary "already provisioned" path in
    ``service.py`` (which checks first, then inserts): this is the
    race window between that check and the insert - two devices
    provisioning with the same hardware fingerprint at the same instant
    could both pass the check before either commits. The UNIQUE
    constraint on ``identity_hash`` is the real source of truth here;
    this exception just gives ``service.py`` a way to recover from
    losing that race by re-fetching the row the other request created.
    """


@dataclass(frozen=True)
class Device:
    device_uuid: str
    deployment_group_id: int
    deployment_group_name: str
    serial_number: str
    identity_hash: str
    hardware_fingerprint: dict[str, Any]
    agent_version: str
    schema_version: int
    created_at: datetime
    # Manufacturing metadata (Phase 2) - mutable, describes where/how this
    # device was built, never part of its identity (see fingerprint.py's
    # docstring: identity_hash is derived from hardware_fingerprint alone).
    # Defaulted to None, not required: rows created before this field
    # existed, and any caller that never supplies them, both stay valid.
    division: str | None = None
    subdivision: str | None = None
    model: str | None = None
    factory_id: str | None = None
    # Phase 2: the device's *current* operational batch - mutable, unlike
    # deployment_group_id/deployment_group_name above (the immutable
    # manufacturing batch, set once at provisioning and never updated by
    # any code path in this project). Starts equal to deployment_group_id
    # (see create_device's INSERT) and only ever changes via
    # batch_assignments.service.assign_device.
    current_batch_id: int | None = None
    current_batch_name: str | None = None


def _row_to_device(row: dict) -> Device:
    return Device(
        device_uuid=str(row["device_uuid"]),
        deployment_group_id=row["deployment_group_id"],
        deployment_group_name=row["deployment_group_name"],
        serial_number=row["serial_number"],
        identity_hash=row["identity_hash"],
        hardware_fingerprint=row["hardware_fingerprint"],
        agent_version=row["agent_version"],
        schema_version=row["schema_version"],
        created_at=row["created_at"],
        division=row["division"],
        subdivision=row["subdivision"],
        model=row["model"],
        factory_id=row["factory_id"],
        current_batch_id=row["current_batch_id"],
        current_batch_name=row["current_batch_name"],
    )


_SELECT_COLUMNS = """
    d.device_uuid, d.deployment_group_id, g.name AS deployment_group_name,
    d.serial_number, d.identity_hash, d.hardware_fingerprint,
    d.agent_version, d.schema_version, d.created_at,
    d.division, d.subdivision, d.model, d.factory_id,
    d.current_batch_id, cb.name AS current_batch_name
"""

# Shared by every device lookup below - g resolves the immutable
# manufacturing batch's name, cb (LEFT JOIN, not JOIN) resolves the
# current batch's name. LEFT JOIN rather than JOIN: current_batch_id is
# nullable at the column level (see schema.py) for a database that
# hasn't run this module's backfill yet - a lookup must still return the
# device, with current_batch_name simply absent, not disappear from a
# JOIN entirely.
_FROM_CLAUSE = """
    FROM devices d
    JOIN deployment_groups g ON g.id = d.deployment_group_id
    LEFT JOIN deployment_groups cb ON cb.id = d.current_batch_id
"""


async def get_device_by_identity_hash(
    pool: AsyncConnectionPool, identity_hash: str
) -> Device | None:
    async with pool.connection() as conn:
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                f"SELECT {_SELECT_COLUMNS} {_FROM_CLAUSE} WHERE d.identity_hash = %s",
                (identity_hash,),
            )
            row = await cur.fetchone()

    return _row_to_device(row) if row is not None else None


async def get_device_by_serial_number(
    pool: AsyncConnectionPool, serial_number: str
) -> Device | None:
    """Backs `jetstan batch assign` (see batch_assignments/service.py) -
    serial_number, not device_uuid, is what a human on the factory floor
    actually has in hand."""
    async with pool.connection() as conn:
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                f"SELECT {_SELECT_COLUMNS} {_FROM_CLAUSE} WHERE d.serial_number = %s",
                (serial_number,),
            )
            row = await cur.fetchone()

    return _row_to_device(row) if row is not None else None


async def allocate_serial_number(pool: AsyncConnectionPool, group_id: int) -> int:
    """Atomically claim the next serial number within a group.

    One ``UPDATE ... RETURNING`` statement, not a ``SELECT`` followed
    by an ``UPDATE``: Postgres's row-level locking on the ``UPDATE``
    makes this safe under concurrent provisioning from multiple
    devices in the same group, which a read-then-write pair would not
    be (see ``deployment_groups/schema.py``'s docstring for why
    ``next_serial_number`` lives on the group row at all).
    """
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "UPDATE deployment_groups SET next_serial_number = next_serial_number + 1 "
                "WHERE id = %s RETURNING next_serial_number - 1",
                (group_id,),
            )
            row = await cur.fetchone()

    return row[0]


async def create_device(
    pool: AsyncConnectionPool,
    *,
    device_uuid: str,
    deployment_group_id: int,
    serial_number: str,
    identity_hash: str,
    hardware_fingerprint: dict[str, Any],
    agent_version: str,
    schema_version: int,
    division: str | None = None,
    subdivision: str | None = None,
    model: str | None = None,
    factory_id: str | None = None,
) -> Device:
    async with pool.connection() as conn:
        try:
            async with conn.cursor() as cur:
                await cur.execute(
                    "INSERT INTO devices "
                    "(device_uuid, deployment_group_id, serial_number, identity_hash, "
                    " hardware_fingerprint, agent_version, schema_version, "
                    " division, subdivision, model, factory_id, current_batch_id) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (
                        device_uuid,
                        deployment_group_id,
                        serial_number,
                        identity_hash,
                        psycopg.types.json.Json(hardware_fingerprint),
                        agent_version,
                        schema_version,
                        division,
                        subdivision,
                        model,
                        factory_id,
                        # A device's current batch starts equal to its
                        # manufacturing batch (see Device's own docstring
                        # comment on current_batch_id) - no separate
                        # parameter needed, this INSERT is the one place
                        # that invariant is established.
                        deployment_group_id,
                    ),
                )
        except psycopg.errors.UniqueViolation as exc:
            raise DeviceAlreadyExistsError(identity_hash) from exc

    device = await get_device_by_identity_hash(pool, identity_hash)
    assert device is not None  # noqa: S101 - just inserted, must exist
    return device
