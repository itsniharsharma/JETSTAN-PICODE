"""Configuration for Arduino firmware updates, read from environment variables.

Values are expected to arrive via ``/etc/jetstan/agent.env`` - the same
``EnvironmentFile=`` the systemd unit already loads for MQTT settings -
so enabling this feature is an env-var + restart, never a reinstall or
a code change. See ``jetstan_agent/templates/agent.env.example`` for
the documented variables.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

from software.arduino_updates.exceptions import UnsupportedBoardError

# Mirrors jetstan_agent/config.py: a no-op in production (systemd already
# populates the environment via EnvironmentFile=), convenient for local dev.
load_dotenv()

_ENV_ENABLED = "ARDUINO_ENABLED"
_ENV_BOARD = "ARDUINO_BOARD"
_ENV_PORT = "ARDUINO_PORT"
_ENV_BAUD = "ARDUINO_BAUD"
_ENV_FIRMWARE_PATH = "ARDUINO_FIRMWARE_PATH"
_ENV_STATE_DIR = "ARDUINO_STATE_DIR"
_ENV_FLASH_RETRIES = "ARDUINO_FLASH_RETRIES"
_ENV_FLASH_TIMEOUT_SECONDS = "ARDUINO_FLASH_TIMEOUT_SECONDS"
_ENV_VERIFY_TIMEOUT_SECONDS = "ARDUINO_VERIFY_TIMEOUT_SECONDS"
_ENV_AVRDUDE_PATH = "ARDUINO_AVRDUDE_PATH"

DEFAULT_ENABLED = False
DEFAULT_BOARD = "uno"
DEFAULT_PORT = "auto"
DEFAULT_BAUD = 115200
DEFAULT_FIRMWARE_PATH = "/etc/jetstan/firmware.hex"
DEFAULT_STATE_DIR = "/var/lib/jetstan"
DEFAULT_FLASH_RETRIES = 3
DEFAULT_FLASH_TIMEOUT_SECONDS = 60
DEFAULT_VERIFY_TIMEOUT_SECONDS = 30
DEFAULT_AVRDUDE_PATH = "avrdude"


@dataclass(frozen=True)
class BoardProfile:
    """Flashing parameters for one board type.

    ``family`` selects which :class:`~software.arduino_updates.flasher.BoardFlasher`
    handles it (see ``flasher.FLASHERS``) - multiple board names can
    share one family, and adding a new family (e.g. ``"stm32"``) never
    requires touching the boards that already work.
    """

    mcu: str
    programmer: str
    family: str = "avr"


_BOARD_PROFILES: dict[str, BoardProfile] = {
    "uno": BoardProfile(mcu="atmega328p", programmer="arduino"),
    "nano": BoardProfile(mcu="atmega328p", programmer="arduino"),
    "mega2560": BoardProfile(mcu="atmega2560", programmer="wiring"),
}


@dataclass(frozen=True)
class ArduinoConfig:
    """Runtime configuration for Arduino firmware updates."""

    enabled: bool
    board: str
    port: str
    baud: int
    firmware_path: Path
    state_dir: Path
    flash_retries: int
    flash_timeout_seconds: int
    verify_timeout_seconds: int
    avrdude_path: str

    @property
    def board_profile(self) -> BoardProfile:
        try:
            return _BOARD_PROFILES[self.board]
        except KeyError as exc:
            raise UnsupportedBoardError(
                f"Unsupported ARDUINO_BOARD '{self.board}'; known boards: "
                f"{', '.join(sorted(_BOARD_PROFILES))}"
            ) from exc

    @classmethod
    def from_env(cls) -> "ArduinoConfig":
        """Build configuration from environment variables, applying defaults."""
        return cls(
            enabled=_parse_bool(os.environ.get(_ENV_ENABLED), DEFAULT_ENABLED),
            board=os.environ.get(_ENV_BOARD, DEFAULT_BOARD).strip().lower(),
            port=os.environ.get(_ENV_PORT, DEFAULT_PORT).strip(),
            baud=int(os.environ.get(_ENV_BAUD, DEFAULT_BAUD)),
            firmware_path=Path(os.environ.get(_ENV_FIRMWARE_PATH, DEFAULT_FIRMWARE_PATH)),
            state_dir=Path(os.environ.get(_ENV_STATE_DIR, DEFAULT_STATE_DIR)),
            flash_retries=int(os.environ.get(_ENV_FLASH_RETRIES, DEFAULT_FLASH_RETRIES)),
            flash_timeout_seconds=int(
                os.environ.get(_ENV_FLASH_TIMEOUT_SECONDS, DEFAULT_FLASH_TIMEOUT_SECONDS)
            ),
            verify_timeout_seconds=int(
                os.environ.get(_ENV_VERIFY_TIMEOUT_SECONDS, DEFAULT_VERIFY_TIMEOUT_SECONDS)
            ),
            avrdude_path=os.environ.get(_ENV_AVRDUDE_PATH, DEFAULT_AVRDUDE_PATH),
        )


def _parse_bool(value: str | None, default: bool) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}
