"""Request/response models for the batch-assignment HTTP surface.

Both fields that identify things use their human-facing name, not an
internal id - ``device_serial_number`` (not ``device_uuid``) and
``to_batch_id`` (a batch's name, e.g. "MFG-20260807-L01" - not
``deployment_groups.id``), matching what an engineer running
``jetstan batch assign`` actually has in hand.
"""

from __future__ import annotations

from pydantic import BaseModel


class AssignDeviceRequest(BaseModel):
    device_serial_number: str
    to_batch_id: str


class AssignDeviceResponse(BaseModel):
    device_serial_number: str
    from_batch_id: str
    to_batch_id: str
    changed: bool
