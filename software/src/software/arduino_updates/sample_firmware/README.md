# Sample firmware: `motor_test`

Sketch for the OTA -> Raspberry Pi -> Arduino flashing pipeline (see
`software/arduino_updates/`). This is the deterministic, hardware-facing
side of the Linux <-> Arduino boundary: the Pi is never the real-time
motor controller and can only ask this firmware to run a bounded,
explicitly-armed test - see "Motor safety state machine" below - plus it
reports the vehicle's real pack voltage and pack temperature over serial
once a second. `software/sensors/serial_telemetry.py` (the sole owner of
the serial connection) reads that output and sequences motor tests on
the Pi side; `software/deployment/pipeline.py` starts it automatically
once flashing has settled.

This is a development/bring-up MCU target, not final production
hardware - see `TECHNICAL.md`'s "Linux <-> MCU boundary" section at the
repo root for how this is expected to migrate to a production MCU later
without the Linux side needing a rewrite.

## Motor safety state machine

```
BOOT -> SAFE                 always, unconditionally - motor at 0%
SAFE -> ARMED                 on ARM
ARMED -> RUNNING              on a valid, in-bounds TEST command
RUNNING -> SAFE                duration expiry, STOP, DISARM, invalid
                                command, or host communication timeout
ARMED -> SAFE                  STOP, DISARM, or host communication timeout
```

The motor is at 0% in every state except RUNNING. Booting, being
flashed, or being armed never spins the motor - only an explicit,
in-bounds `TEST` command received while `ARMED` does. See
`motor_test.ino`'s own header comment for the exact protocol, the
firmware-enforced `MAX_TEST_PERCENT`/`MAX_TEST_DURATION_S` limits (95%
and 5s for this build), and the host-communication watchdog that forces
`SAFE` if the Pi stops talking. **The Arduino enforces these limits
independently - the Pi's own CLI-side validation is a convenience, never
the safety boundary.**

Run the bounded test explicitly (never automatic - not from install,
flash, or agent startup):

```bash
jetstan-ev test-motor --target 10 --duration 5
```

Temperature reads are CRC-8 validated against the DS18B20's own
scratchpad checksum — a bad read (most commonly: no pull-up resistor on
the data line) is rejected and the last good value is kept, rather than
reporting a plausible-looking wrong number.

## Normal workflow: you don't compile this by hand

By default (`ARDUINO_AUTO_COMPILE=true`, the default), the agent compiles
this sketch itself via `arduino-cli` on every restart (skipping the
compile if the source hasn't changed), then flashes and verifies it if the
output changed. As long as the one-time host setup in
[INSTALL.md](../../../../jetstan-agent/INSTALL.md) has been done once (`avrdude` +
`arduino-cli` installed), editing this `.ino`, bumping the package
version, and `python -m twine upload dist/*` is the entire workflow — no
SSH, no manual `arduino-cli`/`cp` commands. See `software/arduino_updates/compiler.py`.

## Manual workflow (only if `ARDUINO_AUTO_COMPILE=false`)

If you've disabled on-device compiling — e.g. testing a different board's
build system — you're responsible for compiling and deploying the `.hex`
yourself:

```bash
arduino-cli core install arduino:avr
arduino-cli compile --fqbn arduino:avr:uno motor_test --output-dir build
scp build/motor_test.ino.hex pi@<pi-host>:/tmp/firmware.hex
ssh pi@<pi-host> 'sudo mv /tmp/firmware.hex $ARDUINO_FIRMWARE_PATH'
```

On the next `jetstan-agent` startup (or `sudo systemctl restart jetstan-agent`),
the agent will detect the new firmware's fingerprint has changed, flash it,
and verify it — see `software/arduino_updates/__init__.py:check_and_flash`.
