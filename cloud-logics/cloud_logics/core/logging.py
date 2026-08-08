"""Structured logging for the Control Plane.

Every log line is one JSON object on stdout - timestamp, level, logger
name, message. No ``print()`` anywhere in this service. Plain stdout,
not a file or a specific log-shipping SDK, because that's what both
``uvicorn`` locally and a future Lambda runtime already capture on
their own - this only controls the *shape* of each line.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone


class _JSONFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload)


def configure_logging(level: str) -> None:
    """Install the structured formatter on the root logger.

    Replaces any existing handlers rather than adding to them, so this
    is safe to call exactly once at startup (see ``main.py``'s
    lifespan) without producing duplicate log lines.
    """
    handler = logging.StreamHandler(stream=sys.stdout)
    handler.setFormatter(_JSONFormatter())

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level)
