"""Tests for cloud_logics.db.connection.

Fakes stand in for AsyncConnectionPool/AsyncConnection here rather than
hitting a real PostgreSQL instance - this phase's connection.py has
exactly one behavior to verify: does a pool failure turn into
check_connection() returning False instead of raising.
"""

from __future__ import annotations

import asyncio

from cloud_logics.db.connection import check_connection


class _FakeConnection:
    async def __aenter__(self) -> "_FakeConnection":
        return self

    async def __aexit__(self, *exc_info: object) -> bool:
        return False

    async def execute(self, *_args: object, **_kwargs: object) -> None:
        return None


class _FakePool:
    def connection(self) -> _FakeConnection:
        return _FakeConnection()


class _FailingPool:
    def connection(self) -> _FakeConnection:
        raise RuntimeError("connection refused")


def test_check_connection_returns_true_on_success() -> None:
    assert asyncio.run(check_connection(_FakePool())) is True


def test_check_connection_returns_false_on_failure() -> None:
    assert asyncio.run(check_connection(_FailingPool())) is False
