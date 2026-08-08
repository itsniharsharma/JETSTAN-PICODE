"""Firmware artifact handling: content fingerprinting and persisted version state.

A SHA-256 of the ``.hex`` file's bytes stands in for a "version" - it
needs no manually-maintained version string, and it changes if and only
if the compiled firmware actually changed, which is exactly what
"do not flash if firmware version has not changed" needs.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from pathlib import Path

from software.arduino_updates.exceptions import FirmwareNotFoundError
from software.arduino_updates.state_store import FingerprintStateStore

logger = logging.getLogger(__name__)

_STATE_FILENAME = "arduino_firmware.version"
_HASH_CHUNK_SIZE = 65536


@dataclass(frozen=True)
class Firmware:
    """A firmware image on disk, identified by its content fingerprint."""

    path: Path
    fingerprint: str

    @classmethod
    def load(cls, path: Path) -> "Firmware":
        """Load ``path`` and compute its fingerprint. Raises if it's missing."""
        if not path.is_file():
            raise FirmwareNotFoundError(f"Firmware file not found: {path}")
        return cls(path=path, fingerprint=_fingerprint(path))


def _fingerprint(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_HASH_CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


class FirmwareStateStore(FingerprintStateStore):
    """Persists the fingerprint of the last successfully flashed firmware.

    Lives under the systemd unit's ``StateDirectory`` (``/var/lib/jetstan``
    by default) so it survives restarts and self-upgrades without
    needing any write permission the unit doesn't already grant -
    ``ProtectSystem=strict`` makes everything else read-only.
    """

    def __init__(self, state_dir: Path) -> None:
        super().__init__(state_dir, _STATE_FILENAME)

    def needs_flash(self, firmware: Firmware) -> bool:
        return self.read() != firmware.fingerprint
