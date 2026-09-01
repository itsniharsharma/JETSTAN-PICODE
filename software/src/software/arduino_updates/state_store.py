"""Generic atomic-write helpers, shared across this package.

``atomic_write`` is used directly by ``compiler.py`` (writing the
compiled ``.hex``) and indirectly via :class:`FingerprintStateStore` by
``firmware.py`` (tracks the last-*flashed* ``.hex``) and ``compiler.py``
(tracks the last-*compiled* source) - one write discipline, one place it
can have a bug, instead of three near-identical inline copies.
"""

from __future__ import annotations

from pathlib import Path


def atomic_write(path: Path, content: str | bytes) -> None:
    """Write ``content`` to ``path`` atomically (write to a temp file, then rename).

    A crash or power loss mid-write can never leave a corrupt,
    half-written file behind - the rename is the only visible change.
    Matches ``jetstan_agent/installer.py``'s ``_atomic_write`` pattern
    (that one stays separate deliberately: ``jetstan_agent`` never
    imports from ``software/`` - see ``message_router.py``).
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + ".tmp")
    if isinstance(content, bytes):
        tmp_path.write_bytes(content)
    else:
        tmp_path.write_text(content)
    tmp_path.replace(path)


class FingerprintStateStore:
    """Persists a single fingerprint string to ``state_dir/filename``."""

    def __init__(self, state_dir: Path, filename: str) -> None:
        self._path = state_dir / filename

    def read(self) -> str | None:
        try:
            content = self._path.read_text().strip()
        except FileNotFoundError:
            return None
        return content or None

    def write(self, fingerprint: str) -> None:
        atomic_write(self._path, fingerprint)
