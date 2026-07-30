"""Tests for software.deployment.pipeline."""

from __future__ import annotations

from software.deployment.pipeline import build_pipeline


def test_build_pipeline_declares_compile_before_flash() -> None:
    tasks = {task.name: task for task in build_pipeline()}

    assert "compile_arduino_firmware" in tasks
    assert "flash_arduino_firmware" in tasks
    assert tasks["flash_arduino_firmware"].depends_on == ("compile_arduino_firmware",)
    assert tasks["compile_arduino_firmware"].depends_on == ()


def test_build_pipeline_declares_full_task_ordering() -> None:
    tasks = {task.name: task for task in build_pipeline()}

    assert set(tasks) == {
        "compile_arduino_firmware",
        "flash_arduino_firmware",
        "install_python_dependencies",
        "start_serial_telemetry",
    }
    assert tasks["install_python_dependencies"].depends_on == ()
    assert tasks["start_serial_telemetry"].depends_on == (
        "flash_arduino_firmware",
        "install_python_dependencies",
    )
    assert tasks["start_serial_telemetry"].critical is False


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


def test_install_python_dependencies_task_delegates_when_enabled(mocker) -> None:
    config = mocker.Mock(enabled=True)
    mocker.patch(
        "software.arduino_updates.config.ArduinoConfig.from_env", return_value=config
    )
    ensure = mocker.patch("software.deployment.dependencies.ensure_pyserial_installed")

    tasks = {task.name: task for task in build_pipeline()}
    tasks["install_python_dependencies"].run()

    ensure.assert_called_once_with()


def test_install_python_dependencies_task_is_a_no_op_when_disabled(mocker) -> None:
    config = mocker.Mock(enabled=False)
    mocker.patch(
        "software.arduino_updates.config.ArduinoConfig.from_env", return_value=config
    )
    ensure = mocker.patch("software.deployment.dependencies.ensure_pyserial_installed")

    tasks = {task.name: task for task in build_pipeline()}
    tasks["install_python_dependencies"].run()

    ensure.assert_not_called()


def test_start_serial_telemetry_task_delegates_when_enabled(mocker) -> None:
    config = mocker.Mock(enabled=True, port="auto", baud=115200)
    mocker.patch(
        "software.arduino_updates.config.ArduinoConfig.from_env", return_value=config
    )
    mocker.patch(
        "software.arduino_updates.discovery.resolve_port", return_value="/dev/ttyACM0"
    )
    start_serial_telemetry = mocker.patch(
        "software.sensors.serial_telemetry.start_serial_telemetry"
    )

    tasks = {task.name: task for task in build_pipeline()}
    tasks["start_serial_telemetry"].run()

    start_serial_telemetry.assert_called_once_with("/dev/ttyACM0", 115200, config.state_dir)


def test_start_serial_telemetry_task_is_a_no_op_when_disabled(mocker) -> None:
    config = mocker.Mock(enabled=False)
    mocker.patch(
        "software.arduino_updates.config.ArduinoConfig.from_env", return_value=config
    )
    start_serial_telemetry = mocker.patch(
        "software.sensors.serial_telemetry.start_serial_telemetry"
    )

    tasks = {task.name: task for task in build_pipeline()}
    tasks["start_serial_telemetry"].run()

    start_serial_telemetry.assert_not_called()
