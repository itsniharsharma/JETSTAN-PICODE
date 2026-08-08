"""Deterministic hashing of a hardware fingerprint.

Pure and dependency-free on purpose: the same fingerprint dict must
always hash to the same ``identity_hash``, both so re-provisioning an
already-known device is detectable with a single indexed lookup
(``identity_hash`` is ``UNIQUE`` on the ``devices`` table - see
``schema.py``) and so this logic is trivially unit-testable without a
database.
"""

from __future__ import annotations

import hashlib
import json
from typing import Mapping


def compute_identity_hash(hardware_fingerprint: Mapping[str, str]) -> str:
    """A stable sha256 hex digest of ``hardware_fingerprint``.

    ``json.dumps(..., sort_keys=True)`` makes this independent of the
    dict's insertion order - the agent and this function must agree on
    the same hash for the same fingerprint regardless of how the dict
    was built.
    """
    canonical = json.dumps(hardware_fingerprint, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
