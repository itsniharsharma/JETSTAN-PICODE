"""Persistence for deployment groups.

Raw parameterized SQL via psycopg, no ORM - matches the rest of this
service (see ``db/connection.py``'s own docstring). Only what
provisioning needs today: create a group, look one up by name. No
list, update, or delete - those aren't required by this PR and adding
them speculatively would be inventing scope ahead of a real need.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool


class DeploymentGroupAlreadyExistsError(RuntimeError):
    """Raised when creating a group whose name is already taken."""


@dataclass(frozen=True)
class DeploymentGroup:
    id: int
    name: str
    next_serial_number: int
    created_at: datetime


def _row_to_group(row: dict) -> DeploymentGroup:
    return DeploymentGroup(
        id=row["id"],
        name=row["name"],
        next_serial_number=row["next_serial_number"],
        created_at=row["created_at"],
    )


async def create_group(pool: AsyncConnectionPool, name: str) -> DeploymentGroup:
    async with pool.connection() as conn:
        try:
            async with conn.cursor(row_factory=dict_row) as cur:
                await cur.execute(
                    "INSERT INTO deployment_groups (name) VALUES (%s) "
                    "RETURNING id, name, next_serial_number, created_at",
                    (name,),
                )
                row = await cur.fetchone()
        except psycopg.errors.UniqueViolation as exc:
            raise DeploymentGroupAlreadyExistsError(name) from exc

    return _row_to_group(row)


async def list_groups(pool: AsyncConnectionPool) -> list[DeploymentGroup]:
    """Every batch, oldest first. Backs `jetstan batch list` - the one
    new read this module needed for Phase 2 (see api/batches.py)."""
    async with pool.connection() as conn:
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                "SELECT id, name, next_serial_number, created_at "
                "FROM deployment_groups ORDER BY created_at"
            )
            rows = await cur.fetchall()

    return [_row_to_group(row) for row in rows]


async def get_group_by_name(pool: AsyncConnectionPool, name: str) -> DeploymentGroup | None:
    async with pool.connection() as conn:
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                "SELECT id, name, next_serial_number, created_at "
                "FROM deployment_groups WHERE name = %s",
                (name,),
            )
            row = await cur.fetchone()

    return _row_to_group(row) if row is not None else None
