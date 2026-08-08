"""Request/response models for the provisioning HTTP surface."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class ProvisionDeviceRequest(BaseModel):
    deployment_group: str
    hardware_fingerprint: dict[str, str] = Field(min_length=1)
    agent_version: str
    # Manufacturing metadata (Phase 2) - optional at the API layer so a
    # caller with nothing to report (today: none exist, but this keeps
    # the contract backward compatible) still provisions exactly as
    # before. jetstan-agent's `provision` command always supplies all
    # four; nothing else currently calls this endpoint.
    division: str | None = None
    subdivision: str | None = None
    model: str | None = None
    factory_id: str | None = None


class DeviceIdentityResponse(BaseModel):
    device_uuid: str
    deployment_group: str
    serial_number: str
    identity_hash: str
    hardware_fingerprint: dict[str, str]
    created_at: datetime
    agent_version: str
    schema_version: int
    division: str | None = None
    subdivision: str | None = None
    model: str | None = None
    factory_id: str | None = None
