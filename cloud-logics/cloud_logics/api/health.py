"""Health endpoints - the only API surface this phase implements.

Two deliberately independent checks:

- ``GET /health`` - is the process up at all.
- ``GET /health/database`` - can it currently reach PostgreSQL.

Kept separate rather than folded into one, so a PostgreSQL outage is
observable as its own fact instead of making the whole service look
down.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from psycopg_pool import AsyncConnectionPool

from cloud_logics.core.dependencies import get_db_pool
from cloud_logics.db.connection import check_connection

router = APIRouter(tags=["health"])


@router.get("/health")
async def health() -> dict[str, str]:
    return {"status": "healthy"}


@router.get("/health/database")
async def health_database(
    pool: AsyncConnectionPool = Depends(get_db_pool),
) -> JSONResponse:
    if await check_connection(pool):
        return JSONResponse(status_code=200, content={"status": "healthy"})
    return JSONResponse(status_code=503, content={"status": "unhealthy"})
