"""Enables ``python -m cloud_logics`` - runs the ASGI app under uvicorn.

Equivalent to ``uvicorn cloud_logics.main:app`` (see README.md); this
just reads host/port from the same ``AppConfig`` the app itself uses,
so both entry points agree without the port being hardcoded twice.
"""

from __future__ import annotations

import asyncio
import sys

import uvicorn

from cloud_logics.config.settings import AppConfig


def main() -> None:
    config = AppConfig.from_env()
    uv_config = uvicorn.Config("cloud_logics.main:app", host=config.host, port=config.port)
    server = uvicorn.Server(uv_config)

    if sys.platform == "win32":
        # psycopg's async pool (db/connection.py) cannot run under
        # Windows' default ProactorEventLoop - it raises on every
        # connection attempt ("Psycopg cannot use the
        # 'ProactorEventLoop' to run in async mode"). uvicorn's own
        # loop factory hardcodes ProactorEventLoop on win32 whenever
        # `uvicorn.run(...)`/`asyncio.run(...)` picks the loop for us
        # (see uvicorn.loops.asyncio.asyncio_loop_factory), and setting
        # a global event-loop *policy* doesn't override that, since
        # uvicorn passes an explicit factory rather than deferring to
        # the policy - so the server is driven manually here, on an
        # explicit SelectorEventLoop, instead of via `uvicorn.run()`.
        # This service has no dependency on Proactor-only features
        # (e.g. subprocess pipes), so the swap is safe. No-op on
        # Linux/macOS, where asyncio's default loop already works.
        loop = asyncio.SelectorEventLoop()
        try:
            asyncio.set_event_loop(loop)
            loop.run_until_complete(server.serve())
        finally:
            asyncio.set_event_loop(None)
            loop.close()
    else:
        asyncio.run(server.serve())


if __name__ == "__main__":
    main()
