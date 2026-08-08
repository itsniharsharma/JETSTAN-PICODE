"""Logging configuration for the Jetstan Agent.

Centralizing setup here means every module can simply call
``logging.getLogger(__name__)`` and inherit consistent formatting,
without any module configuring handlers itself.
"""

from __future__ import annotations

import logging

from jetstan_agent.config import get_log_level

_LOG_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


def configure_logging() -> None:
    """Configure the root logger. Must be called once, at process startup."""
    level_name = get_log_level()
    level = logging.getLevelName(level_name)
    if not isinstance(level, int):
        level = logging.INFO

    logging.basicConfig(level=level, format=_LOG_FORMAT, datefmt=_DATE_FORMAT)
