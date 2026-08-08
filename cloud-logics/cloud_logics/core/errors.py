"""Centralized error handling.

One place decides what an unhandled exception looks like on the wire,
registered once against the FastAPI app (see ``main.py``), instead of
every future endpoint reinventing its own error shape.
"""

from __future__ import annotations

import logging

from fastapi import Request
from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)


async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    """Catch-all for anything a route doesn't handle itself.

    Logs the full exception server-side (structured, via the logger
    configured in ``core/logging.py``) but never leaks exception
    internals to the client - the response body is fixed and generic.
    """
    logger.exception(
        "Unhandled exception while processing %s %s", request.method, request.url.path
    )
    return JSONResponse(
        status_code=500,
        content={"error": "internal_server_error", "detail": "An unexpected error occurred."},
    )
