"""Persistence for batch reassignment.

One function, one atomic unit of work: move ``devices.current_batch_id``
and append the matching ``batch_assignments`` row together, or neither.
Touches a column on ``devices`` directly here rather than routing back
through ``provisioning/repository.py`` (which otherwise owns all
``devices`` access): this mirrors the existing precedent in
``provisioning/repository.py``'s own ``allocate_serial_number``, which
likewise updates a column on ``deployment_groups`` - a table it doesn't
"own" either - because it's part of one, single-purpose atomic
operation, not general device management (which stays exclusively in
``provisioning/repository.py``).

Uses ``conn.transaction()`` explicitly - the documented escape hatch
from ``db/connection.py``'s own docstring for the rare operation that
needs more than the pool's per-checkout ``autocommit=True``.
"""

from __future__ import annotations

from psycopg_pool import AsyncConnectionPool


async def record_assignment(
    pool: AsyncConnectionPool,
    *,
    device_uuid: str,
    from_batch_id: int,
    to_batch_id: int,
) -> None:
    async with pool.connection() as conn:
        async with conn.transaction():
            await conn.execute(
                "UPDATE devices SET current_batch_id = %s WHERE device_uuid = %s",
                (to_batch_id, device_uuid),
            )
            await conn.execute(
                "INSERT INTO batch_assignments (device_uuid, from_batch_id, to_batch_id) "
                "VALUES (%s, %s, %s)",
                (device_uuid, from_batch_id, to_batch_id),
            )
