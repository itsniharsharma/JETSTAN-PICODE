"""HTTP transport for device provisioning.

One endpoint: ``POST /devices/provision``. Not registration, not OTA,
not deployment - see ``provisioning/__init__.py``'s docstring for the
distinction. This file only translates HTTP in/out of
``provisioning.service``; every actual rule lives there.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response
from psycopg_pool import AsyncConnectionPool

from cloud_logics.core.dependencies import get_db_pool
from cloud_logics.provisioning.schemas import DeviceIdentityResponse, ProvisionDeviceRequest
from cloud_logics.provisioning.service import DeploymentGroupNotFoundError, provision_device

router = APIRouter(prefix="/devices", tags=["devices"])


@router.post("/provision", response_model=DeviceIdentityResponse)
async def provision(
    request: ProvisionDeviceRequest,
    response: Response,
    pool: AsyncConnectionPool = Depends(get_db_pool),
) -> DeviceIdentityResponse:
    try:
        result = await provision_device(
            pool,
            deployment_group=request.deployment_group,
            hardware_fingerprint=request.hardware_fingerprint,
            agent_version=request.agent_version,
            division=request.division,
            subdivision=request.subdivision,
            model=request.model,
            factory_id=request.factory_id,
        )
    except DeploymentGroupNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail=f"Deployment group '{request.deployment_group}' does not exist.",
        ) from exc

    # 201 for a genuinely new device, 200 when returning an existing
    # identity (see provisioning/service.py's ProvisionResult.created) -
    # lets a caller distinguish "just provisioned" from "already was"
    # without parsing the body.
    response.status_code = 201 if result.created else 200

    device = result.device
    return DeviceIdentityResponse(
        device_uuid=device.device_uuid,
        deployment_group=device.deployment_group_name,
        serial_number=device.serial_number,
        identity_hash=device.identity_hash,
        hardware_fingerprint=device.hardware_fingerprint,
        created_at=device.created_at,
        agent_version=device.agent_version,
        schema_version=device.schema_version,
        division=device.division,
        subdivision=device.subdivision,
        model=device.model,
        factory_id=device.factory_id,
    )
