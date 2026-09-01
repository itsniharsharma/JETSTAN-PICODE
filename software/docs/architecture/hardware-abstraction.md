# Hardware Abstraction

## The one real hardware boundary in this project

There is **no CAN bus, no GPIO, no generic MCU layer** in this codebase
— confirmed by reading every hardware-adjacent module during this
migration's reconnaissance phase, not assumed from filenames. The only
physical hardware link is **USB-serial to an Arduino** running a custom
line-protocol firmware (`arduino_updates/sample_firmware/motor_test/motor_test.ino`).

Two hardware-facing concerns exist, and they already had ABC-based
adapters *before* this migration:

- **Flashing** — `arduino_updates/flasher.py`: `BoardFlasher(abc.ABC)`,
  concrete `AVRDudeFlasher`.
- **Toolchain provisioning** — `arduino_updates/provisioner.py`:
  `ToolchainProvisioner(abc.ABC)`, concrete `ArduinoAVRProvisioner`.

What was missing, and what this migration added: an adapter for the
**serial connection itself** — reading telemetry and driving the
ARM/TEST/SAFE motor-test handshake.

## `software.infrastructure.hardware.serial_port`

```python
class SerialPort(Protocol):
    def readline(self) -> bytes: ...
    def write(self, data: bytes) -> int: ...
    def __enter__(self) -> "SerialPort": ...
    def __exit__(self, *exc_info: object) -> None: ...
```

This is **not a guessed interface** — it's the exact, confirmed-minimal
surface `sensors/serial_telemetry.py` already used against
`pyserial.Serial` before this migration. Nothing else about pyserial's
API leaks into the ARM/TEST/SAFE sequencing or telemetry parsing logic.

Two implementations:

- `open_real_serial_port(port, baud, timeout) -> SerialPort` — the only
  place in the whole hardware boundary that imports `pyserial`. Returns
  a real `serial.Serial(...)`, which already satisfies the Protocol
  structurally.
- `SimulatedSerialPort` — a scripted stand-in. `readline()` pops from a
  queue (returning `b""`, pyserial's own "nothing within the timeout"
  convention, once exhausted); `write()` is recorded verbatim so a test
  can assert exactly what the application sent.
- `testbench.scenarios.ReactiveSimulatedSerialPort` (subclass) — also
  queues a scripted reply whenever the application writes something a
  scenario recognizes, which is what makes the ARM/TEST/SAFE handshake
  simulatable at all (a real Arduino only ever speaks in response).

## How `sensors/serial_telemetry.py` uses it

```python
def start_serial_telemetry(
    port: str, baud: int, state_dir: Path,
    open_connection: Callable[[], SerialPort] | None = None,
) -> None:
    ...
```

`open_connection` defaults to `None`, which resolves to
`open_real_serial_port(port, baud, ...)` — **the public signature
production code (`deployment/pipeline.py`) already calls is unchanged.**
Passing an explicit `open_connection` (what the testbench does) is
purely additive. Every line of the ARM/TEST/SAFE sequencing, telemetry
parsing, and replay-protection logic inside `_read_and_publish_forever`
is **completely unmodified** — it was already written entirely in terms
of `connection.readline()`/`connection.write()`, so introducing the
Protocol required zero changes to that logic, only to how the connection
gets opened.

## Verified, not assumed

`python -m testbench` (or `pytest tests/hardware_sim/`) runs this exact,
unmodified code end-to-end against all 8 scenarios and asserts on real
resulting state (telemetry files, motor-test result files) — see
[testbench.md](testbench.md).
