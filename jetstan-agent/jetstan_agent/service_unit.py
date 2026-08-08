"""Renders the packaged systemd unit template into a concrete unit file."""

from __future__ import annotations

from dataclasses import dataclass
from importlib.resources import files

_TEMPLATE_PACKAGE = "jetstan_agent.templates"
_TEMPLATE_NAME = "jetstan-agent.service.template"

DEFAULT_RESTART_SEC = 5
DEFAULT_WATCHDOG_SEC = 60
DEFAULT_START_LIMIT_INTERVAL_SEC = 120
# Comfortably above supervisor.py's own ATTEMPT_THRESHOLD (3): if a bad
# release fails near-instantly (e.g. an import error), systemd must not
# exhaust its own restart budget before the supervisor's rollback logic
# gets to run 3 times. 8 x RestartSec=5 = 40s minimum, safely inside the
# 120s window either way.
DEFAULT_START_LIMIT_BURST = 8


@dataclass(frozen=True)
class ServiceUnitConfig:
    """Values substituted into the systemd unit template."""

    exec_start: str
    user: str
    group: str
    environment_file: str
    venv_dir: str
    restart_sec: int = DEFAULT_RESTART_SEC
    watchdog_sec: int = DEFAULT_WATCHDOG_SEC
    start_limit_interval_sec: int = DEFAULT_START_LIMIT_INTERVAL_SEC
    start_limit_burst: int = DEFAULT_START_LIMIT_BURST


def render_unit_file(config: ServiceUnitConfig) -> str:
    """Render the systemd unit file content for the given configuration."""
    template = files(_TEMPLATE_PACKAGE).joinpath(_TEMPLATE_NAME).read_text()
    return template.format(
        exec_start=config.exec_start,
        user=config.user,
        group=config.group,
        environment_file=config.environment_file,
        venv_dir=config.venv_dir,
        restart_sec=config.restart_sec,
        watchdog_sec=config.watchdog_sec,
        start_limit_interval_sec=config.start_limit_interval_sec,
        start_limit_burst=config.start_limit_burst,
    )
