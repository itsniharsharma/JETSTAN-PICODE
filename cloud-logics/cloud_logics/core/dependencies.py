"""Dependency-injection providers.

FastAPI's ``Depends(...)`` is the DI mechanism for this service:
routes declare what they need and get it handed to them, rather than
reaching for module-level globals themselves. Every provider here just
hands back something ``main.py``'s lifespan already built and attached
to ``app.state`` - no business logic, only wiring.
"""

from __future__ import annotations

from fastapi import Request
from psycopg_pool import AsyncConnectionPool

from cloud_logics.config.settings import AppConfig, PostgresConfig


def get_app_config(request: Request) -> AppConfig:
    return request.app.state.app_config


def get_postgres_config(request: Request) -> PostgresConfig:
    return request.app.state.postgres_config


def get_db_pool(request: Request) -> AsyncConnectionPool:
    return request.app.state.db_pool
