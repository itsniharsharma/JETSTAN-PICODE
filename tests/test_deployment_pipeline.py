"""Tests for software.deployment.pipeline."""

from __future__ import annotations

from software.deployment.pipeline import build_pipeline


def test_build_pipeline_declares_compile_before_flash() -> None:
    tasks = {task.name: task for task in build_pipeline()}

    assert "compile_arduino_firmware" in tasks
    assert "flash_arduino_firmware" in tasks
    assert tasks["flash_arduino_firmware"].depends_on == ("compile_arduino_firmware",)
    assert tasks["compile_arduino_firmware"].depends_on == ()


def test_compile_task_delegates_to_compile_sketch_when_enabled(mocker) -> None:
    config = mocker.Mock(enabled=True, auto_compile=True)
    mocker.patch(
        "software.arduino_updates.config.ArduinoConfig.from_env", return_value=config
    )
    compile_sketch = mocker.patch("software.arduino_updates.compiler.compile_sketch")

    tasks = {task.name: task for task in build_pipeline()}
    tasks["compile_arduino_firmware"].run()

    compile_sketch.assert_called_once_with(config)


def test_compile_task_is_a_no_op_when_disabled(mocker) -> None:
    config = mocker.Mock(enabled=False, auto_compile=True)
    mocker.patch(
        "software.arduino_updates.config.ArduinoConfig.from_env", return_value=config
    )
    compile_sketch = mocker.patch("software.arduino_updates.compiler.compile_sketch")

    tasks = {task.name: task for task in build_pipeline()}
    tasks["compile_arduino_firmware"].run()

    compile_sketch.assert_not_called()


def test_compile_task_is_a_no_op_when_auto_compile_disabled(mocker) -> None:
    config = mocker.Mock(enabled=True, auto_compile=False)
    mocker.patch(
        "software.arduino_updates.config.ArduinoConfig.from_env", return_value=config
    )
    compile_sketch = mocker.patch("software.arduino_updates.compiler.compile_sketch")

    tasks = {task.name: task for task in build_pipeline()}
    tasks["compile_arduino_firmware"].run()

    compile_sketch.assert_not_called()


def test_flash_task_delegates_to_check_and_flash(mocker) -> None:
    check_and_flash = mocker.patch("software.arduino_updates.check_and_flash")

    tasks = {task.name: task for task in build_pipeline()}
    tasks["flash_arduino_firmware"].run()

    check_and_flash.assert_called_once_with()
