"""Tests for jetstan_agent.service_unit."""

from jetstan_agent.service_unit import ServiceUnitConfig, render_unit_file

_CONFIG = ServiceUnitConfig(
    exec_start="/opt/jetstan/venv/bin/python -m jetstan_agent run",
    user="jetstan",
    group="jetstan",
    environment_file="/etc/jetstan/agent.env",
    venv_dir="/opt/jetstan/venv",
)


def test_render_includes_exec_start_and_accounts() -> None:
    unit = render_unit_file(_CONFIG)

    assert "ExecStart=/opt/jetstan/venv/bin/python -m jetstan_agent run" in unit
    assert "User=jetstan" in unit
    assert "Group=jetstan" in unit
    assert "EnvironmentFile=/etc/jetstan/agent.env" in unit


def test_render_includes_restart_policy() -> None:
    unit = render_unit_file(_CONFIG)

    assert "Restart=always" in unit
    assert "RestartSec=5" in unit
    assert "WatchdogSec=60" in unit
    assert "StartLimitIntervalSec=120" in unit
    assert "StartLimitBurst=5" in unit


def test_render_includes_hardening_directives() -> None:
    unit = render_unit_file(_CONFIG)

    for directive in (
        "NoNewPrivileges=true",
        "ProtectSystem=strict",
        "ProtectHome=yes",
        "PrivateTmp=yes",
        "MemoryDenyWriteExecute=yes",
        "CapabilityBoundingSet=",
        "AmbientCapabilities=",
    ):
        assert directive in unit


def test_render_grants_serial_device_access_for_arduino_flashing() -> None:
    """PrivateDevices=yes would hide /dev/ttyUSB*/ttyACM* from the service
    entirely; it's deliberately not set, with dialout group membership as
    the actual access control instead (see the template's own comment)."""
    unit = render_unit_file(_CONFIG)

    assert "SupplementaryGroups=dialout" in unit
    assert "PrivateDevices=yes" not in unit.splitlines()


def test_render_carves_out_venv_from_protect_system() -> None:
    unit = render_unit_file(_CONFIG)
    assert "ReadWritePaths=/opt/jetstan/venv" in unit


def test_render_enables_boot_start() -> None:
    unit = render_unit_file(_CONFIG)
    assert "WantedBy=multi-user.target" in unit


def test_render_respects_custom_values() -> None:
    config = ServiceUnitConfig(
        exec_start=_CONFIG.exec_start,
        user=_CONFIG.user,
        group=_CONFIG.group,
        environment_file=_CONFIG.environment_file,
        venv_dir=_CONFIG.venv_dir,
        restart_sec=10,
        watchdog_sec=30,
        start_limit_interval_sec=60,
        start_limit_burst=3,
    )

    unit = render_unit_file(config)

    assert "RestartSec=10" in unit
    assert "WatchdogSec=30" in unit
    assert "StartLimitIntervalSec=60" in unit
    assert "StartLimitBurst=3" in unit
