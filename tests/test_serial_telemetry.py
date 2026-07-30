"""Tests for software.sensors.serial_telemetry."""

from __future__ import annotations

import json

import pytest

from software.sensors.motor_control import write_speed_command
from software.sensors.serial_telemetry import (
    TELEMETRY_FILENAME,
    _forward_pending_motor_command,
    _parse_line,
    _read_and_publish_forever,
    start_serial_telemetry,
)


def test_parse_line_valid() -> None:
    reading = _parse_line(b'TLM:{"v":12.34,"t":25.62}\n')

    assert reading is not None
    assert reading["pack_voltage_v"] == 12.34
    assert reading["pack_temp_c"] == 25.62
    assert "timestamp" in reading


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
