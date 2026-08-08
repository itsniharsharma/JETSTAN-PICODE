"""HTTP transport for deployment groups.

One endpoint: create. Provisioning is the only consumer of deployment
groups so far (it needs one to validate against and allocate serials
within) - listing/inspecting groups isn't required yet and isn't built
speculatively.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from psycopg_pool import AsyncConnectionPool

from cloud_logics.core.dependencies import get_db_pool
from cloud_logics.deployment_groups.repository import (
    DeploymentGroupAlreadyExistsError,
    create_group,
)
from cloud_logics.deployment_groups.schemas import (
    CreateDeploymentGroupRequest,
    DeploymentGroupResponse,
)

router = APIRouter(prefix="/deployment-groups", tags=["deployment-groups"])


@router.post("", response_model=DeploymentGroupResponse, status_code=201)
async def create_deployment_group(
    request: CreateDeploymentGroupRequest,
    pool: AsyncConnectionPool = Depends(get_db_pool),
) -> DeploymentGroupResponse:
    try:
        group = await create_group(pool, request.name)
    except DeploymentGroupAlreadyExistsError as exc:
        raise HTTPException(
            status_code=409, detail=f"Deployment group '{request.name}' already exists."
        ) from exc

    return DeploymentGroupResponse(id=group.id, name=group.name, created_at=group.created_at)
