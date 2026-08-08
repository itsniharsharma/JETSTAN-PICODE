"""Schema bootstrap for the ``devices`` table.

See ``deployment_groups/schema.py`` for why ``CREATE TABLE IF NOT
EXISTS`` rather than a migration tool at this stage. Depends on
``deployment_groups`` already existing (the foreign key below) - callers
must run that table's ``ensure_schema`` first (see ``main.py``'s
lifespan, which sequences them).
"""

from __future__ import annotations

from psycopg import AsyncConnection

_CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS devices (
    device_uuid UUID PRIMARY KEY,
    deployment_group_id INTEGER NOT NULL REFERENCES deployment_groups(id),
    serial_number TEXT NOT NULL UNIQUE,
    identity_hash TEXT NOT NULL UNIQUE,
    hardware_fingerprint JSONB NOT NULL,
    agent_version TEXT NOT NULL,
    schema_version INTEGER NOT NULL DEFAULT 1,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    division TEXT,
    subdivision TEXT,
    model TEXT,
    factory_id TEXT,
    current_batch_id INTEGER REFERENCES deployment_groups(id)
)
"""

# Manufacturing metadata (Phase 2): a fresh CREATE TABLE above already
# includes these columns, but a database that already had this table
# before Phase 2 needs them added explicitly. ADD COLUMN IF NOT EXISTS is
# idempotent - safe to run on every startup, matching this module's own
# "no migration tool yet" convention rather than introducing one for a
# single additive change.
_ADD_MANUFACTURING_COLUMNS_SQL = """
ALTER TABLE devices
    ADD COLUMN IF NOT EXISTS division TEXT,
    ADD COLUMN IF NOT EXISTS subdivision TEXT,
    ADD COLUMN IF NOT EXISTS model TEXT,
    ADD COLUMN IF NOT EXISTS factory_id TEXT
"""

# Batch management (Phase 2, Module 2): same idempotent-ALTER pattern as
# above, for the one column batch_assignments/service.py needs.
_ADD_CURRENT_BATCH_COLUMN_SQL = """
ALTER TABLE devices
    ADD COLUMN IF NOT EXISTS current_batch_id INTEGER REFERENCES deployment_groups(id)
"""

# A fresh CREATE TABLE (or a device created after this module's own
# create_device change) already has current_batch_id = deployment_group_id.
# A device provisioned before that change has current_batch_id = NULL
# after the ALTER above runs - this backfills it once, to the only
# correct value (its own manufacturing batch), preserving the "current
# batch starts equal to manufacturing batch" invariant for every device,
# not just ones created after this module shipped. Idempotent: the WHERE
# clause means every run after the first touches zero rows.
_BACKFILL_CURRENT_BATCH_SQL = """
UPDATE devices SET current_batch_id = deployment_group_id WHERE current_batch_id IS NULL
"""


async def ensure_schema(conn: AsyncConnection) -> None:
    await conn.execute(_CREATE_TABLE_SQL)
    await conn.execute(_ADD_MANUFACTURING_COLUMNS_SQL)
    await conn.execute(_ADD_CURRENT_BATCH_COLUMN_SQL)
    await conn.execute(_BACKFILL_CURRENT_BATCH_SQL)
