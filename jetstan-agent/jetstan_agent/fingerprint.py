"""Generates this physical device's hardware-identity fingerprint.

Manufacturing-only concern, used exactly once per device by
``provision.py``, at ``jetstan-agent provision`` time. The resulting dict
is sent to cloud-logics's Device Registry (``POST /devices/provision``),
which hashes it into an ``identity_hash`` used purely to answer "have I
seen this physical device before" - see
``cloud_logics/provisioning/fingerprint.py``, which this module has no
import relationship with; the HTTP request body is the only contract
between the two projects (jetstan_agent must never import cloud_logics).

Every value must be a plain string, matching what that hashing function
expects (``json.dumps(..., sort_keys=True)`` over the dict) - both sides
must agree on shape and typing without sharing code.
"""

from __future__ import annotations

import uuid
from pathlib import Path

from jetstan_agent.config import read_machine_id

_CPUINFO_PATH = Path("/proc/cpuinfo")
_CPU_SERIAL_LINE_PREFIX = "Serial"


def generate_hardware_fingerprint() -> dict[str, str]:
    """Best-effort hardware identity: machine-id + CPU serial + MAC address.

    Three independent signals, not one: a device missing any single one
    (e.g. a dev machine with no ``/proc/cpuinfo`` "Serial" line) still
    fingerprints deterministically from the rest, rather than failing
    provisioning entirely over a value that was never essential on its
    own. Every field degrades to ``""`` instead of raising - provisioning
    should fail loudly and specifically at the HTTP call
    (``control_plane_client.py``) if identity can't be established at
    all, not silently here.
    """
    return {
        "machine_id": read_machine_id(),
        "cpu_serial": _read_cpu_serial(),
        "mac_address": f"{uuid.getnode():012x}",
    }


def _read_cpu_serial() -> str:
    """The Raspberry Pi's per-board serial, from /proc/cpuinfo's "Serial"
    line - present on every Pi model's firmware, absent on non-Pi hardware
    (this project's only real deployment target - see README.md - but dev
    machines and CI must still degrade cleanly, not raise)."""
    try:
        for line in _CPUINFO_PATH.read_text().splitlines():
            if line.startswith(_CPU_SERIAL_LINE_PREFIX):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return ""
