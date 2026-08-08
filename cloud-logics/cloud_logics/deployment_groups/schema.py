"""Schema bootstrap for the ``deployment_groups`` table.

``CREATE TABLE IF NOT EXISTS`` rather than a migration tool: this is
the first real table this service owns, and a full migration
framework (Alembic or similar) is more machinery than two tables
scoped to one workflow (provisioning) warrant right now. Called once,
at startup (see ``main.py``'s lifespan) - a real migration tool is the
right call once schema changes need history, not before.

``next_serial_number`` lives on this table (not computed from
``devices`` at read time) specifically so serial allocation can be one
atomic ``UPDATE ... RETURNING`` per group (see
``provisioning/repository.py``'s ``allocate_serial_number``) instead of
a racy ``COUNT(*)``/``MAX()`` read-then-write under concurrent
provisioning from multiple devices on a manufacturing line.
"""

from __future__ import annotations

from psycopg import AsyncConnection

_CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS deployment_groups (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    next_serial_number INTEGER NOT NULL DEFAULT 1,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""


async def ensure_schema(conn: AsyncConnection) -> None:
    await conn.execute(_CREATE_TABLE_SQL)
