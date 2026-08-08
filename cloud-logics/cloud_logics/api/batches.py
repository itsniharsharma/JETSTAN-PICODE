"""HTTP transport for manufacturing batches.

The only public surface that should ever speak "batch" vocabulary (see
``deployment_groups/schemas.py``'s own comment on why the internal name
stays ``deployment_group`` for now). This file only translates HTTP
in/out of ``deployment_groups.repository`` (batch registry: create,
list, show) and ``batch_assignments.service`` (reassignment) - every
actual rule lives in those modules, not here.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from psycopg_pool import AsyncConnectionPool

from cloud_logics.batch_assignments.schemas import AssignDeviceRequest, AssignDeviceResponse
from cloud_logics.batch_assignments.service import (
    BatchNotFoundError,
    DeviceNotFoundError,
    assign_device,
)
from cloud_logics.core.dependencies import get_db_pool
from cloud_logics.deployment_groups.repository import (
    DeploymentGroup,
    DeploymentGroupAlreadyExistsError,
    create_group,
    get_group_by_name,
    list_groups,
)
from cloud_logics.deployment_groups.schemas import BatchResponse, CreateBatchRequest

router = APIRouter(prefix="/batches", tags=["batches"])


def _to_batch_response(group: DeploymentGroup) -> BatchResponse:
    return BatchResponse(batch_id=group.name, created_at=group.created_at)


@router.post("", response_model=BatchResponse, status_code=201)
async def create_batch(
    request: CreateBatchRequest, pool: AsyncConnectionPool = Depends(get_db_pool)
) -> BatchResponse:
    try:
        group = await create_group(pool, request.batch_id)
    except DeploymentGroupAlreadyExistsError as exc:
        raise HTTPException(
            status_code=409, detail=f"Batch '{request.batch_id}' already exists."
        ) from exc

    return _to_batch_response(group)


@router.get("", response_model=list[BatchResponse])
async def list_batches(pool: AsyncConnectionPool = Depends(get_db_pool)) -> list[BatchResponse]:
    groups = await list_groups(pool)
    return [_to_batch_response(group) for group in groups]


@router.get("/{batch_id}", response_model=BatchResponse)
async def show_batch(
    batch_id: str, pool: AsyncConnectionPool = Depends(get_db_pool)
) -> BatchResponse:
    group = await get_group_by_name(pool, batch_id)
    if group is None:
        raise HTTPException(status_code=404, detail=f"Batch '{batch_id}' does not exist.")

    return _to_batch_response(group)


@router.post("/assign", response_model=AssignDeviceResponse)
async def assign(
    request: AssignDeviceRequest, pool: AsyncConnectionPool = Depends(get_db_pool)
) -> AssignDeviceResponse:
    try:
        result = await assign_device(
            pool,
            device_serial_number=request.device_serial_number,
            to_batch_id=request.to_batch_id,
        )
    except DeviceNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except BatchNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    return AssignDeviceResponse(
        device_serial_number=result.device.serial_number,
        from_batch_id=result.from_batch_name,
        to_batch_id=result.to_batch_name,
        changed=result.changed,
    )
