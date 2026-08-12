"""Tests for software.deployment.pipeline."""

from __future__ import annotations

from software.deployment.dag import run_dag
from software.deployment.pipeline import build_pipeline


def test_build_pipeline_declares_full_task_ordering() -> None:
    tasks = {task.name: task for task in build_pipeline()}

    assert set(tasks) == {
        "bootstrap_environment",
        "validate_environment",
        "compile_arduino_firmware",
        "verify_or_flash_arduino",
        "start_serial_telemetry",
    }
    assert tasks["bootstrap_environment"].depends_on == ()
    assert tasks["bootstrap_environment"].critical is True
    assert tasks["validate_environment"].depends_on == ("bootstrap_environment",)
    assert tasks["validate_environment"].critical is True
    assert tasks["compile_arduino_firmware"].depends_on == ("validate_environment",)
    assert tasks["compile_arduino_firmware"].critical is True
    assert tasks["verify_or_flash_arduino"].depends_on == ("compile_arduino_firmware",)
    assert tasks["verify_or_flash_arduino"].critical is True
    assert tasks["start_serial_telemetry"].depends_on == ("verify_or_flash_arduino",)
    assert tasks["start_serial_telemetry"].critical is False


def test_bootstrap_environment_task_delegates(mocker) -> None:
    config = mocker.Mock()
    mocker.patch("software.arduino_updates.config.ArduinoConfig.from_env", return_value=config)
    bootstrap = mocker.patch(
        "software.deployment.bootstrap.bootstrap_environment",
        return_value=mocker.Mock(detail="state dir ready; pyserial ready"),
    )

    tasks = {task.name: task for task in build_pipeline()}
    detail = tasks["bootstrap_environment"].run()

    bootstrap.assert_called_once_with(config)
    assert detail == "state dir ready; pyserial ready"


def test_validate_environment_task_delegates(mocker) -> None:
    config = mocker.Mock()
    mocker.patch("software.arduino_updates.config.ArduinoConfig.from_env", return_value=config)
    validate = mocker.patch(
        "software.deployment.bootstrap.validate_environment",
        return_value=mocker.Mock(detail="Arduino support enabled"),
    )

    tasks = {task.name: task for task in build_pipeline()}
    detail = tasks["validate_environment"].run()

    validate.assert_called_once_with(config)
    assert detail == "Arduino support enabled"


def test_validate_environment_task_propagates_validation_error(mocker) -> None:
    """A ValidationError must reach dag.py as a real exception - that's
    what marks this critical task 'failed' and blocks every downstream
    task (compile/flash/telemetry) rather than silently continuing."""
    from software.deployment.bootstrap import ValidationError

    config = mocker.Mock()
    mocker.patch("software.arduino_updates.config.ArduinoConfig.from_env", return_value=config)
    mocker.patch(
        "software.deployment.bootstrap.validate_environment",
        side_effect=ValidationError("avrdude not found"),
    )

    tasks = {task.name: task for task in build_pipeline()}
    try:
        tasks["validate_environment"].run()
        assert False, "expected ValidationError to propagate"
    except ValidationError as exc:
        assert "avrdude not found" in str(exc)


def test_compile_task_delegates_to_compile_sketch_when_enabled(mocker) -> None:
    config = mocker.Mock(enabled=True, auto_compile=True)
    mocker.patch(
        "software.arduino_updates.config.ArduinoConfig.from_env", return_value=config
    )
    compile_sketch = mocker.patch(
        "software.arduino_updates.compiler.compile_sketch",
        return_value=mocker.Mock(skipped=False, hex_path="/var/lib/jetstan/firmware.hex"),
    )

    tasks = {task.name: task for task in build_pipeline()}
    detail = tasks["compile_arduino_firmware"].run()

    compile_sketch.assert_called_once_with(config)
    assert detail == "compiled: /var/lib/jetstan/firmware.hex"


def test_compile_task_is_a_no_op_when_disabled(mocker) -> None:
    config = mocker.Mock(enabled=False, auto_compile=True)
    mocker.patch(
        "software.arduino_updates.config.ArduinoConfig.from_env", return_value=config
    )
    compile_sketch = mocker.patch("software.arduino_updates.compiler.compile_sketch")

    tasks = {task.name: task for task in build_pipeline()}
    detail = tasks["compile_arduino_firmware"].run()

    compile_sketch.assert_not_called()
    assert detail == "skipped: disabled"


def test_compile_task_is_a_no_op_when_auto_compile_disabled(mocker) -> None:
    config = mocker.Mock(enabled=True, auto_compile=False)
    mocker.patch(
        "software.arduino_updates.config.ArduinoConfig.from_env", return_value=config
    )
    compile_sketch = mocker.patch("software.arduino_updates.compiler.compile_sketch")

    tasks = {task.name: task for task in build_pipeline()}
    detail = tasks["compile_arduino_firmware"].run()

    compile_sketch.assert_not_called()
    assert detail == "skipped: disabled"


def test_compile_task_reports_skip_reason_when_source_unchanged(mocker) -> None:
    config = mocker.Mock(enabled=True, auto_compile=True)
    mocker.patch("software.arduino_updates.config.ArduinoConfig.from_env", return_value=config)
    mocker.patch(
        "software.arduino_updates.compiler.compile_sketch",
        return_value=mocker.Mock(skipped=True, hex_path="/var/lib/jetstan/firmware.hex"),
    )

    tasks = {task.name: task for task in build_pipeline()}
    detail = tasks["compile_arduino_firmware"].run()

    assert detail == "skipped: source unchanged"


def test_flash_task_delegates_to_check_and_flash(mocker) -> None:
    config = mocker.Mock(state_dir="/var/lib/jetstan")
    mocker.patch("software.arduino_updates.config.ArduinoConfig.from_env", return_value=config)
    check_and_flash = mocker.patch(
        "software.arduino_updates.check_and_flash",
        return_value=mocker.Mock(flashed=False, detail="already up to date"),
    )

    tasks = {task.name: task for task in build_pipeline()}
    tasks["verify_or_flash_arduino"].run()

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
    tasks["verify_or_flash_arduino"].run()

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
    tasks["verify_or_flash_arduino"].run()

    clear_pending_command.assert_not_called()


def test_flash_task_reports_skip_reason_truthfully(mocker) -> None:
    """The regression this guards against: dag.py's own 'Task completed'
    log line used to be identical whether real work happened or
    everything was skipped as unchanged - the task's return value (now
    surfaced in TaskOutcome.detail, see dag.py) must say which one it
    was, not just a generic 'completed'."""
    config = mocker.Mock(state_dir="/var/lib/jetstan")
    mocker.patch("software.arduino_updates.config.ArduinoConfig.from_env", return_value=config)
    mocker.patch(
        "software.arduino_updates.check_and_flash",
        return_value=mocker.Mock(flashed=False, detail="already up to date (verified on-board)"),
    )
    mocker.patch("software.sensors.motor_control.clear_pending_command")

    tasks = {task.name: task for task in build_pipeline()}
    detail = tasks["verify_or_flash_arduino"].run()

    assert detail == "skipped: already up to date (verified on-board)"


def test_flash_task_reports_a_real_flash_truthfully(mocker) -> None:
    config = mocker.Mock(state_dir="/var/lib/jetstan")
    mocker.patch("software.arduino_updates.config.ArduinoConfig.from_env", return_value=config)
    mocker.patch(
        "software.arduino_updates.check_and_flash",
        return_value=mocker.Mock(flashed=True, detail="a1b2c3d4"),
    )
    mocker.patch("software.sensors.motor_control.clear_pending_command")

    tasks = {task.name: task for task in build_pipeline()}
    detail = tasks["verify_or_flash_arduino"].run()

    assert detail == "flashed+verified: a1b2c3d4"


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


# ---- end-to-end DAG propagation: a bootstrap/validation failure must
# block every downstream task, never allow a partial deployment (Part 12) ----


def test_bootstrap_failure_blocks_every_downstream_task(mocker) -> None:
    from software.deployment.bootstrap import BootstrapError

    mocker.patch(
        "software.deployment.bootstrap.bootstrap_environment",
        side_effect=BootstrapError("could not create state dir"),
    )
    mocker.patch("software.arduino_updates.config.ArduinoConfig.from_env", return_value=mocker.Mock())
    compile_sketch = mocker.patch("software.arduino_updates.compiler.compile_sketch")
    check_and_flash = mocker.patch("software.arduino_updates.check_and_flash")
    start_telemetry = mocker.patch("software.sensors.serial_telemetry.start_serial_telemetry")

    result = run_dag(build_pipeline())

    statuses = {o.name: o.status for o in result.outcomes}
    assert statuses["bootstrap_environment"] == "failed"
    assert statuses["validate_environment"] == "skipped"
    assert statuses["compile_arduino_firmware"] == "skipped"
    assert statuses["verify_or_flash_arduino"] == "skipped"
    assert statuses["start_serial_telemetry"] == "skipped"
    assert result.all_succeeded is False
    compile_sketch.assert_not_called()
    check_and_flash.assert_not_called()
    start_telemetry.assert_not_called()


def test_validation_failure_blocks_compile_flash_and_telemetry(mocker) -> None:
    from software.deployment.bootstrap import ValidationError

    mocker.patch("software.deployment.bootstrap.bootstrap_environment")
    mocker.patch(
        "software.deployment.bootstrap.validate_environment",
        side_effect=ValidationError("avrdude not found"),
    )
    mocker.patch("software.arduino_updates.config.ArduinoConfig.from_env", return_value=mocker.Mock())
    compile_sketch = mocker.patch("software.arduino_updates.compiler.compile_sketch")
    check_and_flash = mocker.patch("software.arduino_updates.check_and_flash")
    start_telemetry = mocker.patch("software.sensors.serial_telemetry.start_serial_telemetry")

    result = run_dag(build_pipeline())

    statuses = {o.name: o.status for o in result.outcomes}
    assert statuses["bootstrap_environment"] == "success"
    assert statuses["validate_environment"] == "failed"
    assert statuses["compile_arduino_firmware"] == "skipped"
    assert statuses["verify_or_flash_arduino"] == "skipped"
    assert statuses["start_serial_telemetry"] == "skipped"
    compile_sketch.assert_not_called()
    check_and_flash.assert_not_called()
    start_telemetry.assert_not_called()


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
