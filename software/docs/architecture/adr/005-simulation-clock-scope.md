# ADR-005: No global `SimulatedClock` — narrow, targeted use of real time where it's already correct

## Status
Accepted, 2026-08-27.

## Context
The brief asks to "investigate whether the runtime currently depends on
real wall-clock time" and introduce a `RealClock`/`SimulatedClock`
abstraction "where timing materially affects correctness," explicitly
warning not to introduce it everywhere.

Grep confirmed 8 files use `time.time()`/`time.sleep()`/`time.monotonic()`:
`serial_telemetry.py` (motor-test timeouts: `_PONG_TIMEOUT_SECONDS`,
`_ARM_CONFIRM_TIMEOUT_SECONDS`, etc. — all 1-6 second real safety
timeouts), `telemetry_store.py` (`STALE_AFTER_SECONDS=5.0`),
`motor_control.py`, `cli.py` (`_CLI_TIMEOUT_SECONDS=20.0`),
`arduino_updates/provisioner.py`/`flasher.py` (retry delays),
`gen_sample/simulator.py`.

## Decision
**Do not build a global clock abstraction.** Every real-time use found
is either:
1. A genuine safety timeout being tested (motor-test ARM/TEST/SAFE
   sequencing, telemetry staleness) — speeding these up with a fake
   clock would test the fake clock's behavior, not the real timeout
   logic. `tests/hardware_sim/` and the testbench already exercise these
   correctly using real (short, 1-8 second) wall-clock waits.
2. A retry/backoff delay (flasher/provisioner) with no correctness
   dependency on exact timing.

Instead, `testbench/virtual_vehicle.py`'s own `dt_seconds` parameter
*is* the targeted "simulated time" mechanism the brief asks for, scoped
to where it actually matters: `VirtualVehicle.run(mode, duration_seconds=600)`
simulates 10 minutes of vehicle operation in however long the Python
loop takes to execute (milliseconds), because the battery physics model
is driven by an explicit `dt` parameter, not real `time.sleep()` calls.
`tests/system/test_sil_soc.py::test_battery_degradation_...` simulates
dozens of drive+charge cycles (many hours of vehicle time) in well under
a second, real-time.

## Consequences
- No `RealClock`/`SimulatedClock` protocol exists in
  `serial_telemetry.py` or anywhere in the safety-critical timeout path
  — those stay real-time, deliberately.
- Long-duration vehicle-state scenarios (degradation, extended
  thermal rise) are fast in tests because `VirtualVehicle` was designed
  around an explicit `dt` from the start, not because production timing
  code was made fake-clock-aware.
- If a future need arises to fake-accelerate an actual protocol timeout
  in a test (not just vehicle physics), that would need a real
  `Callable[[], float]` injection point added to `serial_telemetry.py`
  at that time — not preemptively built here.
