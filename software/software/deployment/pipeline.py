"""This project's concrete deployment DAG.

Compile Arduino firmware, flash it, ensure this feature's own Python
dependencies are present, then start reading real sensor telemetry back
from the board (and forwarding motor speed commands to it). Adding a
future board (e.g. a custom PCB) means adding its own tasks here, with
their own ``depends_on`` - ``dag.py`` itself never needs to change.
"""

from __future__ import annotations

import logging

from software.deployment.dag import Task

logger = logging.getLogger(__name__)

_COMPILE_ARDUINO_FIRMWARE = "compile_arduino_firmware"
_FLASH_ARDUINO_FIRMWARE = "flash_arduino_firmware"
_INSTALL_PYTHON_DEPENDENCIES = "install_python_dependencies"
_START_SERIAL_TELEMETRY = "start_serial_telemetry"


def _compile_arduino_task() -> None:
    from software.arduino_updates.compiler import compile_sketch
    from software.arduino_updates.config import ArduinoConfig

    config = ArduinoConfig.from_env()
    if not config.enabled or not config.auto_compile:
        return

    result = compile_sketch(config)
    if result.skipped:
        logger.info("Arduino compile skipped: source unchanged since the last build.")
    else:
        logger.info("Arduino compile produced new firmware: %s", result.hex_path)


def _flash_arduino_task() -> None:
    from software.arduino_updates import check_and_flash
    from software.arduino_updates.config import ArduinoConfig
    from software.sensors.motor_control import clear_pending_command

    config = ArduinoConfig.from_env()
    result = check_and_flash(config)

    if not result.flashed:
        logger.info("Arduino flash skipped: %s", result.detail)
        return

    logger.info("Arduino flash performed (%s).", result.detail)
    # A real flash resets the board's RAM to the freshly-compiled
    # firmware's own boot default - a motor command written before this
    # flash must not be replayed by start_serial_telemetry (the next
    # task) onto that fresh boot, silently overriding it. Not needed on
    # the skip path above: nothing on the board changed, so whatever was
    # last commanded is still consistent with what's actually running.
    clear_pending_command(config.state_dir)


def _install_python_dependencies_task() -> None:
    from software.arduino_updates.config import ArduinoConfig
    from software.deployment.dependencies import ensure_pyserial_installed

    config = ArduinoConfig.from_env()
    if not config.enabled:
        return
    ensure_pyserial_installed()


def _start_serial_telemetry_task() -> None:
    from software.arduino_updates.config import ArduinoConfig
    from software.arduino_updates.discovery import resolve_port
    from software.sensors.serial_telemetry import start_serial_telemetry

    config = ArduinoConfig.from_env()
    if not config.enabled:
        return
    port = resolve_port(config.port)
    start_serial_telemetry(port, config.baud, config.state_dir)


def build_pipeline() -> list[Task]:
    """Build this project's deployment task graph."""
    return [
        Task(name=_COMPILE_ARDUINO_FIRMWARE, run=_compile_arduino_task, critical=True),
        Task(
            name=_FLASH_ARDUINO_FIRMWARE,
            run=_flash_arduino_task,
            depends_on=(_COMPILE_ARDUINO_FIRMWARE,),
            critical=True,
        ),
        # Runtime-installed, not pinned in pyproject.toml: only devices
        # that actually enable Arduino/sensor support ever need it - see
        # dependencies.py's docstring.
        Task(
            name=_INSTALL_PYTHON_DEPENDENCIES, run=_install_python_dependencies_task, critical=True
        ),
        Task(
            name=_START_SERIAL_TELEMETRY,
            run=_start_serial_telemetry_task,
            depends_on=(_FLASH_ARDUINO_FIRMWARE, _INSTALL_PYTHON_DEPENDENCIES),
            critical=False,
        ),
    ]
