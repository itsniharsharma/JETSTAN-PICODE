"""PostgreSQL connection-pool management.

Owns exactly one responsibility: opening, holding, and closing an async
connection pool to PostgreSQL. No tables, no queries, no ORM - this
phase proves connectivity only (see ``core/dependencies.py``'s
``get_db_pool`` and ``api/health.py``'s ``/health/database``).
"""

from __future__ import annotations

import logging

from psycopg_pool import AsyncConnectionPool

from cloud_logics.config.settings import PostgresConfig

logger = logging.getLogger(__name__)

# Deliberately small and fixed rather than another env var to tune: this
# phase has no real query traffic yet, and exposing a pool-sizing knob
# before there's a workload to size it against is speculative.
_POOL_MIN_SIZE = 1
_POOL_MAX_SIZE = 10


def create_pool(config: PostgresConfig) -> AsyncConnectionPool:
    """Build a connection pool from configuration. Does not connect yet.

    ``open=False`` here, connecting is a separate step (``open_pool``)
    so application startup controls exactly when the first real network
    call to PostgreSQL happens, instead of it happening implicitly at
    import time.

    ``autocommit=True`` on every pooled connection: each repository
    function (see ``deployment_groups/repository.py``,
    ``provisioning/repository.py``) issues one statement per
    connection checkout and expects it durably committed on return,
    with no code left to remember an explicit ``conn.commit()``. The
    rare operation that genuinely needs several statements to succeed
    or fail together opens its own explicit ``conn.transaction()``
    block, which works the same regardless of this default.
    """
    return AsyncConnectionPool(
        conninfo=config.conninfo,
        min_size=_POOL_MIN_SIZE,
        max_size=_POOL_MAX_SIZE,
        open=False,
        kwargs={"autocommit": True},
    )


async def open_pool(pool: AsyncConnectionPool) -> None:
    """Start the pool connecting in the background.

    ``wait=False`` on purpose: if PostgreSQL happens to be unreachable
    right now, the service still starts. ``GET /health`` (process is
    up) and ``GET /health/database`` (PostgreSQL is reachable) are
    deliberately independent facts - a database outage should be
    something this service can report, not something that prevents it
    from running at all.
    """
    await pool.open(wait=False)
    logger.info("PostgreSQL connection pool started.")


async def close_pool(pool: AsyncConnectionPool) -> None:
    await pool.close()
    logger.info("PostgreSQL connection pool closed.")


async def check_connection(pool: AsyncConnectionPool) -> bool:
    """True if a trivial round-trip query succeeds, False otherwise.

    The one and only query anywhere in this service. Broad
    ``except Exception`` is deliberate here: a health check's job is to
    report failure, not to raise one, regardless of whether PostgreSQL
    is down, unreachable, or misconfigured.
    """
    try:
        async with pool.connection() as conn:
            await conn.execute("SELECT 1")
        return True
    except Exception:
        logger.exception("PostgreSQL health check failed.")
        return False
