"""Request/response models for the deployment-groups HTTP surface.

Colocated with this domain module rather than a shared top-level
``models/`` folder - these are DTOs tightly coupled to one workflow,
not data shared across modules.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel


class CreateDeploymentGroupRequest(BaseModel):
    name: str


class DeploymentGroupResponse(BaseModel):
    id: int
    name: str
    created_at: datetime


# Phase 2 public contract: "batch" is the only vocabulary the API and CLI
# expose (see api/batches.py's module docstring). The internal name
# `deployment_group`/`DeploymentGroup` stays as-is - renaming the table,
# column, or these older schemas would be an unnecessary migration risk
# for a purely cosmetic change; the translation happens here instead,
# at the boundary, until a dedicated migration module does the rest.
class CreateBatchRequest(BaseModel):
    batch_id: str


class BatchResponse(BaseModel):
    batch_id: str
    created_at: datetime
