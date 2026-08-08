"""Minimal sd_notify(3) client for reporting status to systemd.

Implements just enough of the protocol (a single datagram to the socket
named in ``NOTIFY_SOCKET``) to signal readiness and pet the watchdog.
Deliberately stdlib-only: pulling in ``systemd-python``/``cysystemd`` is
overkill for two datagrams, and those packages are C extensions that
are often painful to build on minimal Raspberry Pi images.
"""

from __future__ import annotations

import os
import socket


def _notify(message: str) -> None:
    """Send a raw sd_notify message. A no-op outside systemd (no socket)."""
    address = os.environ.get("NOTIFY_SOCKET")
    if not address:
        return

    if address.startswith("@"):
        address = "\0" + address[1:]

    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.connect(address)
        sock.sendall(message.encode())


def notify_ready() -> None:
    """Tell systemd the service is up (required for ``Type=notify``)."""
    _notify("READY=1")


def notify_watchdog() -> None:
    """Pet the systemd watchdog so ``WatchdogSec=`` doesn't fire a restart."""
    _notify("WATCHDOG=1")
