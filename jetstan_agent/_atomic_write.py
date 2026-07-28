"""Shared atomic-write helper for jetstan_agent.

Used by both ``installer.py`` (writing ``agent.env``, the systemd unit)
and ``updater.py`` (writing the self-update rollback marker) so the
write-then-rename discipline lives in exactly one place instead of being
duplicated per call site. Deliberately dependency-free (stdlib only) -
mirrors ``software/arduino_updates/state_store.py``'s ``atomic_write``,
which exists separately rather than being imported across the
``jetstan_agent``/``software`` package boundary (``jetstan_agent`` stays
generic OTA plumbing and never depends on any particular application
payload - see ``message_router.py``).
"""

from __future__ import annotations

import os
from pathlib import Path


def atomic_write(path: Path, content: str) -> None:
    """Write ``content`` to ``path`` atomically (write to a temp file, then rename).

    A crash or power loss mid-write can never leave a corrupt,
    half-written file behind - the rename is the only visible change.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + ".tmp")
    tmp_path.write_text(content)
    os.replace(tmp_path, path)
