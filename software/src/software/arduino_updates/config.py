"""Configuration for Arduino firmware updates, read from environment variables.

Values are expected to arrive via ``/etc/jetstan/agent.env`` - the same
``EnvironmentFile=`` the systemd unit already loads for MQTT settings -
so enabling this feature is an env-var + restart, never a reinstall or
a code change. See ``jetstan_agent/templates/agent.env.example`` for
the documented variables. This holds equally for the systemd-launched
agent *and* for a standalone invocation of this package's own
``jetstan-ev`` console script (see ``software/_dotenv.py``, which is
what actually reads that file for a process systemd never touches).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path

from software._dotenv import load_config_env
from software.arduino_updates.exceptions import UnsupportedBoardError

load_config_env()

_ENV_ENABLED = "ARDUINO_ENABLED"
_ENV_BOARD = "ARDUINO_BOARD"
_ENV_PORT = "ARDUINO_PORT"
_ENV_BAUD = "ARDUINO_BAUD"
_ENV_FIRMWARE_PATH = "ARDUINO_FIRMWARE_PATH"
_ENV_STATE_DIR = "ARDUINO_STATE_DIR"
_ENV_FLASH_RETRIES = "ARDUINO_FLASH_RETRIES"
_ENV_FLASH_RETRY_DELAY_SECONDS = "ARDUINO_FLASH_RETRY_DELAY_SECONDS"
_ENV_FLASH_TIMEOUT_SECONDS = "ARDUINO_FLASH_TIMEOUT_SECONDS"
_ENV_VERIFY_TIMEOUT_SECONDS = "ARDUINO_VERIFY_TIMEOUT_SECONDS"
_ENV_AVRDUDE_PATH = "ARDUINO_AVRDUDE_PATH"
_ENV_AUTO_COMPILE = "ARDUINO_AUTO_COMPILE"
_ENV_FIRMWARE_SOURCE = "ARDUINO_FIRMWARE_SOURCE"
_ENV_ARDUINO_CLI_PATH = "ARDUINO_CLI_PATH"
_ENV_COMPILE_TIMEOUT_SECONDS = "ARDUINO_COMPILE_TIMEOUT_SECONDS"
_ENV_ARDUINO_CLI_CONFIG_FILE = "ARDUINO_CLI_CONFIG_FILE"
_ENV_CORE_VERSION = "ARDUINO_CORE_VERSION"
_ENV_CLI_MIN_VERSION = "ARDUINO_CLI_MIN_VERSION"
_ENV_DOWNLOAD_STALL_SECONDS = "ARDUINO_DOWNLOAD_STALL_SECONDS"
_ENV_DOWNLOAD_MAX_SECONDS = "ARDUINO_DOWNLOAD_MAX_SECONDS"
_ENV_MIN_FREE_DISK_MB = "ARDUINO_MIN_FREE_DISK_MB"
_ENV_INDEX_HOST = "ARDUINO_INDEX_HOST"

# Toolchain downloads are judged by progress, not by a fixed duration (a
# slow link is not a failure): a download is only abandoned after
# DEFAULT_DOWNLOAD_STALL_SECONDS with no bytes arriving, with
# DEFAULT_DOWNLOAD_MAX_SECONDS only as an outer safety ceiling.
DEFAULT_DOWNLOAD_STALL_SECONDS = 120
DEFAULT_DOWNLOAD_MAX_SECONDS = 1800
# The arduino:avr core unpacks to a few hundred MB; refuse to start a
# download that would fill the SD card instead.
DEFAULT_MIN_FREE_DISK_MB = 600
# Where arduino-cli fetches its package index and cores from - probed
# before downloading, so an offline device defers instead of failing slowly.
DEFAULT_INDEX_HOST = "downloads.arduino.cc"

DEFAULT_ENABLED = False
DEFAULT_BOARD = "uno"
DEFAULT_PORT = "auto"
DEFAULT_BAUD = 115200
DEFAULT_STATE_DIR = "/var/lib/jetstan"
DEFAULT_FLASH_RETRIES = 3
# A failed/interrupted write can leave an AVR bootloader needing a moment
# to recover before it'll respond correctly again - retrying instantly
# in a tight loop doesn't give it that. See flasher.py's retry loop.
DEFAULT_FLASH_RETRY_DELAY_SECONDS = 3
DEFAULT_FLASH_TIMEOUT_SECONDS = 60
DEFAULT_VERIFY_TIMEOUT_SECONDS = 30
DEFAULT_AVRDUDE_PATH = "avrdude"
DEFAULT_AUTO_COMPILE = True
DEFAULT_ARDUINO_CLI_PATH = "arduino-cli"
DEFAULT_COMPILE_TIMEOUT_SECONDS = 60
_FIRMWARE_HEX_FILENAME = "firmware.hex"
_ARDUINO_CLI_CONFIG_RELATIVE_PATH = "arduino-cli/arduino-cli.yaml"
_PACKAGED_SKETCH = ("software.arduino_updates", "sample_firmware/motor_test")


def _default_firmware_source() -> Path:
    """Resolve the packaged sample sketch as a real filesystem path.

    Only meaningful for a normal pip/pipx install (extracted to disk, not
    zipimport) - which is the only way this project is ever deployed. If
    the ``software.arduino_updates`` package itself can't be resolved
    (only possible if this module were somehow imported from outside its
    own package - not a real deployment scenario), fall back to a path
    that simply won't exist; ``compiler.py``'s own ``is_dir()`` check then
    raises a clear ``FirmwareNotFoundError`` at actual use time instead of
    failing config loading itself over it.
    """
    package, relative = _PACKAGED_SKETCH
    try:
        return Path(str(files(package) / relative))
    except ModuleNotFoundError:
        return Path("/nonexistent/sample_firmware/motor_test")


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
    fqbn: str
    family: str = "avr"


_BOARD_PROFILES: dict[str, BoardProfile] = {
    "uno": BoardProfile(mcu="atmega328p", programmer="arduino", fqbn="arduino:avr:uno"),
    "nano": BoardProfile(mcu="atmega328p", programmer="arduino", fqbn="arduino:avr:nano"),
    "mega2560": BoardProfile(mcu="atmega2560", programmer="wiring", fqbn="arduino:avr:mega"),
}


@dataclass(frozen=True)
class ArduinoConfig:
    """Runtime configuration for Arduino firmware updates.

    ``arduino_cli_config_file`` matters more than it looks: the service
    runs as the unprivileged, home-less ``jetstan`` account
    (``useradd --no-create-home``), so arduino-cli's normal
    ``$HOME/.arduino15/arduino-cli.yaml`` auto-resolution has nowhere
    valid to look. Pointing it explicitly at a file under ``state_dir``
    (which the systemd unit's ``StateDirectory=`` already makes real and
    writable) sidesteps that entirely instead of fighting $HOME.
    """

    enabled: bool
    board: str
    port: str
    baud: int
    firmware_path: Path
    state_dir: Path
    flash_retries: int
    flash_retry_delay_seconds: int
    flash_timeout_seconds: int
    verify_timeout_seconds: int
    avrdude_path: str
    auto_compile: bool
    firmware_source: Path
    arduino_cli_path: str
    arduino_cli_config_file: Path
    compile_timeout_seconds: int
    # Both unset (None) by default, deliberately: no tested-against
    # version has ever been recorded anywhere in this repository, and
    # inventing one here would be a made-up pin, not a real one. Set
    # explicitly once a real minimum/pin is actually known (see
    # provisioner.py, which only enforces these when configured).
    core_version: str | None
    cli_min_version: str | None
    download_stall_seconds: int = DEFAULT_DOWNLOAD_STALL_SECONDS
    download_max_seconds: int = DEFAULT_DOWNLOAD_MAX_SECONDS
    min_free_disk_mb: int = DEFAULT_MIN_FREE_DISK_MB
    index_host: str = DEFAULT_INDEX_HOST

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
        state_dir = Path(os.environ.get(_ENV_STATE_DIR, DEFAULT_STATE_DIR))
        default_firmware_path = state_dir / _FIRMWARE_HEX_FILENAME
        default_arduino_cli_config_file = state_dir / _ARDUINO_CLI_CONFIG_RELATIVE_PATH

        return cls(
            enabled=_parse_bool(os.environ.get(_ENV_ENABLED), DEFAULT_ENABLED),
            board=os.environ.get(_ENV_BOARD, DEFAULT_BOARD).strip().lower(),
            port=os.environ.get(_ENV_PORT, DEFAULT_PORT).strip(),
            baud=int(os.environ.get(_ENV_BAUD, DEFAULT_BAUD)),
            firmware_path=Path(os.environ.get(_ENV_FIRMWARE_PATH, str(default_firmware_path))),
            state_dir=state_dir,
            flash_retries=int(os.environ.get(_ENV_FLASH_RETRIES, DEFAULT_FLASH_RETRIES)),
            flash_retry_delay_seconds=int(
                os.environ.get(_ENV_FLASH_RETRY_DELAY_SECONDS, DEFAULT_FLASH_RETRY_DELAY_SECONDS)
            ),
            flash_timeout_seconds=int(
                os.environ.get(_ENV_FLASH_TIMEOUT_SECONDS, DEFAULT_FLASH_TIMEOUT_SECONDS)
            ),
            verify_timeout_seconds=int(
                os.environ.get(_ENV_VERIFY_TIMEOUT_SECONDS, DEFAULT_VERIFY_TIMEOUT_SECONDS)
            ),
            avrdude_path=os.environ.get(_ENV_AVRDUDE_PATH, DEFAULT_AVRDUDE_PATH),
            auto_compile=_parse_bool(os.environ.get(_ENV_AUTO_COMPILE), DEFAULT_AUTO_COMPILE),
            firmware_source=Path(
                os.environ.get(_ENV_FIRMWARE_SOURCE, str(_default_firmware_source()))
            ),
            arduino_cli_path=os.environ.get(_ENV_ARDUINO_CLI_PATH, DEFAULT_ARDUINO_CLI_PATH),
            arduino_cli_config_file=Path(
                os.environ.get(_ENV_ARDUINO_CLI_CONFIG_FILE, str(default_arduino_cli_config_file))
            ),
            compile_timeout_seconds=int(
                os.environ.get(_ENV_COMPILE_TIMEOUT_SECONDS, DEFAULT_COMPILE_TIMEOUT_SECONDS)
            ),
            core_version=os.environ.get(_ENV_CORE_VERSION) or None,
            cli_min_version=os.environ.get(_ENV_CLI_MIN_VERSION) or None,
            download_stall_seconds=int(
                os.environ.get(_ENV_DOWNLOAD_STALL_SECONDS, DEFAULT_DOWNLOAD_STALL_SECONDS)
            ),
            download_max_seconds=int(
                os.environ.get(_ENV_DOWNLOAD_MAX_SECONDS, DEFAULT_DOWNLOAD_MAX_SECONDS)
            ),
            min_free_disk_mb=int(os.environ.get(_ENV_MIN_FREE_DISK_MB, DEFAULT_MIN_FREE_DISK_MB)),
            index_host=os.environ.get(_ENV_INDEX_HOST, DEFAULT_INDEX_HOST).strip() or DEFAULT_INDEX_HOST,
        )


def _parse_bool(value: str | None, default: bool) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}
