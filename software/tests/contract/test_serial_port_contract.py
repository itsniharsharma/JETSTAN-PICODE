"""Contract tests: the same behavioral expectations applied to every
``SerialPort`` implementation.

``RealSerialPort`` (``open_real_serial_port``) is NOT run here - it
needs a real USB device, which this laptop doesn't have. That's stated
here explicitly rather than silently skipped: see
docs/architecture/testing-strategy.md for what this means for
`RealSerialPort`'s validation status (NOT VALIDATED by this suite,
by definition - the point of the contract is that
`SimulatedSerialPort` satisfying it is the evidence
`serial_telemetry.py` can trust either implementation equally, not
proof the real one behaves identically on real hardware).
"""

from __future__ import annotations

from typing import Callable

from software.infrastructure.hardware.serial_port import SerialPort, SimulatedSerialPort


def run_serial_contract_tests(make_port: Callable[[], SerialPort]) -> None:
    """The shared behavioral contract every SerialPort implementation
    must satisfy - called once per implementation below."""
    _assert_context_manager_returns_self(make_port())
    _assert_write_returns_byte_count(make_port())
    _assert_readline_returns_bytes_type(make_port())


def _assert_context_manager_returns_self(port: SerialPort) -> None:
    with port as entered:
        assert entered is port


def _assert_write_returns_byte_count(port: SerialPort) -> None:
    data = b"PING\n"
    result = port.write(data)
    assert result == len(data)


def _assert_readline_returns_bytes_type(port: SerialPort) -> None:
    result = port.readline()
    assert isinstance(result, bytes)


def test_simulated_serial_port_satisfies_the_contract() -> None:
    run_serial_contract_tests(lambda: SimulatedSerialPort([b"TLM:{}\n"]))


def test_simulated_serial_port_readline_returns_empty_bytes_once_exhausted() -> None:
    """Matches pyserial's own convention (b"" on read timeout) -
    application code depends on this, not a StopIteration."""
    port = SimulatedSerialPort([])
    assert port.readline() == b""
    assert port.readline() == b""  # calling again must not raise


def test_simulated_serial_port_records_every_write_verbatim() -> None:
    port = SimulatedSerialPort()
    port.write(b"ARM\n")
    port.write(b"TEST:50:2\n")
    assert port.written == [b"ARM\n", b"TEST:50:2\n"]


def test_simulated_serial_port_queue_line_appends_for_a_future_readline() -> None:
    port = SimulatedSerialPort()
    assert port.readline() == b""
    port.queue_line(b"STATE:SAFE:0\n")
    assert port.readline() == b"STATE:SAFE:0\n"


def test_simulated_serial_port_exit_marks_closed() -> None:
    port = SimulatedSerialPort()
    with port:
        assert port.closed is False
    assert port.closed is True
