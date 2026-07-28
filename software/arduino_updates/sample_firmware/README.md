# Sample firmware: `motor_test`

Validation-only sketch for the OTA -> Raspberry Pi -> Arduino flashing
pipeline (see `software/arduino_updates/`). It drives a motor driver's
`RPWM`/`LPWM` pins (5 and 6) at a fixed ~65% duty cycle from boot, with no
serial commands and no telemetry — if the motor is turning slowly and
steadily after a deploy, the pipeline worked end-to-end.

This repo ships the `.ino` source only. Compiling Arduino sketches needs
the AVR toolchain (`avr-gcc`, board core files), which isn't part of this
Python package — compile it wherever you have the Arduino IDE or
`arduino-cli` installed, then copy the resulting `.hex` onto the Pi.

## Compile with `arduino-cli`

```bash
arduino-cli core install arduino:avr
arduino-cli compile --fqbn arduino:avr:uno motor_test --output-dir build
```

This produces `build/motor_test.ino.hex`.

## Deploy it

Copy the compiled `.hex` to wherever `ARDUINO_FIRMWARE_PATH` points on the
Pi (default `/etc/jetstan/firmware.hex`):

```bash
scp build/motor_test.ino.hex pi@<pi-host>:/tmp/firmware.hex
ssh pi@<pi-host> 'sudo mv /tmp/firmware.hex /etc/jetstan/firmware.hex'
```

On the next `jetstan-agent` startup (or `sudo systemctl restart jetstan-agent`),
the agent will detect the new firmware's fingerprint has changed, flash it,
and verify it — see `software/arduino_updates/__init__.py:check_and_flash`.
