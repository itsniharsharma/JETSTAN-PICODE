"""Arduino firmware OTA updates: discover, flash, and verify over USB serial.

:func:`check_and_flash` is what ``software/deployment/pipeline.py``'s
``verify_or_flash_arduino`` task calls - the DAG runner in
``software/deployment/dag.py`` already provides the "never crash the
caller" safety net, so the task itself uses the raising variant.
:func:`sync_firmware_safe` is a standalone convenience wrapper with that
same safety net built in, for calling this module directly outside the
DAG (scripts, a REPL, a future manual CLI subcommand).

Board-family support is added by registering a new :class:`BoardFlasher` in
``flasher.py`` - adding STM32/ESP32/RP2040 support later never requires
changes here or in ``jetstan_agent``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from software.arduino_updates.config import ArduinoConfig
from software.arduino_updates.discovery import resolve_port
from software.arduino_updates.exceptions import ArduinoUpdateError, FirmwareNotFoundError
from software.arduino_updates.firmware import Firmware, FirmwareStateStore
from software.arduino_updates.flasher import get_flasher
from software.arduino_updates.verifier import verify_flash

logger = logging.getLogger(__name__)

__all__ = [
    "ArduinoSyncResult",
    "check_and_flash",
    "sync_firmware_safe",
]


@dataclass(frozen=True)
class ArduinoSyncResult:
    """Outcome of one :func:`check_and_flash` call."""

    attempted: bool
    flashed: bool
    detail: str


def check_and_flash(config: ArduinoConfig | None = None) -> ArduinoSyncResult:
    """Discover, flash (if changed), and verify Arduino firmware.

    Raises :class:`ArduinoUpdateError` (or a subclass) on any failure -
    this is the version used inside the deployment DAG (see the module
    docstring), where the DAG runner itself handles catching, logging,
    and not crashing the caller. Calling this directly and outside the
    DAG, use :func:`sync_firmware_safe` instead, which never raises.
    """
    config = config or ArduinoConfig.from_env()

    if not config.enabled:
        logger.debug("Arduino updates disabled (ARDUINO_ENABLED=false); skipping.")
        return ArduinoSyncResult(attempted=False, flashed=False, detail="disabled")

    # Safe to log in full - nothing here is a credential (MQTT auth lives
    # in a separate config class - see config.py).
    logger.info(
        "Arduino config: board=%s port=%s state_dir=%s firmware_path=%s avrdude_path=%s",
        config.board,
        config.port,
        config.state_dir,
        config.firmware_path,
        config.avrdude_path,
    )

    try:
        firmware = Firmware.load(config.firmware_path)
    except FirmwareNotFoundError:
        logger.info("No Arduino firmware found at %s; skipping.", config.firmware_path)
        return ArduinoSyncResult(attempted=False, flashed=False, detail="no firmware present")

    logger.info("Firmware to deploy: %s (%s)", config.firmware_path, firmware.fingerprint[:12])
    state_store = FirmwareStateStore(config.state_dir)
    flasher = get_flasher(config.board_profile.family)

    # Port is resolved unconditionally, before any skip decision: if no
    # Arduino is connected at all, this must fail loudly, never report a
    # quiet "already up to date" that never actually checked the board is
    # even there.
    port = resolve_port(config.port)
    logger.info("Arduino detected on %s", port)

    # A recorded "already flashed" is only ever as trustworthy as the last
    # time this process itself confirmed it - the board could have been
    # swapped, reflashed out-of-band, or state_dir restored from a stale
    # backup. Re-verify against the real board instead of trusting the
    # persisted fingerprint blindly; only skip the actual flash if the
    # board's own contents agree.
    if not state_store.needs_flash(firmware):
        logger.info(
            "Persisted state says %s is already flashed; confirming against the board "
            "before trusting that.",
            firmware.fingerprint[:12],
        )
        if flasher.verify(port, firmware, config):
            logger.info(
                "Confirmed on %s: board already runs %s; nothing to flash.",
                port,
                firmware.fingerprint[:12],
            )
            return ArduinoSyncResult(
                attempted=False, flashed=False, detail="already up to date (verified on-board)"
            )
        logger.warning(
            "Persisted state disagreed with the board's actual contents - re-flashing "
            "%s to be sure.",
            firmware.fingerprint[:12],
        )

    flasher.flash(port, firmware, config)
    verify_flash(port, firmware, config, flasher)

    state_store.write(firmware.fingerprint)
    logger.info("Arduino firmware update complete (%s)", firmware.fingerprint[:12])
    return ArduinoSyncResult(attempted=True, flashed=True, detail=firmware.fingerprint)


def sync_firmware_safe(config: ArduinoConfig | None = None) -> ArduinoSyncResult:
    """Same as :func:`check_and_flash`, but never raises.

    Arduino firmware problems must never prevent the OTA agent itself
    from starting and connecting to MQTT - the same "log it and carry
    on" rule ``message_router.py`` applies to bad commands applies here
    to bad hardware. Catches ``Exception`` broadly, not just
    ``ArduinoUpdateError``, deliberately: this is a best-effort startup
    side-check, and a bug here (not just an expected hardware failure)
    must still never take the whole agent down with it.
    """
    try:
        return check_and_flash(config)
    except ArduinoUpdateError as exc:
        logger.error("Arduino firmware update failed: %s", exc)
        return ArduinoSyncResult(attempted=True, flashed=False, detail=str(exc))
    except Exception:  # noqa: BLE001 - intentional: see docstring
        logger.exception("Arduino firmware update failed unexpectedly.")
        return ArduinoSyncResult(attempted=True, flashed=False, detail="unexpected error")
