"""This project's concrete deployment DAG.

Root the DAG in environment reconciliation and validation
(``bootstrap.py``) before anything hardware-facing runs, then compile
Arduino firmware, flash/verify it, and start reading real sensor
telemetry back from the board (and forwarding motor speed commands to
it). Adding a future board (e.g. a custom PCB) means adding its own
tasks here, with their own ``depends_on`` - ``dag.py`` itself never
needs to change.

``bootstrap_environment`` and ``validate_environment`` are both
``critical=True``: a failure in either blocks every downstream task
(compile, flash, telemetry) via ``dag.py``'s existing critical-failure
propagation - a half-provisioned host must never silently proceed to
flash firmware or report itself operational. Nothing in this file sends
ARM, TEST or RUN itself. The one deliberate exception to "motor activation
is human-invoked" is opt-in per device: with MOTOR_AUTO_RUN_PERCENT set
in agent.env, start_serial_telemetry runs the motor continuously once
the link is up (see ``motor_control.auto_run_percent_from_env``) - so on
such a device, a deploy or restart DOES start the motor.
"""

from __future__ import annotations

import logging

from software.deployment.dag import Task

logger = logging.getLogger(__name__)

_BOOTSTRAP_ENVIRONMENT = "bootstrap_environment"
_VALIDATE_ENVIRONMENT = "validate_environment"
_COMPILE_ARDUINO_FIRMWARE = "compile_arduino_firmware"
_VERIFY_OR_FLASH_ARDUINO = "verify_or_flash_arduino"
_START_SERIAL_TELEMETRY = "start_serial_telemetry"


def _bootstrap_environment_task() -> str:
    from software.arduino_updates.config import ArduinoConfig
    from software.deployment.bootstrap import bootstrap_environment

    config = ArduinoConfig.from_env()
    result = bootstrap_environment(config)
    return result.detail


def _validate_environment_task() -> str:
    from software.arduino_updates.config import ArduinoConfig
    from software.deployment.bootstrap import validate_environment

    config = ArduinoConfig.from_env()
    result = validate_environment(config)
    return result.detail


def _compile_arduino_task() -> str:
    from software.arduino_updates.compiler import compile_sketch
    from software.arduino_updates.config import ArduinoConfig

    config = ArduinoConfig.from_env()
    if not config.enabled or not config.auto_compile:
        return "skipped: disabled"

    result = compile_sketch(config)
    if result.skipped:
        return "skipped: source unchanged"
    return f"compiled: {result.hex_path}"


def _verify_or_flash_arduino_task() -> str:
    from software.arduino_updates import check_and_flash
    from software.arduino_updates.config import ArduinoConfig
    from software.sensors.motor_control import clear_pending_command

    config = ArduinoConfig.from_env()
    result = check_and_flash(config)

    if not result.flashed:
        return f"skipped: {result.detail}"

    # A real flash resets the board's RAM to the freshly-compiled
    # firmware's own boot default - a motor command written before this
    # flash must not be replayed by start_serial_telemetry (the next
    # task) onto that fresh boot, silently overriding it. Not needed on
    # the skip path above: nothing on the board changed, so whatever was
    # last commanded is still consistent with what's actually running.
    clear_pending_command(config.state_dir)
    return f"flashed+verified: {result.detail}"


def _start_serial_telemetry_task() -> None:
    from software.arduino_updates.config import ArduinoConfig
    from software.arduino_updates.discovery import resolve_port
    from software.sensors.motor_control import auto_run_percent_from_env
    from software.sensors.serial_telemetry import start_serial_telemetry

    config = ArduinoConfig.from_env()
    if not config.enabled:
        return
    port = resolve_port(config.port)
    start_serial_telemetry(
        port, config.baud, config.state_dir, auto_run_percent=auto_run_percent_from_env()
    )


def build_pipeline() -> list[Task]:
    """Build this project's deployment task graph."""
    return [
        Task(name=_BOOTSTRAP_ENVIRONMENT, run=_bootstrap_environment_task, critical=True),
        Task(
            name=_VALIDATE_ENVIRONMENT,
            run=_validate_environment_task,
            depends_on=(_BOOTSTRAP_ENVIRONMENT,),
            critical=True,
        ),
        Task(
            name=_COMPILE_ARDUINO_FIRMWARE,
            run=_compile_arduino_task,
            depends_on=(_VALIDATE_ENVIRONMENT,),
            critical=True,
        ),
        Task(
            name=_VERIFY_OR_FLASH_ARDUINO,
            run=_verify_or_flash_arduino_task,
            depends_on=(_COMPILE_ARDUINO_FIRMWARE,),
            critical=True,
        ),
        Task(
            name=_START_SERIAL_TELEMETRY,
            run=_start_serial_telemetry_task,
            depends_on=(_VERIFY_OR_FLASH_ARDUINO,),
            critical=False,
        ),
    ]
