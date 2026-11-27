"""Structured exceptions for Arduino firmware update operations.

Every failure mode the OTA integration needs to distinguish (missing
board, bad permissions, timeout, verification mismatch, ...) gets its
own subclass of :class:`ArduinoUpdateError`, so callers can catch or
log precisely what happened instead of parsing error strings.
"""

from __future__ import annotations


class ArduinoUpdateError(RuntimeError):
    """Base class for all Arduino firmware update errors."""


class BoardNotFoundError(ArduinoUpdateError):
    """No connected Arduino board could be found (disconnected or no serial port)."""


class AmbiguousBoardError(ArduinoUpdateError):
    """Multiple candidate serial ports exist and none is configured explicitly."""


class ArduinoPermissionError(ArduinoUpdateError):
    """The serial port exists but the process lacks permission to open it."""


class FirmwareNotFoundError(ArduinoUpdateError):
    """The configured firmware file does not exist or can't be read."""


class UnsupportedBoardError(ArduinoUpdateError):
    """ARDUINO_BOARD (or its family) has no registered profile/flasher."""


class CompileError(ArduinoUpdateError):
    """The sketch could not be compiled: toolchain missing, or a build failure."""


class FlashTimeoutError(ArduinoUpdateError):
    """The flashing tool did not complete within the configured timeout."""


class FlashError(ArduinoUpdateError):
    """The flashing tool exited with a non-zero status while writing firmware."""


class VerificationError(ArduinoUpdateError):
    """Post-flash verification found a mismatch between board and firmware."""


class ToolchainError(ArduinoUpdateError):
    """The host's Arduino toolchain (arduino-cli, avrdude, or a core
    platform) is missing or incompatible, and could not be safely
    resolved by software alone - see provisioner.py's own docstring on
    exactly which parts are, and are not, auto-provisioned."""


class ToolchainDeferredError(ToolchainError):
    """The toolchain can't be provisioned *yet* - a precondition outside
    this software's control isn't met (no route to the download host,
    not enough free disk). Not a fault in itself: the deployment worker
    retries automatically once conditions change (see
    software/deployment/__init__.py)."""
