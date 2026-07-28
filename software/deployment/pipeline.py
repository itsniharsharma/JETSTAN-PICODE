"""This project's concrete deployment DAG: compile Arduino firmware, then flash it.

Adding a future board (e.g. a custom PCB) means adding its own
compile/flash tasks here, with their own ``depends_on`` - ``dag.py``
itself never needs to change.
"""

from __future__ import annotations

from software.deployment.dag import Task

_COMPILE_ARDUINO_FIRMWARE = "compile_arduino_firmware"
_FLASH_ARDUINO_FIRMWARE = "flash_arduino_firmware"


def _compile_arduino_task() -> None:
    from software.arduino_updates.compiler import compile_sketch
    from software.arduino_updates.config import ArduinoConfig

    config = ArduinoConfig.from_env()
    if not config.enabled or not config.auto_compile:
        return
    compile_sketch(config)


def _flash_arduino_task() -> None:
    from software.arduino_updates import check_and_flash

    check_and_flash()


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
    ]
