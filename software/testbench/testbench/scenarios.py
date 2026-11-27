"""Deterministic scenarios for the Arduino serial link, plus fault
injection - each produces a :class:`Scenario` that
``ReactiveSimulatedSerialPort`` plays back through the exact wire format
``software.sensors.serial_telemetry`` already parses
(``_parse_line``/``_parse_state_line``/``_parse_pong_line``), confirmed
by reading those functions, not invented.

Two kinds of scenario:

- **Telemetry-only** (``normal_operation``, ``sensor_dropout``,
  ``malformed_telemetry``, ``temperature_sensor_invalid``): a fixed list
  of lines the "Arduino" sends, no reaction to what the application
  writes.
- **Motor-test** (``motor_test_pass``, ``motor_test_arduino_not_responding``,
  ``motor_test_rejected``): scripted as *reactions* to what the
  application writes (PING -> PONG, ARM -> STATE:ARMED, ...) - a real
  Arduino only ever speaks in response, so a flat pre-scripted line list
  can't represent the handshake; ``ReactiveSimulatedSerialPort`` below
  is what makes that possible without touching serial_telemetry.py.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Callable

from software.infrastructure.hardware.serial_port import SimulatedSerialPort
from testbench.virtual_vehicle import BatteryPack, DriveMode, VirtualVehicle


def _tlm_line(voltage_v: float, temp_c: float, temp_valid: bool | None = True) -> bytes:
    payload: dict[str, object] = {"v": voltage_v, "t": temp_c}
    if temp_valid is not None:
        payload["t_valid"] = temp_valid
    return f"TLM:{json.dumps(payload)}\n".encode("ascii")


def _vehicle_scenario(
    name: str, description: str, mode: DriveMode, duration_seconds: float, **vehicle_kwargs: object
) -> "Scenario":
    """Drive a VirtualVehicle through one steady mode and turn every
    resulting reading into a real TLM: line - the physics come from
    testbench.virtual_vehicle, never invented here."""
    vehicle = VirtualVehicle(seed=hash(name) % (2**31), **vehicle_kwargs)  # type: ignore[arg-type]
    lines = [_tlm_line(r.pack_voltage_v, r.pack_temp_c) for r in vehicle.run(mode, duration_seconds)]
    return Scenario(name, description, lines=lines)


# Replies are either a fixed list, or a callable given the written bytes -
# the latter lets a scenario keep its own state (see _StatefulArduino).
WriteReaction = tuple[Callable[[bytes], bool], "list[bytes] | Callable[[bytes], list[bytes]]"]


@dataclass
class Scenario:
    name: str
    description: str
    lines: list[bytes] = field(default_factory=list)
    write_reactions: list[WriteReaction] = field(default_factory=list)


class ReactiveSimulatedSerialPort(SimulatedSerialPort):
    """A :class:`SimulatedSerialPort` that also queues a scripted reply
    whenever the application writes something a scenario's
    ``write_reactions`` recognizes - the minimum needed to simulate the
    ARM/TEST/SAFE handshake."""

    def __init__(self, scenario: Scenario) -> None:
        super().__init__(list(scenario.lines))
        self._reactions = scenario.write_reactions
        self.scenario = scenario

    def write(self, data: bytes) -> int:
        result = super().write(data)
        for predicate, replies in self._reactions:
            if predicate(data):
                for reply in replies(data) if callable(replies) else replies:
                    self.queue_line(reply)
                break
        return result


# ---- Telemetry-only scenarios ----


def normal_operation(ticks: int = 5) -> Scenario:
    """Steady TLM readings, no faults - the happy path."""
    lines = [_tlm_line(378.0 + i * 0.1, 26.0 + i * 0.2) for i in range(ticks)]
    return Scenario("normal_operation", "Steady telemetry, no faults.", lines=lines)


def sensor_dropout() -> Scenario:
    """A few good readings, then silence.

    ``telemetry_store.read_latest_telemetry`` should report the reading
    unavailable once ``STALE_AFTER_SECONDS`` of real time passes with no
    new write - this scenario supplies the "then silence" half; the
    staleness check itself is exercised by waiting in the test, not by
    anything this scenario does.
    """
    lines = [_tlm_line(378.0, 26.0), _tlm_line(377.5, 26.2)]
    return Scenario("sensor_dropout", "Telemetry stops arriving mid-stream.", lines=lines)


def malformed_telemetry() -> Scenario:
    """Garbage on the wire must be ignored, not crash the reader."""
    lines = [
        b"TLM:{not valid json\n",
        b"some unrelated boot banner noise\n",
        _tlm_line(378.0, 26.0),  # recovers on the next good line
    ]
    return Scenario("malformed_telemetry", "Bad/partial lines must be ignored, not fatal.", lines=lines)


# ---- Vehicle-driven telemetry scenarios (physics from testbench.virtual_vehicle) ----


def normal_drive() -> Scenario:
    """Steady discharge current under normal driving - voltage sags
    plausibly, temperature rises gently. Physics come entirely from
    VirtualVehicle, not hand-authored numbers."""
    return _vehicle_scenario(
        "normal_drive", "Steady discharge under normal driving.", DriveMode.NORMAL_DRIVE, duration_seconds=20
    )


def charging() -> Scenario:
    """Sustained charge current - voltage recovers toward nominal."""
    return _vehicle_scenario("charging", "Sustained charging current.", DriveMode.CHARGING, duration_seconds=20)


def fast_charging() -> Scenario:
    """Higher charge current than `charging` - more pronounced voltage
    recovery and heating per tick."""
    return _vehicle_scenario(
        "fast_charging", "High-current fast charging.", DriveMode.FAST_CHARGING, duration_seconds=20
    )


def thermal_rise() -> Scenario:
    """Sustained heavy load (ACCELERATION, the highest-current mode) for
    long enough that pack_temp_c should be visibly higher at the end
    than at the start - the assertion in the corresponding test checks
    the trend, not a specific temperature."""
    return _vehicle_scenario(
        "thermal_rise", "Sustained high-current load drives pack temperature up.",
        DriveMode.ACCELERATION, duration_seconds=120,
    )


def low_soc() -> Scenario:
    """Pack voltage already near its floor when telemetry starts - the
    dashboard's own Coulomb-counting SOC (calculate_soc) would already
    read low from prior discharge; this scenario supplies the low-voltage
    telemetry a nearly-empty pack would actually report."""
    pack = BatteryPack(open_circuit_voltage_v=310.0, pack_voltage_v=310.0)
    return _vehicle_scenario(
        "low_soc", "Pack voltage near its floor, as if already nearly empty.",
        DriveMode.NORMAL_DRIVE, duration_seconds=10, pack=pack,
    )


def battery_degradation() -> Scenario:
    """Many simulated drive+charge cycles before telemetry starts - the
    resulting readings come from a pack with measurably reduced
    true_soh_fraction and higher internal resistance, both of which
    should show up as more pronounced voltage sag for the same current
    than a fresh pack (see thermal_rise/normal_drive for the fresh-pack
    baseline)."""
    vehicle = VirtualVehicle(seed=99)
    for _ in range(15):
        vehicle.run(DriveMode.ACCELERATION, duration_seconds=600)
        vehicle.run(DriveMode.FAST_CHARGING, duration_seconds=600)
    lines = [_tlm_line(r.pack_voltage_v, r.pack_temp_c) for r in vehicle.run(DriveMode.NORMAL_DRIVE, duration_seconds=10)]
    return Scenario(
        "battery_degradation", "Telemetry from a pack already degraded by many simulated cycles.", lines=lines
    )


def temperature_sensor_invalid() -> Scenario:
    """``t_valid=False`` - the DS18B20 hasn't produced a CRC-valid
    reading since boot yet (see telemetry_store.RealSensorReading's own
    docstring on this exact flag)."""
    lines = [_tlm_line(378.0, 25.0, temp_valid=False)]
    return Scenario(
        "temperature_sensor_invalid", "pack_temp_c present but flagged not-yet-valid.", lines=lines
    )


# ---- Motor-test scenarios (fault injection lives here: ARDUINO_NOT_RESPONDING / TEST_REJECTED) ----


def motor_test_pass() -> Scenario:
    """A cooperative Arduino: PING->PONG, ARM->ARMED, TEST->RUNNING->SAFE."""
    return Scenario(
        "motor_test_pass",
        "Full ARM/TEST/SAFE handshake succeeds.",
        write_reactions=[
            (lambda w: w == b"PING\n", [b"PONG:1.0.0:uno\n"]),
            (lambda w: w == b"ARM\n", [b"STATE:ARMED:0\n"]),
            (lambda w: w.startswith(b"TEST:"), [b"STATE:RUNNING:0\n"]),
            (lambda w: w == b"STATUS\n", [b"STATE:SAFE:0\n"]),
        ],
    )


def motor_test_arduino_not_responding() -> Scenario:
    """Fault injection: no PONG ever arrives - Arduino unplugged/dead.

    Expect ``FAILURE_ARDUINO_NOT_RESPONDING`` (serial_telemetry.py) after
    ``_PONG_TIMEOUT_SECONDS``.
    """
    return Scenario(
        "motor_test_arduino_not_responding", "PING sent, no PONG ever arrives."
    )


def motor_test_arm_rejected() -> Scenario:
    """Fault injection: Arduino refuses the ARM request (e.g. its own
    safety interlock is tripped) - stays SAFE instead of going ARMED.

    Confirmed against the real classifier
    (serial_telemetry._classify_failure_reason): a non-timeout rejection
    at the "awaiting_armed" stage maps to ``FAILURE_UNEXPECTED_STATE``,
    NOT ``FAILURE_TEST_REJECTED`` (that code is reserved for a rejection
    one stage later - see motor_test_test_command_rejected below). An
    earlier version of this scenario asserted the wrong reason code;
    caught by actually running it through the real classifier, not by
    inspection.
    """
    return Scenario(
        "motor_test_arm_rejected",
        "Arduino refuses the ARM request (stays SAFE).",
        write_reactions=[
            (lambda w: w == b"PING\n", [b"PONG:1.0.0:uno\n"]),
            (lambda w: w == b"ARM\n", [b"STATE:SAFE:0\n"]),
        ],
    )


def motor_test_test_command_rejected() -> Scenario:
    """Fault injection: Arduino ARMs successfully but then refuses the
    TEST command itself (stays ARMED instead of going RUNNING).
    Expect ``FAILURE_TEST_REJECTED`` - the "awaiting_running" stage is
    the only one that classifier maps to that specific code.
    """
    return Scenario(
        "motor_test_test_command_rejected",
        "Arduino ARMs but refuses the TEST command (stays ARMED).",
        write_reactions=[
            (lambda w: w == b"PING\n", [b"PONG:1.0.0:uno\n"]),
            (lambda w: w == b"ARM\n", [b"STATE:ARMED:0\n"]),
            (lambda w: w.startswith(b"TEST:"), [b"STATE:ARMED:0\n"]),
        ],
    )


# ---- Continuous-run scenarios (RUN:<pct>, no duration limit) ----


class _StatefulArduino:
    """Mirrors motor_test.ino's SAFE/ARMED/RUNNING state machine closely
    enough for the continuous-run handshake: ARM only from SAFE, RUN from
    ARMED (or while already running - a speed change) and only up to
    MAX_RUN_PERCENT, STOP from anywhere, and STATUS reporting the current
    state. ``trip_after_running`` simulates the firmware stopping on its
    own (watchdog/reset) right after the run starts."""

    MAX_RUN_PERCENT = 100

    def __init__(self, *, trip_after_running: bool = False) -> None:
        self.state, self.percent = "SAFE", 0
        self._trip_after_running = trip_after_running

    def _report(self) -> list[bytes]:
        return [f"STATE:{self.state}:{self.percent}\n".encode("ascii")]

    def arm(self, _written: bytes) -> list[bytes]:
        if self.state == "SAFE":
            self.state = "ARMED"
        return self._report()

    def run(self, written: bytes) -> list[bytes]:
        try:
            percent = int(written[len(b"RUN:"):].strip())
        except ValueError:
            return []  # malformed - ignored, like the firmware
        if self.state in ("ARMED", "RUNNING") and 0 < percent <= self.MAX_RUN_PERCENT:
            self.state, self.percent = "RUNNING", percent
            return self._report()
        return []  # rejected - ignored, state unchanged

    def status(self, _written: bytes) -> list[bytes]:
        if self._trip_after_running and self.state == "RUNNING":
            self.state, self.percent = "SAFE", 0
        return self._report()

    def stop(self, _written: bytes) -> list[bytes]:
        self.state, self.percent = "SAFE", 0
        return self._report()

    def reactions(self) -> list[WriteReaction]:
        return [
            (lambda w: w == b"PING\n", [b"PONG:0.2.0:uno\n"]),
            (lambda w: w == b"ARM\n", self.arm),
            (lambda w: w.startswith(b"RUN:"), self.run),
            (lambda w: w == b"STATUS\n", self.status),
            (lambda w: w == b"STOP\n", self.stop),
        ]


def motor_run_continuous() -> Scenario:
    """A cooperative Arduino: ARM -> RUN:70 keeps RUNNING across many
    heartbeats, until STOP."""
    return Scenario(
        "motor_run_continuous",
        "Continuous run keeps running until an explicit stop.",
        write_reactions=_StatefulArduino().reactions(),
    )


def motor_run_stopped_by_arduino() -> Scenario:
    """Fault injection: the Arduino drops back to SAFE on its own while
    running (watchdog/reset). The host must notice and must NOT re-ARM or
    re-RUN by itself - starting the motor is always a human decision."""
    return Scenario(
        "motor_run_stopped_by_arduino",
        "Arduino stops on its own mid-run; host must not restart it.",
        write_reactions=_StatefulArduino(trip_after_running=True).reactions(),
    )


ALL_SCENARIOS: dict[str, Callable[[], Scenario]] = {
    "normal_operation": normal_operation,
    "sensor_dropout": sensor_dropout,
    "malformed_telemetry": malformed_telemetry,
    "temperature_sensor_invalid": temperature_sensor_invalid,
    "normal_drive": normal_drive,
    "charging": charging,
    "fast_charging": fast_charging,
    "thermal_rise": thermal_rise,
    "low_soc": low_soc,
    "battery_degradation": battery_degradation,
    "motor_test_pass": motor_test_pass,
    "motor_test_arduino_not_responding": motor_test_arduino_not_responding,
    "motor_test_arm_rejected": motor_test_arm_rejected,
    "motor_test_test_command_rejected": motor_test_test_command_rejected,
    "motor_run_continuous": motor_run_continuous,
    "motor_run_stopped_by_arduino": motor_run_stopped_by_arduino,
}
