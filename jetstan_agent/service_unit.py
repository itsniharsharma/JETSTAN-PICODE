"""Renders the packaged systemd unit template into a concrete unit file."""

from __future__ import annotations

from dataclasses import dataclass
from importlib.resources import files

_TEMPLATE_PACKAGE = "jetstan_agent.templates"
_TEMPLATE_NAME = "jetstan-agent.service.template"

DEFAULT_RESTART_SEC = 5
DEFAULT_WATCHDOG_SEC = 60
DEFAULT_START_LIMIT_INTERVAL_SEC = 120
DEFAULT_START_LIMIT_BURST = 5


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
