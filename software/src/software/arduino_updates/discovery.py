"""Serial port discovery for connected Arduino-compatible boards.

Deliberately dependency-free (no ``pyserial``): the only thing needed
to find a board is which ``/dev/ttyUSB*``/``/dev/ttyACM*`` device nodes
currently exist, which a plain ``glob`` already answers.
"""

from __future__ import annotations

import glob
import logging
import os

from software.arduino_updates.exceptions import (
    AmbiguousBoardError,
    ArduinoPermissionError,
    BoardNotFoundError,
)

logger = logging.getLogger(__name__)

_PORT_GLOBS = ("/dev/ttyUSB*", "/dev/ttyACM*")
AUTO_PORT = "auto"


def list_candidate_ports() -> list[str]:
    """Return every matching serial device node currently present, sorted."""
    ports: list[str] = []
    for pattern in _PORT_GLOBS:
        ports.extend(glob.glob(pattern))
    return sorted(ports)


def resolve_port(configured_port: str) -> str:
    """Pick the serial port to flash.

    An explicit path (anything other than ``"auto"``) is used as-is,
    after confirming it exists and is accessible. ``"auto"`` requires
    exactly one candidate board: zero means nothing is connected, and
    more than one means guessing would risk flashing the wrong board,
    so both are treated as errors rather than silently picking one.
    """
    if configured_port and configured_port != AUTO_PORT:
        _check_accessible(configured_port)
        return configured_port

    candidates = list_candidate_ports()
    if not candidates:
        raise BoardNotFoundError(
            "No Arduino-compatible serial port found "
            "(checked /dev/ttyUSB* and /dev/ttyACM*)."
        )
    if len(candidates) > 1:
        raise AmbiguousBoardError(
            f"Multiple serial ports found ({', '.join(candidates)}); "
            "set ARDUINO_PORT to the one to use."
        )

    port = candidates[0]
    _check_accessible(port)
    return port


def _check_accessible(port: str) -> None:
    if not os.path.exists(port):
        raise BoardNotFoundError(f"Configured serial port {port} does not exist.")
    if not os.access(port, os.R_OK | os.W_OK):
        raise ArduinoPermissionError(
            f"Permission denied opening {port} "
            "(is the service user in the 'dialout' group?)."
        )
