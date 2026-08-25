"""Tests for software.sensors.serial_telemetry."""

from __future__ import annotations

import json
import time

import pytest

from software.sensors.motor_control import (
    read_pending_test_request,
    read_test_result,
    write_speed_command,
    write_test_request,
)
from software.sensors.serial_telemetry import (
    TELEMETRY_FILENAME,
    _TestSequence,
    _classify_failure_reason,
    _forward_pending_motor_command,
    _handle_non_telemetry_line,
    _invalidate_pre_existing_test_request,
    _parse_line,
    _parse_pong_line,
    _parse_state_line,
    _read_and_publish_forever,
    _start_test_if_requested,
    _tick_test_sequence,
    start_serial_telemetry,
)


def test_invalidate_pre_existing_test_request_clears_a_pending_file(tmp_path) -> None:
    write_test_request(tmp_path, 10, 5)

    _invalidate_pre_existing_test_request(tmp_path)

    assert read_pending_test_request(tmp_path) is None


def test_invalidate_pre_existing_test_request_is_a_no_op_when_nothing_pending(tmp_path) -> None:
    _invalidate_pre_existing_test_request(tmp_path)  # must not raise

    assert read_pending_test_request(tmp_path) is None


@pytest.mark.parametrize(
    ("stage", "detail", "expected"),
    [
        ("awaiting_pong", "timed out waiting for stage 'awaiting_pong'", "ARDUINO_NOT_RESPONDING"),
        ("awaiting_armed", "timed out waiting for stage 'awaiting_armed'", "ARM_TIMEOUT"),
        ("awaiting_armed", "expected ARMED, Arduino reported SAFE", "UNEXPECTED_STATE"),
        ("awaiting_running", "timed out waiting for stage 'awaiting_running'", "TEST_TIMEOUT"),
        ("awaiting_running", "TEST command rejected - Arduino reported SAFE", "TEST_REJECTED"),
        ("awaiting_stopped", "timed out waiting for stage 'awaiting_stopped'", "STOP_CONFIRM_TIMEOUT"),
    ],
)
def test_classify_failure_reason(stage, detail, expected) -> None:
    assert _classify_failure_reason(stage, detail) == expected


def test_parse_line_valid() -> None:
    reading = _parse_line(b'TLM:{"v":12.34,"t":25.62}\n')

    assert reading is not None
    assert reading["pack_voltage_v"] == 12.34
    assert reading["pack_temp_c"] == 25.62
    assert "timestamp" in reading


def test_parse_line_extracts_temp_validity_when_present() -> None:
    reading = _parse_line(b'TLM:{"v":12.34,"t":25.62,"t_valid":true}\n')

    assert reading["pack_temp_valid"] is True


def test_parse_line_temp_validity_false_is_preserved() -> None:
    reading = _parse_line(b'TLM:{"v":0.00,"t":25.00,"t_valid":false}\n')

    assert reading["pack_temp_valid"] is False


def test_parse_line_temp_validity_defaults_to_none_when_field_absent() -> None:
    """An older firmware build's 2-field TLM line (predating t_valid)
    must parse as 'unknown validity', not crash and not silently claim
    true."""
    reading = _parse_line(b'TLM:{"v":12.34,"t":25.62}\n')

    assert reading is not None
    assert reading["pack_temp_valid"] is None


def test_parse_line_ignores_lines_without_prefix() -> None:
    assert _parse_line(b"random boot banner noise\n") is None


def test_parse_line_ignores_malformed_json() -> None:
    assert _parse_line(b"TLM:{not valid json\n") is None


def test_parse_line_ignores_missing_keys() -> None:
    assert _parse_line(b'TLM:{"v":12.34}\n') is None


def test_parse_line_ignores_non_numeric_values() -> None:
    assert _parse_line(b'TLM:{"v":"oops","t":25.6}\n') is None


def test_start_serial_telemetry_is_a_no_op_when_pyserial_missing(mocker, tmp_path) -> None:
    mocker.patch("software.sensors.serial_telemetry.serial", None)
    thread_cls = mocker.patch("software.sensors.serial_telemetry.threading.Thread")

    start_serial_telemetry("/dev/ttyACM0", 115200, tmp_path)

    thread_cls.assert_not_called()


def test_start_serial_telemetry_starts_a_daemon_thread(mocker, tmp_path) -> None:
    mocker.patch("software.sensors.serial_telemetry.serial", mocker.MagicMock())
    thread_instance = mocker.MagicMock()
    thread_cls = mocker.patch(
        "software.sensors.serial_telemetry.threading.Thread", return_value=thread_instance
    )

    start_serial_telemetry("/dev/ttyACM0", 115200, tmp_path)

    thread_cls.assert_called_once()
    assert thread_cls.call_args.kwargs["daemon"] is True
    thread_instance.start.assert_called_once()


def test_read_and_publish_forever_writes_atomic_file_on_valid_line(mocker, tmp_path) -> None:
    fake_serial = mocker.patch("software.sensors.serial_telemetry.serial")
    connection = mocker.MagicMock()
    connection.readline.side_effect = [b'TLM:{"v":12.3,"t":25.6}\n']
    fake_serial.Serial.return_value.__enter__.return_value = connection
    atomic_write = mocker.patch("software.sensors.serial_telemetry.atomic_write")

    with pytest.raises(StopIteration):
        _read_and_publish_forever("/dev/ttyACM0", 115200, tmp_path)

    atomic_write.assert_called_once()
    path_arg, content_arg = atomic_write.call_args.args
    assert path_arg == tmp_path / TELEMETRY_FILENAME
    payload = json.loads(content_arg)
    assert payload["pack_voltage_v"] == 12.3
    assert payload["pack_temp_c"] == 25.6


def test_read_and_publish_forever_skips_empty_reads(mocker, tmp_path) -> None:
    fake_serial = mocker.patch("software.sensors.serial_telemetry.serial")
    connection = mocker.MagicMock()
    connection.readline.side_effect = [b"", b""]
    fake_serial.Serial.return_value.__enter__.return_value = connection
    atomic_write = mocker.patch("software.sensors.serial_telemetry.atomic_write")

    with pytest.raises(StopIteration):
        _read_and_publish_forever("/dev/ttyACM0", 115200, tmp_path)

    atomic_write.assert_not_called()


def test_read_and_publish_forever_skips_unparseable_lines(mocker, tmp_path) -> None:
    fake_serial = mocker.patch("software.sensors.serial_telemetry.serial")
    connection = mocker.MagicMock()
    connection.readline.side_effect = [b"garbage\n"]
    fake_serial.Serial.return_value.__enter__.return_value = connection
    atomic_write = mocker.patch("software.sensors.serial_telemetry.atomic_write")

    with pytest.raises(StopIteration):
        _read_and_publish_forever("/dev/ttyACM0", 115200, tmp_path)

    atomic_write.assert_not_called()


def test_forward_pending_motor_command_writes_new_command(mocker, tmp_path) -> None:
    write_speed_command(tmp_path, 42)
    connection = mocker.MagicMock()

    new_last_forwarded = _forward_pending_motor_command(connection, tmp_path, 0.0)

    connection.write.assert_called_once_with(b'CMD:{"speed":42}\n')
    assert new_last_forwarded > 0.0


def test_forward_pending_motor_command_does_not_resend_unchanged_command(mocker, tmp_path) -> None:
    command = write_speed_command(tmp_path, 42)
    connection = mocker.MagicMock()

    result = _forward_pending_motor_command(connection, tmp_path, command.timestamp)

    connection.write.assert_not_called()
    assert result == command.timestamp


def test_forward_pending_motor_command_is_a_no_op_when_nothing_written_yet(mocker, tmp_path) -> None:
    connection = mocker.MagicMock()

    result = _forward_pending_motor_command(connection, tmp_path, 0.0)

    connection.write.assert_not_called()
    assert result == 0.0


def test_read_and_publish_forever_forwards_motor_commands(mocker, tmp_path) -> None:
    write_speed_command(tmp_path, 75)
    fake_serial = mocker.patch("software.sensors.serial_telemetry.serial")
    connection = mocker.MagicMock()
    connection.readline.side_effect = [b""]
    fake_serial.Serial.return_value.__enter__.return_value = connection
    mocker.patch("software.sensors.serial_telemetry.atomic_write")

    with pytest.raises(StopIteration):
        _read_and_publish_forever("/dev/ttyACM0", 115200, tmp_path)

    connection.write.assert_called_once_with(b'CMD:{"speed":75}\n')


# ---- Bounded motor test sequencing ----


def test_parse_state_line_valid_forms() -> None:
    assert _parse_state_line("STATE:SAFE:0") == ("SAFE", 0)
    assert _parse_state_line("STATE:ARMED:0") == ("ARMED", 0)
    assert _parse_state_line("STATE:RUNNING:10") == ("RUNNING", 10)


@pytest.mark.parametrize(
    "text",
    ["not a state line", "STATE:UNKNOWN:0", "STATE:SAFE", "STATE:SAFE:not-a-number", "STATE:SAFE:0:extra"],
)
def test_parse_state_line_rejects_malformed_or_unknown(text) -> None:
    assert _parse_state_line(text) is None


def test_parse_pong_line_valid() -> None:
    assert _parse_pong_line("PONG:0.1.0:uno") == ("0.1.0", "uno")


@pytest.mark.parametrize("text", ["not a pong line", "PONG:0.1.0", "PONG:0.1.0:uno:extra"])
def test_parse_pong_line_rejects_malformed(text) -> None:
    assert _parse_pong_line(text) is None


def _sequence(stage: str, **overrides) -> _TestSequence:
    from software.sensors.motor_control import MotorTestRequest

    defaults = dict(
        request=MotorTestRequest(timestamp=1.0, target_percent=10, duration_seconds=5),
        stage=stage,
        deadline=time.time() + 10,
    )
    defaults.update(overrides)
    return _TestSequence(**defaults)


def test_handle_non_telemetry_line_pong_sends_arm_and_records_identity(mocker) -> None:
    connection = mocker.MagicMock()
    active = _sequence("awaiting_pong")

    result = _handle_non_telemetry_line(connection, "/tmp/state", active, b"PONG:0.1.0:uno\n")

    connection.write.assert_called_once_with(b"ARM\n")
    assert result.stage == "awaiting_armed"
    assert result.firmware_version == "0.1.0"
    assert result.board == "uno"


# ---- regression tests: a real, 100%-reproducible race between the
# heartbeat mechanism and stage transitions (see serial_telemetry.py's
# own comments at each `last_heartbeat = time.time()` line for the full
# trace). _read_and_publish_forever calls _tick_test_sequence immediately
# after _handle_non_telemetry_line, in the very same loop iteration,
# whenever active_test is not None - with no read in between. Before the
# fix, last_heartbeat's dataclass default of 0.0 meant the heartbeat
# check ("now - last_heartbeat >= 1.0") was always true on the very
# first opportunity, so a redundant STATUS was sent immediately behind
# ARM; Arduino legitimately replies STATE:ARMED:0 to *both*, and the
# stale second reply then arrived after the stage had already advanced
# to awaiting_running - misread as "TEST command rejected". ----


def test_arm_does_not_trigger_an_immediate_duplicate_heartbeat_in_the_same_iteration(mocker) -> None:
    connection = mocker.MagicMock()
    active = _sequence("awaiting_pong")

    active = _handle_non_telemetry_line(connection, "/tmp/state", active, b"PONG:0.1.0:uno\n")
    # Simulates exactly what _read_and_publish_forever's own loop body
    # does immediately afterward, in the same iteration, since active_test
    # is no longer None: calls _tick_test_sequence right behind it.
    active = _tick_test_sequence(connection, "/tmp/state", active)

    sent = [call.args[0] for call in connection.write.call_args_list]
    assert sent == [b"ARM\n"]  # not [b"ARM\n", b"STATUS\n"]


def test_test_command_does_not_trigger_an_immediate_duplicate_heartbeat_in_the_same_iteration(
    mocker,
) -> None:
    connection = mocker.MagicMock()
    active = _sequence("awaiting_armed")

    active = _handle_non_telemetry_line(connection, "/tmp/state", active, b"STATE:ARMED:0\n")
    active = _tick_test_sequence(connection, "/tmp/state", active)

    sent = [call.args[0] for call in connection.write.call_args_list]
    assert sent == [b"TEST:10:5\n"]  # not [b"TEST:10:5\n", b"STATUS\n"]


def test_handle_non_telemetry_line_ignores_unrelated_line_while_awaiting_pong(mocker) -> None:
    connection = mocker.MagicMock()
    active = _sequence("awaiting_pong")

    result = _handle_non_telemetry_line(connection, "/tmp/state", active, b"TLM garbage\n")

    connection.write.assert_not_called()
    assert result is active


def test_handle_non_telemetry_line_armed_sends_test_command(mocker, tmp_path) -> None:
    connection = mocker.MagicMock()
    active = _sequence("awaiting_armed")

    result = _handle_non_telemetry_line(connection, tmp_path, active, b"STATE:ARMED:0\n")

    connection.write.assert_called_once_with(b"TEST:10:5\n")
    assert result.stage == "awaiting_running"


def test_handle_non_telemetry_line_armed_rejects_unexpected_state(mocker, tmp_path) -> None:
    connection = mocker.MagicMock()
    active = _sequence("awaiting_armed")

    result = _handle_non_telemetry_line(connection, tmp_path, active, b"STATE:SAFE:0\n")

    assert result is None
    outcome = read_test_result(tmp_path)
    assert outcome["passed"] is False
    assert "expected ARMED" in outcome["detail"]


def test_handle_non_telemetry_line_running_confirms_and_waits_for_stop(mocker, tmp_path) -> None:
    connection = mocker.MagicMock()
    active = _sequence("awaiting_running")

    result = _handle_non_telemetry_line(connection, tmp_path, active, b"STATE:RUNNING:10\n")

    connection.write.assert_not_called()
    assert result.stage == "awaiting_stopped"


def test_handle_non_telemetry_line_running_rejects_unexpected_state(mocker, tmp_path) -> None:
    connection = mocker.MagicMock()
    active = _sequence("awaiting_running")

    result = _handle_non_telemetry_line(connection, tmp_path, active, b"STATE:SAFE:0\n")

    assert result is None
    outcome = read_test_result(tmp_path)
    assert outcome["passed"] is False
    assert "rejected" in outcome["detail"]


def test_handle_non_telemetry_line_stopped_passes_on_safe(mocker, tmp_path) -> None:
    connection = mocker.MagicMock()
    active = _sequence("awaiting_stopped", firmware_version="0.1.0", board="uno")

    result = _handle_non_telemetry_line(connection, tmp_path, active, b"STATE:SAFE:0\n")

    assert result is None
    outcome = read_test_result(tmp_path)
    assert outcome["passed"] is True
    assert outcome["final_state"] == "SAFE"
    assert outcome["firmware_version"] == "0.1.0"
    assert outcome["board"] == "uno"


def test_handle_non_telemetry_line_stopped_keeps_waiting_for_other_states(mocker, tmp_path) -> None:
    connection = mocker.MagicMock()
    active = _sequence("awaiting_stopped")

    result = _handle_non_telemetry_line(connection, tmp_path, active, b"STATE:RUNNING:10\n")

    assert result is active  # still waiting for SAFE specifically


def test_handle_non_telemetry_line_is_a_no_op_with_no_active_sequence(mocker, tmp_path) -> None:
    connection = mocker.MagicMock()

    result = _handle_non_telemetry_line(connection, tmp_path, None, b"STATE:SAFE:0\n")

    connection.write.assert_not_called()
    assert result is None


def test_tick_test_sequence_times_out_and_writes_failure(tmp_path) -> None:
    active = _sequence("awaiting_armed", deadline=time.time() - 1)

    result = _tick_test_sequence(None, tmp_path, active)

    assert result is None
    outcome = read_test_result(tmp_path)
    assert outcome["passed"] is False
    assert "timed out" in outcome["detail"]
    assert "awaiting_armed" in outcome["detail"]


def test_tick_test_sequence_sends_heartbeat_when_due(mocker, tmp_path) -> None:
    connection = mocker.MagicMock()
    active = _sequence("awaiting_stopped", deadline=time.time() + 10, last_heartbeat=0.0)

    result = _tick_test_sequence(connection, tmp_path, active)

    connection.write.assert_called_once_with(b"STATUS\n")
    assert result is active
    assert result.last_heartbeat > 0.0


def test_tick_test_sequence_does_not_double_heartbeat(mocker, tmp_path) -> None:
    connection = mocker.MagicMock()
    active = _sequence("awaiting_stopped", deadline=time.time() + 10, last_heartbeat=time.time())

    _tick_test_sequence(connection, tmp_path, active)

    connection.write.assert_not_called()


def test_start_test_if_requested_sends_ping_for_a_new_request(mocker, tmp_path) -> None:
    request = write_test_request(tmp_path, 10, 5)
    connection = mocker.MagicMock()

    sequence, last_seen = _start_test_if_requested(connection, tmp_path, 0.0)

    connection.write.assert_called_once_with(b"PING\n")
    assert sequence.stage == "awaiting_pong"
    assert sequence.request.target_percent == 10
    assert last_seen == request.timestamp


def test_start_test_if_requested_ignores_an_already_seen_request(mocker, tmp_path) -> None:
    request = write_test_request(tmp_path, 10, 5)
    connection = mocker.MagicMock()

    sequence, last_seen = _start_test_if_requested(connection, tmp_path, request.timestamp)

    connection.write.assert_not_called()
    assert sequence is None


def test_start_test_if_requested_is_a_no_op_when_nothing_pending(mocker, tmp_path) -> None:
    connection = mocker.MagicMock()

    sequence, last_seen = _start_test_if_requested(connection, tmp_path, 0.0)

    connection.write.assert_not_called()
    assert sequence is None
    assert last_seen == 0.0


def test_start_test_if_requested_ignores_a_stale_request_left_over_from_before_reboot(
    mocker, tmp_path
) -> None:
    """The regression this guards against: last_seen_test_request_at
    always resets to 0.0 on every fresh thread start (a new boot), so
    without an age check ANY request file surviving a reboot - even one
    from days earlier - would be replayed as if freshly issued, silently
    arming and spinning the motor. A command existing on disk must never
    itself be authorization to act on it."""
    request = write_test_request(tmp_path, 10, 5)
    mocker.patch("software.sensors.serial_telemetry.time.time", return_value=request.timestamp + 3600)
    connection = mocker.MagicMock()

    sequence, last_seen = _start_test_if_requested(connection, tmp_path, 0.0)

    connection.write.assert_not_called()
    assert sequence is None
    assert last_seen == request.timestamp
    # cleaned up, not left behind to be re-evaluated forever
    from software.sensors.motor_control import read_pending_test_request

    assert read_pending_test_request(tmp_path) is None


def test_start_test_if_requested_honors_a_request_within_the_age_window(mocker, tmp_path) -> None:
    """A request written moments ago (the normal case: the CLI just
    wrote it and jetstan-agent is already running) must still work -
    the age check must not be so tight it breaks the normal path."""
    request = write_test_request(tmp_path, 10, 5)
    mocker.patch("software.sensors.serial_telemetry.time.time", return_value=request.timestamp + 1.0)
    connection = mocker.MagicMock()

    sequence, last_seen = _start_test_if_requested(connection, tmp_path, 0.0)

    connection.write.assert_called_once_with(b"PING\n")
    assert sequence is not None
    assert sequence.stage == "awaiting_pong"


def _write_request_on_first_readline(tmp_path, lines: list[bytes]):
    """Writes the test request DURING the first readline() call, not
    before _read_and_publish_forever starts - a request already on disk
    at connection-open time is now unconditionally invalidated (see
    _invalidate_pre_existing_test_request), so these integration tests
    must simulate the realistic timing: the loop is already running
    (invalidation already ran and found nothing) when the CLI writes."""
    remaining = iter(lines)
    state = {"written": False}

    def _fake_readline():
        if not state["written"]:
            write_test_request(tmp_path, 10, 5)
            state["written"] = True
        return next(remaining)

    return _fake_readline


def test_full_test_sequence_passes_end_to_end(mocker, tmp_path) -> None:
    """Integration-level: drives the real _read_and_publish_forever loop
    through PING -> PONG -> ARM -> ARMED -> TEST -> RUNNING -> SAFE,
    proving the sequence works through the actual single-owner loop, not
    just its individual helper functions in isolation."""
    fake_serial = mocker.patch("software.sensors.serial_telemetry.serial")
    connection = mocker.MagicMock()
    connection.readline.side_effect = _write_request_on_first_readline(
        tmp_path,
        [
            b"",
            b"PONG:0.1.0:uno\n",
            b"STATE:ARMED:0\n",
            b"STATE:RUNNING:10\n",
            b"STATE:SAFE:0\n",
        ],
    )
    fake_serial.Serial.return_value.__enter__.return_value = connection

    with pytest.raises(StopIteration):
        _read_and_publish_forever("/dev/ttyACM0", 115200, tmp_path)

    result = read_test_result(tmp_path)
    assert result["passed"] is True
    assert result["final_state"] == "SAFE"
    assert result["firmware_version"] == "0.1.0"
    assert result["board"] == "uno"

    sent = [call.args[0] for call in connection.write.call_args_list]
    assert b"PING\n" in sent
    assert b"ARM\n" in sent
    assert b"TEST:10:5\n" in sent


def test_full_test_sequence_fails_when_arduino_never_responds(mocker, tmp_path) -> None:
    """No PONG ever arrives (Arduino disconnected/unresponsive) - must
    time out and report FAIL, never hang or claim success."""
    mocker.patch("software.sensors.serial_telemetry._PONG_TIMEOUT_SECONDS", 0.0)

    fake_serial = mocker.patch("software.sensors.serial_telemetry.serial")
    connection = mocker.MagicMock()
    connection.readline.side_effect = _write_request_on_first_readline(tmp_path, [b"", b""])
    fake_serial.Serial.return_value.__enter__.return_value = connection

    with pytest.raises(StopIteration):
        _read_and_publish_forever("/dev/ttyACM0", 115200, tmp_path)

    result = read_test_result(tmp_path)
    assert result["passed"] is False
    assert "timed out" in result["detail"]
    assert result["reason_code"] == "ARDUINO_NOT_RESPONDING"


def test_telemetry_lines_never_affect_an_in_progress_test_sequence(mocker, tmp_path) -> None:
    """Architectural guarantee (see motor_test.ino's TLM validity fields
    and this project's own "telemetry is observation, command/control is
    explicit action" boundary): a TLM: line - even one reporting
    pack_temp_valid=false - must never be seen by the ARM/TEST state
    machine at all. Proven here by interleaving a TLM line between every
    real protocol stage and confirming the sequence still completes
    normally, exactly as if the TLM lines were never there."""
    fake_serial = mocker.patch("software.sensors.serial_telemetry.serial")
    connection = mocker.MagicMock()
    connection.readline.side_effect = _write_request_on_first_readline(
        tmp_path,
        [
            b"",
            b'TLM:{"v":0.00,"t":25.00,"t_valid":false}\n',
            b"PONG:0.1.0:uno\n",
            b'TLM:{"v":0.00,"t":25.00,"t_valid":false}\n',
            b"STATE:ARMED:0\n",
            b'TLM:{"v":0.00,"t":25.00,"t_valid":false}\n',
            b"STATE:RUNNING:10\n",
            b'TLM:{"v":0.00,"t":25.00,"t_valid":false}\n',
            b"STATE:SAFE:0\n",
        ],
    )
    fake_serial.Serial.return_value.__enter__.return_value = connection

    with pytest.raises(StopIteration):
        _read_and_publish_forever("/dev/ttyACM0", 115200, tmp_path)

    result = read_test_result(tmp_path)
    assert result["passed"] is True
    assert result["final_state"] == "SAFE"

    sent = [call.args[0] for call in connection.write.call_args_list]
    assert b"PING\n" in sent
    assert b"ARM\n" in sent
    assert b"TEST:10:5\n" in sent


def test_a_request_already_on_disk_when_the_connection_opens_is_invalidated(mocker, tmp_path) -> None:
    """The regression this guards against: last_seen_test_request_at
    always resets to 0.0 on every fresh connection (boot, OTA restart,
    or even a mid-operation reconnect after a disconnect - see
    _run_forever's own retry loop) - a request written before that
    boundary must never be replayed as if freshly issued, no matter how
    recently it was written."""
    write_test_request(tmp_path, 10, 5)

    fake_serial = mocker.patch("software.sensors.serial_telemetry.serial")
    connection = mocker.MagicMock()
    connection.readline.side_effect = [b"", b""]
    fake_serial.Serial.return_value.__enter__.return_value = connection

    with pytest.raises(StopIteration):
        _read_and_publish_forever("/dev/ttyACM0", 115200, tmp_path)

    # never armed/tested - the request was discarded before the loop
    # ever got a chance to see it.
    connection.write.assert_not_called()
    assert read_pending_test_request(tmp_path) is None
