# Sample firmware: `motor_test`

Sketch for the OTA -> Raspberry Pi -> Arduino flashing pipeline (see
`software/arduino_updates/`). It drives a motor driver's `RPWM`/`LPWM`
pins (5 and 6) at a duty cycle remotely adjustable from the dashboard
(20% at boot, until the first command arrives), and reports the
vehicle's real pack voltage and pack temperature over serial once a
second — see the wiring and protocol notes in `motor_test.ino`'s own
header comment. `software/sensors/serial_telemetry.py` reads that
serial output (and forwards speed commands back) on the Pi side;
`software/deployment/pipeline.py` starts it automatically once flashing
has settled.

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
