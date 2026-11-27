"""Runs the real, unmodified software.sensors.serial_telemetry machinery
against every testbench scenario - the same thing `python -m testbench`
does standalone, wired into pytest so it's part of the regular suite.

Not a fake/parallel implementation of the ARM/TEST/SAFE protocol: these
tests exercise the actual production code path
(``start_serial_telemetry`` -> ``_read_and_publish_forever``), with only
the serial connection itself swapped for
``testbench.scenarios.ReactiveSimulatedSerialPort`` - see
``software/infrastructure/hardware/serial_port.py``'s own docstring for
why that swap is safe (it's the exact, confirmed-minimal surface the
real code already used).

Each scenario runs exactly once (parametrized, not duplicated across
multiple test functions) - several of these scenarios have real
wall-clock waits built in (sensor_dropout waits out
``telemetry_store.STALE_AFTER_SECONDS``; the motor-test scenarios wait
for the real ARM/TEST/SAFE heartbeat cadence), so running each twice
would double this file's real runtime for no extra coverage.
"""

from __future__ import annotations

import pytest

from testbench.run import run_scenario

# One required substring per scenario, checked against run_scenario's own
# `detail` string - proves not just "passed" but the SPECIFIC expected
# outcome (the right reason code, the right final state) actually
# happened, not merely that nothing raised.
_EXPECTED_DETAIL_SUBSTRINGS = {
    "normal_operation": "pack_voltage_v=378",
    "sensor_dropout": "stale",
    "malformed_telemetry": "pack_voltage_v=378",
    "temperature_sensor_invalid": "pack_temp_valid=False",
    "normal_drive": "latest reading",
    "charging": "latest reading",
    "fast_charging": "latest reading",
    "thermal_rise": "latest reading",
    "low_soc": "latest reading",
    "battery_degradation": "latest reading",
    "motor_test_pass": "'final_state': 'SAFE'",
    "motor_test_arduino_not_responding": "ARDUINO_NOT_RESPONDING",
    "motor_test_arm_rejected": "UNEXPECTED_STATE",
    "motor_test_test_command_rejected": "TEST_REJECTED",
    "motor_run_continuous": "then stopped: motor stopped",
    "motor_run_stopped_by_arduino": "did not restart",
}


@pytest.mark.parametrize("scenario_name", sorted(_EXPECTED_DETAIL_SUBSTRINGS))
def test_scenario(scenario_name: str) -> None:
    passed, detail = run_scenario(scenario_name)
    assert passed, detail
    assert _EXPECTED_DETAIL_SUBSTRINGS[scenario_name] in detail, detail
