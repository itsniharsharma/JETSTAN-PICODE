"""ASGI application entry point.

``app`` is a plain FastAPI instance - the same object ``uvicorn`` runs
locally today, and (unmodified) the same object a future
``Mangum(app)`` wrapper would hand to AWS Lambda tomorrow. Nothing
below is business logic; this file only wires together configuration,
logging, the database pool's lifecycle, and whichever routers exist so
far.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI
from psycopg_pool import AsyncConnectionPool

from cloud_logics.api.batches import router as batches_router
from cloud_logics.api.deploy import router as deploy_router
from cloud_logics.api.deployment_groups import router as deployment_groups_router
from cloud_logics.api.devices import router as devices_router
from cloud_logics.api.health import router as health_router
from cloud_logics.batch_assignments.schema import ensure_schema as ensure_batch_assignments_schema
from cloud_logics.config.settings import AppConfig, PostgresConfig
from cloud_logics.core.errors import handle_unexpected_error
from cloud_logics.core.logging import configure_logging
from cloud_logics.db.connection import close_pool, create_pool, open_pool
from cloud_logics.deployment_groups.schema import ensure_schema as ensure_deployment_groups_schema
from cloud_logics.provisioning.schema import ensure_schema as ensure_devices_schema

logger = logging.getLogger(__name__)

# Deliberately short, and distinct from the pool's own default
# acquisition timeout: if PostgreSQL is unreachable, startup (and every
# TestClient-driven test's lifespan) should fail this fast, not block
# for the pool's much longer default while it keeps retrying in the
# background (see open_pool's wait=False).
_SCHEMA_BOOTSTRAP_TIMEOUT_SECONDS = 2.0


async def _ensure_schema(pool: AsyncConnectionPool) -> None:
    """Best-effort schema bootstrap - never fatal.

    If PostgreSQL is unreachable at startup (see open_pool's own
    wait=False), this simply can't run yet; the provisioning endpoints
    will fail with a clear database error until connectivity (and
    schema) exist, which is the same "DB-down is observable, not
    fatal" principle GET /health/database already relies on. Order
    matters: devices.deployment_group_id references deployment_groups,
    and batch_assignments references both devices and deployment_groups -
    each must exist before the next one's foreign keys can be created.

    No entry here for deployment_engine: it owns no table of its own
    (v1 persists nothing - see deployment_engine/domain.py's own
    docstring) and only ever reads devices/deployment_groups, both
    already bootstrapped above.
    """
    try:
        async with pool.connection(timeout=_SCHEMA_BOOTSTRAP_TIMEOUT_SECONDS) as conn:
            await ensure_deployment_groups_schema(conn)
            await ensure_devices_schema(conn)
            await ensure_batch_assignments_schema(conn)
        logger.info("Schema bootstrap complete.")
    except Exception:
        logger.exception("Schema bootstrap failed - PostgreSQL may be unreachable at startup.")


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    app_config = AppConfig.from_env()
    configure_logging(app_config.log_level)

    postgres_config = PostgresConfig.from_env()
    pool = create_pool(postgres_config)
    await open_pool(pool)
    await _ensure_schema(pool)

    app.state.app_config = app_config
    app.state.postgres_config = postgres_config
    app.state.db_pool = pool

    logger.info("cloud-logics Control Plane started.")
    try:
        yield
    finally:
        await close_pool(pool)
        logger.info("cloud-logics Control Plane stopped.")


def create_app() -> FastAPI:
    app = FastAPI(title="Jetstan Control Plane", lifespan=_lifespan)
    app.add_exception_handler(Exception, handle_unexpected_error)
    app.include_router(health_router)
    app.include_router(deployment_groups_router)
    app.include_router(devices_router)
    app.include_router(batches_router)
    app.include_router(deploy_router)
    return app


app = create_app()
