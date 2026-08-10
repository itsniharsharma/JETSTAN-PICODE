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
    config = mocker.Mock(state_dir="/var/lib/jetstan")
    mocker.patch("software.arduino_updates.config.ArduinoConfig.from_env", return_value=config)
    check_and_flash = mocker.patch(
        "software.arduino_updates.check_and_flash",
        return_value=mocker.Mock(flashed=False, detail="already up to date"),
    )

    tasks = {task.name: task for task in build_pipeline()}
    tasks["flash_arduino_firmware"].run()

    check_and_flash.assert_called_once_with(config)


def test_flash_task_clears_pending_motor_command_after_a_real_flash(mocker) -> None:
    """The regression this guards against: a real flash resets the board's
    RAM to the freshly-compiled firmware's own boot default - a stale
    motor command from before the flash must not survive to be replayed
    by start_serial_telemetry (the next task) onto that fresh boot."""
    config = mocker.Mock(state_dir="/var/lib/jetstan")
    mocker.patch("software.arduino_updates.config.ArduinoConfig.from_env", return_value=config)
    mocker.patch(
        "software.arduino_updates.check_and_flash",
        return_value=mocker.Mock(flashed=True, detail="a1b2c3d4"),
    )
    clear_pending_command = mocker.patch("software.sensors.motor_control.clear_pending_command")

    tasks = {task.name: task for task in build_pipeline()}
    tasks["flash_arduino_firmware"].run()

    clear_pending_command.assert_called_once_with(config.state_dir)


def test_flash_task_does_not_clear_pending_motor_command_when_flash_skipped(mocker) -> None:
    """Nothing on the board changed, so whatever was last commanded is
    still consistent with what's actually running - clearing here would
    be a needless, unrelated behavior change."""
    config = mocker.Mock(state_dir="/var/lib/jetstan")
    mocker.patch("software.arduino_updates.config.ArduinoConfig.from_env", return_value=config)
    mocker.patch(
        "software.arduino_updates.check_and_flash",
        return_value=mocker.Mock(flashed=False, detail="already up to date"),
    )
    clear_pending_command = mocker.patch("software.sensors.motor_control.clear_pending_command")

    tasks = {task.name: task for task in build_pipeline()}
    tasks["flash_arduino_firmware"].run()

    clear_pending_command.assert_not_called()


def test_flash_task_logs_truthfully_when_skipped(mocker, caplog) -> None:
    """The regression this guards against: dag.py's own 'Task completed'
    log line is identical whether real work happened or everything was
    skipped as unchanged - the task itself must say which one it was."""
    import logging as _logging

    config = mocker.Mock(state_dir="/var/lib/jetstan")
    mocker.patch("software.arduino_updates.config.ArduinoConfig.from_env", return_value=config)
    mocker.patch(
        "software.arduino_updates.check_and_flash",
        return_value=mocker.Mock(flashed=False, detail="already up to date"),
    )
    mocker.patch("software.sensors.motor_control.clear_pending_command")

    tasks = {task.name: task for task in build_pipeline()}
    with caplog.at_level(_logging.INFO):
        tasks["flash_arduino_firmware"].run()

    assert "Arduino flash skipped" in caplog.text


def test_flash_task_logs_truthfully_when_a_real_flash_happened(mocker, caplog) -> None:
    import logging as _logging

    config = mocker.Mock(state_dir="/var/lib/jetstan")
    mocker.patch("software.arduino_updates.config.ArduinoConfig.from_env", return_value=config)
    mocker.patch(
        "software.arduino_updates.check_and_flash",
        return_value=mocker.Mock(flashed=True, detail="a1b2c3d4"),
    )
    mocker.patch("software.sensors.motor_control.clear_pending_command")

    tasks = {task.name: task for task in build_pipeline()}
    with caplog.at_level(_logging.INFO):
        tasks["flash_arduino_firmware"].run()

    assert "Arduino flash performed" in caplog.text


def test_compile_task_logs_truthfully_when_skipped(mocker, caplog) -> None:
    import logging as _logging

    config = mocker.Mock(enabled=True, auto_compile=True)
    mocker.patch("software.arduino_updates.config.ArduinoConfig.from_env", return_value=config)
    mocker.patch(
        "software.arduino_updates.compiler.compile_sketch",
        return_value=mocker.Mock(skipped=True, hex_path="/var/lib/jetstan/firmware.hex"),
    )

    tasks = {task.name: task for task in build_pipeline()}
    with caplog.at_level(_logging.INFO):
        tasks["compile_arduino_firmware"].run()

    assert "Arduino compile skipped" in caplog.text


def test_compile_task_logs_truthfully_when_new_firmware_is_built(mocker, caplog) -> None:
    import logging as _logging

    config = mocker.Mock(enabled=True, auto_compile=True)
    mocker.patch("software.arduino_updates.config.ArduinoConfig.from_env", return_value=config)
    mocker.patch(
        "software.arduino_updates.compiler.compile_sketch",
        return_value=mocker.Mock(skipped=False, hex_path="/var/lib/jetstan/firmware.hex"),
    )

    tasks = {task.name: task for task in build_pipeline()}
    with caplog.at_level(_logging.INFO):
        tasks["compile_arduino_firmware"].run()

    assert "Arduino compile produced new firmware" in caplog.text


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
