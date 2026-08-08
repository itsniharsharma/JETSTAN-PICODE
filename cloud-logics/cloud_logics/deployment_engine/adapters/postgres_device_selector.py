"""PostgreSQL-backed Device Selection Engine - implements ``DeviceSelectorPort``.

Queries ``devices`` directly with its own SQL rather than importing
``provisioning.repository``'s query functions: that would create a
Python-level import between ``deployment_engine`` and ``provisioning``,
two independent business modules. The cost is that this file and
``provisioning/repository.py`` both need to agree on ``devices``'
column names (``division``, ``subdivision``, ``model``,
``current_batch_id``) without sharing code - a small, deliberate trade
of minor schema-knowledge duplication for keeping each module's
persistence adapter self-contained, the same trade
``batch_assignments/repository.py`` already made for the same reason
(see its own docstring).

Filters are composable with AND only, matching ``domain.py``'s
``DeploymentFilters`` (OR/NOT were never asked for).

``batch`` matches a device's *current* batch (``current_batch_id``,
Module 2's mutable operational batch - see
``provisioning/repository.py``'s ``Device.current_batch_id``), not its
immutable manufacturing batch: targeting a deployment is an operational
decision about where a device is *now*, not where it was built.
"""

from __future__ import annotations

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from cloud_logics.deployment_engine.domain import DeploymentFilters, MatchedDevice

_BASE_QUERY = (
    "SELECT d.device_uuid, d.serial_number FROM devices d "
    "LEFT JOIN deployment_groups cb ON cb.id = d.current_batch_id"
)


def build_query(filters: DeploymentFilters) -> tuple[str, list[object]]:
    """Pure SQL-and-params builder - no database, no I/O, directly
    testable without mocking psycopg (see
    tests/test_postgres_device_selector.py). Kept separate from
    ``find_matching`` below specifically so the composable-AND-filter
    logic can be verified on its own.
    """
    conditions: list[str] = []
    params: list[object] = []

    if filters.batch is not None:
        conditions.append("cb.name = %s")
        params.append(filters.batch)
    if filters.division is not None:
        conditions.append("d.division = %s")
        params.append(filters.division)
    if filters.subdivision is not None:
        conditions.append("d.subdivision = %s")
        params.append(filters.subdivision)
    if filters.model is not None:
        conditions.append("d.model = %s")
        params.append(filters.model)
    if filters.manufactured_after is not None:
        conditions.append("d.created_at >= %s")
        params.append(filters.manufactured_after)

    # DeploymentFilters.is_empty() is checked by service.py before this
    # ever runs (see service.py's own docstring) - conditions is never
    # empty in practice, but building a valid, unfiltered query if it
    # somehow were is still correct, not a crash.
    if not conditions:
        return _BASE_QUERY, params

    return f"{_BASE_QUERY} WHERE {' AND '.join(conditions)}", params


class PostgresDeviceSelector:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def find_matching(self, filters: DeploymentFilters) -> list[MatchedDevice]:
        query, params = build_query(filters)

        async with self._pool.connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cur:
                await cur.execute(query, params)
                rows = await cur.fetchall()

        return [
            MatchedDevice(device_uuid=str(row["device_uuid"]), serial_number=row["serial_number"])
            for row in rows
        ]
