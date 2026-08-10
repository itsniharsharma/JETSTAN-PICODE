"""HTTP transport for the deployment engine - the composition root.

This is the *only* file in the deployment-engine feature that is
allowed to know FastAPI exists, and the only place concrete adapters
(PyPI, PostgreSQL, MQTT) get wired into ``deployment_engine.service``'s
ports. Every actual rule - release validation, device selection, MQTT
publish - lives entirely in ``deployment_engine/``; this file only
translates HTTP in/out and decides *which* adapters to use.

``POST /deploy`` is an action, not a resource: it triggers a deployment
and reports the outcome, nothing is created or stored server-side (see
``deployment_engine/domain.py``'s own docstring on why there is no
deployment id or history) - a 200 with the outcome, not a 201 with a
new resource's location.
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel

from cloud_logics.config.settings import ConfigError, MQTTConfig
from cloud_logics.core.dependencies import get_db_pool
from cloud_logics.deployment_engine.adapters.mqtt_deployment_publisher import MqttDeploymentPublisher
from cloud_logics.deployment_engine.adapters.postgres_device_selector import PostgresDeviceSelector
from cloud_logics.deployment_engine.adapters.pypi_release_validator import PyPIReleaseValidator
from cloud_logics.deployment_engine.domain import DeploymentFilters, DeploymentResult
from cloud_logics.deployment_engine.errors import (
    NoFiltersProvidedError,
    NoMatchingDevicesError,
    ReleaseNotFoundError,
)
from cloud_logics.deployment_engine.service import DeploymentEngine

router = APIRouter(prefix="/deploy", tags=["deploy"])

# POST /deploy is the vehicle-software deployment path - "release" here
# always means a jetstan_ev_software version, never jetstan-agent's own
# version. Agent releases are published (and their own OTA trigger sent)
# entirely separately, via `jetstan release --package agent` / jetstan_deploy.py's
# publish_ota_message() - that path never touches this endpoint, and this
# endpoint never touches that one. Keeping this name as a single constant,
# not a request field, is deliberate: which PyPI project "vehicle software"
# means is this service's own decision, not something a caller should be
# able to influence per-request.
_VEHICLE_SOFTWARE_PACKAGE_NAME = "jetstan_ev_software"


def _build_engine(pool: AsyncConnectionPool = Depends(get_db_pool)) -> DeploymentEngine:
    """Composition root: the one place concrete infrastructure is wired
    into the engine's ports.

    ``MQTTConfig`` is read fresh here rather than once at app startup
    (contrast with ``PostgresConfig``, computed once in ``main.py``'s
    lifespan): Postgres is load-bearing for nearly every route this
    service has; MQTT is needed only by this one feature. Requiring
    MQTT credentials just to start the whole service (or to serve
    ``/health``, ``/batches``, ``/devices/provision``, none of which
    touch MQTT) would be exactly the kind of accidental coupling this
    module's design review explicitly checks for. A missing MQTT config
    surfaces as a clear 503 on this feature alone, not a failure to start.
    """
    try:
        mqtt_config = MQTTConfig.from_env()
    except ConfigError as exc:
        raise HTTPException(
            status_code=503, detail=f"Deployment engine unavailable: {exc}"
        ) from exc

    return DeploymentEngine(
        release_validator=PyPIReleaseValidator(package_name=_VEHICLE_SOFTWARE_PACKAGE_NAME),
        device_selector=PostgresDeviceSelector(pool),
        publisher=MqttDeploymentPublisher(mqtt_config),
    )


class DeployRequest(BaseModel):
    release: str
    batch: str | None = None
    division: str | None = None
    subdivision: str | None = None
    model: str | None = None
    mfg_after: datetime | None = None


class DeployResponse(BaseModel):
    release: str
    matched_device_count: int
    published: bool


def _to_response(result: DeploymentResult) -> DeployResponse:
    return DeployResponse(
        release=result.release_version,
        matched_device_count=result.matched_device_count,
        published=result.published,
    )


@router.post("", response_model=DeployResponse)
async def deploy(
    request: DeployRequest, engine: DeploymentEngine = Depends(_build_engine)
) -> DeployResponse:
    filters = DeploymentFilters(
        batch=request.batch,
        division=request.division,
        subdivision=request.subdivision,
        model=request.model,
        manufactured_after=request.mfg_after,
    )
    try:
        result = await engine.deploy(release_version=request.release, filters=filters)
    except ReleaseNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except NoFiltersProvidedError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except NoMatchingDevicesError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    return _to_response(result)
