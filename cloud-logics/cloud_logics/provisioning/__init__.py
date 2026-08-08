"""Device provisioning - not registration, not OTA, not deployment.

Owns exactly one workflow: an agent, running once on a physical device
at manufacturing/first-boot time, asks the Control Plane "issue this
hardware a permanent identity in deployment group X." This module
validates the group exists, deduplicates on a hardware fingerprint so
re-provisioning the same physical device never creates a second
record, allocates a per-group serial number, and persists the result.

Distinct from ``identity/`` (still an empty placeholder): that module
is reserved for engineer/API-caller identity and auth, a different
concept from a physical device's hardware identity.

Today this module also owns the ``devices`` table's persistence
(``repository.py``, ``schema.py``) - there's no separate device
listing/management concern yet to justify splitting that out into its
own module. A future PR can do that split once one exists.
"""

from __future__ import annotations
