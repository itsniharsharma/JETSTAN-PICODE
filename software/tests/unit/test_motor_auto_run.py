"""MOTOR_AUTO_RUN_PERCENT: the real serial loop (serial_telemetry.py)
against the testbench's stateful simulated Arduino - the motor starts on
its own once the link is up, comes back after the Arduino drops to SAFE,
and stays stopped after an operator stop."""

from __future__ import annotations

import threading
import time

import pytest

from software.sensors import motor_control, serial_telemetry
from software.sensors.serial_telemetry import start_serial_telemetry
from testbench.scenarios import ReactiveSimulatedSerialPort, Scenario, _StatefulArduino


class _IdlePacedPort(ReactiveSimulatedSerialPort):
    """Pauses briefly when there's nothing to read, like a real port's read
    timeout (so the loop doesn't spin), and can be shut down after a test.

    Shut down = the reader thread parks for good inside readline(): it
    can't be stopped (serial_telemetry's loop runs forever by design, on a
    daemon thread), so it must go *silent* - raising here instead would
    make the reconnect loop log an ERROR every few seconds for the rest of
    the test session, leaking into other tests' log assertions."""

    def __init__(self, scenario: Scenario) -> None:
        super().__init__(scenario)
        self.stopped = False
        self._parked = threading.Event()  # never set

    def readline(self) -> bytes:
        if self.stopped:
            self._parked.wait()
        line = super().readline()
        if not line:
            time.sleep(0.02)
        return line


@pytest.fixture
def fast_auto_run(monkeypatch):
    monkeypatch.setattr(serial_telemetry, "_AUTO_RUN_INITIAL_DELAY_SECONDS", 0.1)
    monkeypatch.setattr(serial_telemetry, "_AUTO_RUN_RETRY_SECONDS", 0.5)
    monkeypatch.setattr(serial_telemetry, "_RECONNECT_DELAY_SECONDS", 5.0)


def _start(tmp_path, arduino: _StatefulArduino) -> _IdlePacedPort:
    port = _IdlePacedPort(Scenario("auto_run", "auto-run", write_reactions=arduino.reactions()))
    start_serial_telemetry("SIM", 0, tmp_path, open_connection=lambda: port, auto_run_percent=70)
    return port


def _wait_until(predicate, timeout: float = 8.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def test_auto_run_starts_the_motor_without_any_request(tmp_path, fast_auto_run) -> None:
    arduino = _StatefulArduino()
    port = _start(tmp_path, arduino)
    try:
        assert _wait_until(lambda: arduino.state == "RUNNING")
        assert arduino.percent == 70
        assert _wait_until(lambda: port.written.count(b"STATUS\n") >= 2)  # heartbeats keep it alive
        assert not any(w.startswith(b"TEST:") for w in port.written)
    finally:
        port.stopped = True


def test_auto_run_restarts_the_motor_after_the_arduino_drops_to_safe(tmp_path, fast_auto_run) -> None:
    arduino = _StatefulArduino(trip_after_running=True)  # SAFE on the first heartbeat after RUNNING
    port = _start(tmp_path, arduino)
    try:
        assert _wait_until(lambda: sum(w.startswith(b"RUN:") for w in port.written) >= 2)
        assert port.written.count(b"ARM\n") >= 2  # a full fresh handshake each time
    finally:
        port.stopped = True


def test_an_operator_stop_is_not_overridden_by_auto_run(tmp_path, fast_auto_run) -> None:
    arduino = _StatefulArduino()
    port = _start(tmp_path, arduino)
    try:
        assert _wait_until(lambda: arduino.state == "RUNNING")

        motor_control.write_stop_request(tmp_path)
        assert _wait_until(lambda: arduino.state == "SAFE")

        time.sleep(1.5)  # three retry intervals
        assert arduino.state == "SAFE"
        assert sum(w.startswith(b"RUN:") for w in port.written) == 1
    finally:
        port.stopped = True


def test_a_speed_change_while_running_needs_no_stop_or_re_arm(tmp_path, fast_auto_run) -> None:
    arduino = _StatefulArduino()
    port = _start(tmp_path, arduino)
    try:
        assert _wait_until(lambda: arduino.state == "RUNNING" and arduino.percent == 70)

        motor_control.write_run_request(tmp_path, 40)

        assert _wait_until(lambda: arduino.percent == 40)
        assert arduino.state == "RUNNING"
        assert port.written.count(b"ARM\n") == 1  # straight RUN:40 - no stop, no new handshake
        assert b"STOP\n" not in port.written
        assert _wait_until(
            lambda: (motor_control.read_motor_state(tmp_path) or {}).get("percent") == 40
        )  # the confirmed state the dashboard reads
    finally:
        port.stopped = True


def test_after_a_drop_out_auto_run_restores_the_last_requested_speed(tmp_path, fast_auto_run) -> None:
    arduino = _StatefulArduino()
    port = _start(tmp_path, arduino)
    try:
        assert _wait_until(lambda: arduino.state == "RUNNING" and arduino.percent == 70)
        motor_control.write_run_request(tmp_path, 40)
        assert _wait_until(lambda: arduino.percent == 40)

        arduino.state, arduino.percent = "SAFE", 0  # watchdog trip / Arduino reset

        assert _wait_until(lambda: arduino.state == "RUNNING")
        assert arduino.percent == 40  # the operator's speed, not the 70% boot default
    finally:
        port.stopped = True
