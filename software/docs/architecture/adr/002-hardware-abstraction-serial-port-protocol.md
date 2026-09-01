# ADR-002: `SerialPort` Protocol boundary for the Arduino serial link

## Status
Accepted, 2026-08-27.

## Context
`sensors/serial_telemetry.py` (telemetry reading + ARM/TEST/SAFE motor
test sequencing) was the one hardware-facing module in the codebase with
no swappable adapter — `import serial` and `serial.Serial(port, baud,
...)` were called directly inside the application logic. Flashing
(`arduino_updates/flasher.py`) and toolchain provisioning
(`arduino_updates/provisioner.py`) already had `abc.ABC`-based adapters;
this was the gap.

Reading the file confirmed its entire interaction with the pyserial
object is exactly three things: `.readline()`, `.write(bytes)`, and use
as a context manager. Nothing else about pyserial's API is touched.

## Decision
Define `software.infrastructure.hardware.serial_port.SerialPort` as a
`typing.Protocol` with exactly that three-method surface. Provide
`open_real_serial_port()` (the only place that imports `pyserial`) and
`SimulatedSerialPort`. Refactor `start_serial_telemetry()` to accept an
optional `open_connection: Callable[[], SerialPort]` factory, defaulting
to the real one — **the existing public signature
`start_serial_telemetry(port, baud, state_dir)`, called by
`deployment/pipeline.py`, is unchanged.** Every line of the ARM/TEST/SAFE
sequencing and telemetry-parsing logic is untouched.

## Consequences
- `deployment/pipeline.py`'s call site required zero changes.
- `pyserial` is no longer a hard import-time dependency of
  `serial_telemetry.py`'s module load — it's imported lazily, only by
  `open_real_serial_port()`.
- The testbench (ADR-003) can now exercise the real ARM/TEST/SAFE state
  machine without any real hardware, any mock library, or any parallel
  reimplementation of the protocol.
- This Protocol does not (yet) cover flashing/provisioning's existing
  ABCs with a *simulated* implementation (e.g. `SimulatedFlasher`) — only
  the serial connection itself. A natural next increment if the
  testbench needs to also exercise firmware flashing end-to-end.
