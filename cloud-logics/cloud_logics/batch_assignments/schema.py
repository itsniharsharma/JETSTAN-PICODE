"""Schema bootstrap for the ``batch_assignments`` table.

The append-only history trail behind ``devices.current_batch_id``.
Depends on both ``devices`` and ``deployment_groups`` already existing
(both foreign keys below) - callers must run those tables' own
``ensure_schema`` first (see ``main.py``'s lifespan, which sequences
all three).

Append-only by convention, not by a database constraint: nothing in
this codebase ever issues an ``UPDATE`` or ``DELETE`` against this
table (see ``repository.py``'s ``record_assignment``, its only writer) -
the same "the code simply never does it" discipline this project
already relies on elsewhere, rather than reaching for a ``REVOKE``
grant this early (see ``deployment_groups/schema.py``'s own "no
migration tool yet" rationale for the same kind of deliberately-simple
choice).
"""

from __future__ import annotations

from psycopg import AsyncConnection

_CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS batch_assignments (
    id SERIAL PRIMARY KEY,
    device_uuid UUID NOT NULL REFERENCES devices(device_uuid),
    from_batch_id INTEGER NOT NULL REFERENCES deployment_groups(id),
    to_batch_id INTEGER NOT NULL REFERENCES deployment_groups(id),
    assigned_at TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""


async def ensure_schema(conn: AsyncConnection) -> None:
    await conn.execute(_CREATE_TABLE_SQL)
