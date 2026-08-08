"""Batch reassignment - the one new business rule Module 2 adds.

Owns exactly one workflow: an engineer asks the Control Plane "move
device X's *current* batch to batch Y." Distinct from
``provisioning/`` (which owns a device's *manufacturing* batch -
immutable, set once, never touched here) and from
``deployment_groups/`` (which owns batches as an entity, not what's
assigned to them). This module validates the device and target batch
both exist, treats reassigning to the device's already-current batch as
a no-op, and otherwise updates the device's current batch and records
the transition atomically - see ``repository.py``'s
``record_assignment`` - so a device's current batch and its history
trail can never disagree.
"""

from __future__ import annotations
