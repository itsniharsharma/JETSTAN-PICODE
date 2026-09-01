# ADR-003: Scenario-based testbench, not random-walk simulation

## Status
Accepted, 2026-08-27.

## Context
`software.gen_sample.simulator.SensorSimulator` already exists and
generates plausible battery/speed telemetry via a random-walk (small
nudges from the previous value) — useful for a live demo dashboard, but
not deterministic or assertable, and it feeds the *dashboard's* SOC path,
not the Arduino serial link at all. There was no simulator for the
serial protocol (telemetry + ARM/TEST/SAFE) prior to this migration.

## Decision
Build `testbench/scenarios.py`: named, deterministic scenarios
(`normal_operation`, `sensor_dropout`, `malformed_telemetry`,
`temperature_sensor_invalid`, `motor_test_pass`,
`motor_test_arduino_not_responding`, `motor_test_arm_rejected`,
`motor_test_test_command_rejected`), each a fixed script of wire-format
lines (confirmed against the real parsers, not invented) or, for the
motor-test cases, a reactive script (`ReactiveSimulatedSerialPort`) that
replies to what the application writes — necessary because a real
Arduino only ever speaks in response, so a flat pre-scripted list can't
represent the ARM/TEST/SAFE handshake.

Fault injection lives in the same scenario list, not a separate
mechanism: `motor_test_arduino_not_responding` (no PONG),
`motor_test_arm_rejected` (rejected at ARM), `motor_test_test_command_rejected`
(rejected at TEST) each exercise a distinct, real failure path already
present in `serial_telemetry.py`'s `_classify_failure_reason`.

`testbench/run.py` provides `python -m testbench` (per the brief's
section 17) and is also imported directly by `tests/hardware_sim/` so
the CLI tool and the pytest suite share one source of truth for what
"passing" means per scenario.

## Consequences
- Caught a real bug during development: the first version of
  `motor_test_rejected` asserted `FAILURE_TEST_REJECTED` for an
  ARM-stage rejection, but the real classifier maps that to
  `FAILURE_UNEXPECTED_STATE` (`TEST_REJECTED` is TEST-stage only). Found
  by actually running the scenario against the real code, corrected, and
  a second scenario (`motor_test_test_command_rejected`) added to cover
  the case the original was meant to test.
- Scoped to the Arduino serial link only (see
  [testbench.md](../testbench.md)'s "Scope" section) — a scenario-based
  simulator for the battery/vehicle telemetry stream is a reasonable
  future increment, not built in this pass.
- Real wall-clock waits (staleness timeout, motor-test heartbeat
  cadence) mean the full scenario suite takes real seconds to run
  (currently ~15-20s), not milliseconds — an accepted tradeoff for
  testing the actual timing-dependent logic rather than a fake speeded-up
  clock.
