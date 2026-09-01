"""The hardware boundary ``sensors/serial_telemetry.py`` actually needs.

Confirmed by reading that file, not assumed: its entire read/write
surface against ``pyserial.Serial`` is exactly three things -
``readline() -> bytes``, ``write(data: bytes) -> int``, and use as a
context manager (``with serial.Serial(...) as connection:``). Nothing
else about pyserial's API leaks into the application logic (the ARM/
TEST/SAFE sequencing, telemetry-line parsing) at all. That means the
Protocol below is not a guess at what a hardware abstraction "should"
look like - it's the actual minimal surface the existing, working code
already uses, made explicit and swappable.

``RealSerialPort`` doesn't need to do anything but forward to
``pyserial.Serial`` - that class already satisfies this Protocol
structurally. ``SimulatedSerialPort`` is the one genuinely new thing:
same interface, driven by a scripted sequence of lines instead of a
real USB connection.
"""

from __future__ import annotations

from collections import deque
from typing import Protocol, runtime_checkable


@runtime_checkable
class SerialPort(Protocol):
    """The exact surface software.sensors.serial_telemetry actually uses."""

    def readline(self) -> bytes: ...

    def write(self, data: bytes) -> int: ...

    def __enter__(self) -> "SerialPort": ...

    def __exit__(self, *exc_info: object) -> None: ...


def open_real_serial_port(port: str, baud: int, timeout: float) -> SerialPort:
    """Open a real USB-serial connection to the Arduino.

    Deliberately the ONLY place that imports pyserial in the whole
    hardware boundary - ``sensors/serial_telemetry.py`` calls this
    instead of constructing ``serial.Serial(...)`` itself, so swapping
    in :class:`SimulatedSerialPort` for local/CI testing never requires
    pyserial to be installed at all.
    """
    import serial  # type: ignore[import-untyped]

    return serial.Serial(port, baud, timeout=timeout)


class SimulatedSerialPort:
    """A scripted stand-in for a real Arduino connection.

    ``readline()`` yields queued lines (bytes, no trailing newline
    required - callers already handle both), one per call, then keeps
    returning ``b""`` (pyserial's own convention for "no line within
    the read timeout") once exhausted - this must never raise
    StopIteration into application code that has no reason to expect
    one. Every ``write()`` is recorded verbatim in :attr:`written`, so a
    test can assert exactly what the application sent (e.g. that it
    really did write ``b"ARM\\n"`` at the right point in a sequence).

    Not thread-safe by design - matches the real connection's own
    single-owner-thread contract (see serial_telemetry.py's module
    docstring on why exactly one thread ever touches the port).
    """

    def __init__(self, lines: list[bytes] | None = None) -> None:
        self._pending: deque[bytes] = deque(lines or [])
        self.written: list[bytes] = []
        self.closed = False

    def queue_line(self, line: bytes) -> None:
        """Append one more line for a future readline() call - lets a
        scenario push lines dynamically (e.g. in response to what the
        application just wrote), not just pre-script everything upfront."""
        self._pending.append(line)

    def readline(self) -> bytes:
        if not self._pending:
            return b""
        return self._pending.popleft()

    def has_pending(self) -> bool:
        """True while queued lines remain unread.

        Test-only surface (not part of the ``SerialPort`` Protocol
        ``serial_telemetry.py`` uses) - lets a caller such as
        ``testbench.run`` wait for a scripted scenario to actually
        finish being consumed by the reader thread instead of guessing a
        fixed wall-clock delay (see that module's own docstring on why a
        fixed delay isn't safe for a long scenario)."""
        return bool(self._pending)

    def write(self, data: bytes) -> int:
        self.written.append(data)
        return len(data)

    def __enter__(self) -> "SimulatedSerialPort":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.closed = True
