"""Board flashing: an abstract interface plus an avrdude-based AVR implementation.

New board families (STM32/ESP32/RP2040) plug in by adding another
``BoardFlasher`` subclass and registering it in ``FLASHERS`` under a new
``family`` key - nothing in the OTA pipeline (``jetstan_agent``, or
``software/arduino_updates/__init__.py``) needs to change.
"""

from __future__ import annotations

import abc
import logging
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from software.arduino_updates.config import ArduinoConfig
from software.arduino_updates.exceptions import (
    ArduinoPermissionError,
    FlashError,
    FlashTimeoutError,
    UnsupportedBoardError,
)
from software.arduino_updates.firmware import Firmware

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class FlashResult:
    """Outcome of a successful flash. Failures raise instead of returning one."""

    success: bool
    port: str
    attempts: int
    detail: str


class BoardFlasher(abc.ABC):
    """Board-family-specific firmware flashing and verification."""

    @abc.abstractmethod
    def flash(self, port: str, firmware: Firmware, config: ArduinoConfig) -> FlashResult:
        """Write ``firmware`` to the board on ``port``.

        Raises :class:`~software.arduino_updates.exceptions.ArduinoUpdateError`
        (or a subclass) on unrecoverable failure, after retrying
        ``config.flash_retries`` times.
        """

    @abc.abstractmethod
    def verify(self, port: str, firmware: Firmware, config: ArduinoConfig) -> bool:
        """Return True if the board's flash contents match ``firmware``."""


class AVRDudeFlasher(BoardFlasher):
    """Flashes AVR-based boards (Arduino Uno/Nano/Mega) via avrdude."""

    def flash(self, port: str, firmware: Firmware, config: ArduinoConfig) -> FlashResult:
        command = self._base_command(port, firmware, config, operation="w")

        last_error = ""
        for attempt in range(1, config.flash_retries + 1):
            logger.info(
                "Flash started (attempt %d/%d) on %s", attempt, config.flash_retries, port
            )
            try:
                result = _run_avrdude(command, config.flash_timeout_seconds)
            except subprocess.TimeoutExpired:
                last_error = f"timed out after {config.flash_timeout_seconds}s"
                logger.warning("Flash attempt %d timed out.", attempt)
                if attempt == config.flash_retries:
                    raise FlashTimeoutError(
                        f"avrdude did not complete within {config.flash_timeout_seconds}s "
                        f"after {config.flash_retries} attempt(s)."
                    )
                _wait_before_retry(config.flash_retry_delay_seconds)
                continue

            if result.returncode == 0:
                logger.info("Flash completed")
                return FlashResult(
                    success=True, port=port, attempts=attempt, detail=result.stderr.strip()
                )

            last_error = result.stderr.strip()
            _raise_if_permission_denied(last_error)
            logger.warning(
                "Flash attempt %d/%d failed (exit %d): %s",
                attempt,
                config.flash_retries,
                result.returncode,
                last_error,
            )
            if attempt < config.flash_retries:
                _wait_before_retry(config.flash_retry_delay_seconds)

        raise FlashError(f"avrdude failed after {config.flash_retries} attempt(s): {last_error}")

    def verify(self, port: str, firmware: Firmware, config: ArduinoConfig) -> bool:
        command = self._base_command(port, firmware, config, operation="v")
        try:
            result = _run_avrdude(command, config.verify_timeout_seconds)
        except subprocess.TimeoutExpired:
            raise FlashTimeoutError(
                f"Verification did not complete within {config.verify_timeout_seconds}s."
            )

        if result.returncode != 0:
            _raise_if_permission_denied(result.stderr.strip())
            return False
        return True

    @staticmethod
    def _base_command(
        port: str, firmware: Firmware, config: ArduinoConfig, *, operation: str
    ) -> list[str]:
        profile = config.board_profile
        avrdude = _require_avrdude(config.avrdude_path)
        return [
            avrdude,
            "-p",
            profile.mcu,
            "-c",
            profile.programmer,
            "-P",
            port,
            "-b",
            str(config.baud),
            "-D",  # disable auto-erase; avrdude erases as part of the page write anyway
            "-U",
            f"flash:{operation}:{firmware.path}:i",
        ]


def _wait_before_retry(delay_seconds: int) -> None:
    """Pace retries: a failed/interrupted write can leave an AVR
    bootloader needing a moment to recover, not just a resend."""
    if delay_seconds > 0:
        logger.debug("Waiting %ds before retrying...", delay_seconds)
        time.sleep(delay_seconds)


def _run_avrdude(command: list[str], timeout_seconds: int) -> subprocess.CompletedProcess:
    logger.debug("Running: %s", " ".join(command))
    return subprocess.run(
        command, capture_output=True, text=True, timeout=timeout_seconds, check=False
    )


def _raise_if_permission_denied(stderr: str) -> None:
    if "Permission denied" in stderr:
        raise ArduinoPermissionError(f"avrdude reported permission denied: {stderr}")


def _require_avrdude(configured_path: str) -> str:
    resolved = shutil.which(configured_path)
    if resolved is None and Path(configured_path).is_file():
        resolved = configured_path
    if resolved is None:
        raise FlashError(
            f"avrdude executable not found (looked for '{configured_path}' on PATH). "
            "Install it with: sudo apt install avrdude"
        )
    return resolved


FLASHERS: dict[str, BoardFlasher] = {
    "avr": AVRDudeFlasher(),
}


def get_flasher(family: str) -> BoardFlasher:
    """Look up the flasher registered for ``family`` (e.g. ``"avr"``)."""
    try:
        return FLASHERS[family]
    except KeyError as exc:
        raise UnsupportedBoardError(
            f"No flasher registered for board family '{family}'; "
            f"known families: {', '.join(sorted(FLASHERS))}"
        ) from exc
