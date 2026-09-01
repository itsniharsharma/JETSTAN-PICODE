"""Post-flash verification: confirms the board's contents match what was written.

Kept separate from ``flasher.py`` so the "did the flash actually take"
reporting/logging/error-raising logic lives in one place regardless of
which board family performed the flash - the board-specific mechanics
of *how* to verify stay behind the ``BoardFlasher.verify`` interface.
"""

from __future__ import annotations

import logging

from software.arduino_updates.config import ArduinoConfig
from software.arduino_updates.exceptions import VerificationError
from software.arduino_updates.firmware import Firmware
from software.arduino_updates.flasher import BoardFlasher

logger = logging.getLogger(__name__)


def verify_flash(port: str, firmware: Firmware, config: ArduinoConfig, flasher: BoardFlasher) -> None:
    """Verify the board's flash contents match ``firmware``.

    Raises :class:`VerificationError` if they don't match; returns
    normally (after logging) on success.
    """
    if flasher.verify(port, firmware, config):
        logger.info("Verification successful")
        return

    logger.error("Verification failed: board contents do not match %s", firmware.path)
    raise VerificationError(f"Post-flash verification failed for {firmware.path} on {port}.")
