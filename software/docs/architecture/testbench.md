# Laptop Testbench

## Run it

```bash
cd software
python -m testbench                            # all 8 scenarios
python -m testbench --scenario motor_test_pass  # just one
```

Also runnable as pytest: `pytest tests/hardware_sim/`.

## What it actually does

```
scenario (testbench/scenarios.py)
        ↓
ReactiveSimulatedSerialPort - queues scripted TLM:/STATE:/PONG: lines,
        reacts to the application's own PING/ARM/TEST:/STATUS writes
        ↓
start_serial_telemetry(port, baud, state_dir, open_connection=...)
        - the SAME function deployment/pipeline.py calls in production
        ↓
_read_and_publish_forever - completely unmodified application logic
        ↓
writes to /var/lib/jetstan/*.json equivalents (a tmp dir in tests)
        ↓
testbench/run.py reads those files back and asserts the expected outcome
```

## The 8 scenarios (`testbench/scenarios.py`)

| Scenario | Exercises | Expected outcome |
|---|---|---|
| `normal_operation` | Steady `TLM:` readings | Latest reading matches |
| `sensor_dropout` | Readings stop arriving | Goes stale after `telemetry_store.STALE_AFTER_SECONDS` |
| `malformed_telemetry` | Garbage/partial lines mixed with good ones | Ignored, recovers on the next good line |
| `temperature_sensor_invalid` | `t_valid=False` in a `TLM:` frame | `pack_temp_valid=False` reported, not silently coerced |
| `motor_test_pass` | Full PING→PONG→ARM→ARMED→TEST→RUNNING→SAFE | `passed=True`, `final_state=SAFE` |
| `motor_test_arduino_not_responding` | No `PONG:` ever arrives | `FAILURE_ARDUINO_NOT_RESPONDING` |
| `motor_test_arm_rejected` | Arduino stays `SAFE` instead of `ARMED` | `FAILURE_UNEXPECTED_STATE` |
| `motor_test_test_command_rejected` | Arduino ARMs but refuses `TEST:` | `FAILURE_TEST_REJECTED` |

The last three are fault injection: each was verified against the real
`_classify_failure_reason` function, not assumed — the first version of
`motor_test_arm_rejected` asserted the wrong reason code
(`TEST_REJECTED`) until an actual test run against the real classifier
caught it and it was corrected to `UNEXPECTED_STATE`.

## Scope

Scoped specifically to the Arduino serial link — the only real hardware
boundary this project has. **Not covered yet**: a scenario-based
simulator for the *battery/vehicle* telemetry stream
(`software.gen_sample.simulator.SensorSimulator`, which already exists
and is already usable standalone but is a smooth random-walk, not
deterministic/scenario-based) — a reasonable next increment, not done in
this pass.

## Not simulated: CAN, GPIO, generic MCU

Because none of those exist in this codebase. Firmware flashing already
had its own ABC-based adapter (`arduino_updates/flasher.py`) before this
migration; a `SimulatedFlasher` implementing that same `BoardFlasher`
ABC would be the natural next piece if flashing itself needs to be
testbench-driven — not built in this pass (the testbench's actual value
so far is the serial *telemetry/motor-test* link, which had zero
simulation coverage before).
