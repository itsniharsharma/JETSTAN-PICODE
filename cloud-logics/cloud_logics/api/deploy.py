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

import logging
import urllib.error
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel

from cloud_logics.config.settings import ConfigError, GHCRConfig, MQTTConfig
from cloud_logics.core.dependencies import get_db_pool
from cloud_logics.deployment_engine.adapters.ghcr_release_validator import (
    GHCRAuthenticationError,
    GHCRMalformedResponseError,
    GHCRRegistryError,
    GHCRReleaseValidator,
)
from cloud_logics.deployment_engine.adapters.mqtt_deployment_publisher import MqttDeploymentPublisher
from cloud_logics.deployment_engine.adapters.postgres_device_selector import PostgresDeviceSelector
from cloud_logics.deployment_engine.adapters.pypi_release_validator import PyPIReleaseValidator
from cloud_logics.deployment_engine.domain import DeploymentFilters, DeploymentResult
from cloud_logics.deployment_engine.errors import (
    NoFiltersProvidedError,
    NoMatchingDevicesError,
    ReleaseNotFoundError,
)
from cloud_logics.deployment_engine.ports import ReleaseValidatorPort
from cloud_logics.deployment_engine.service import DeploymentEngine

logger = logging.getLogger(__name__)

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


class DeployRequest(BaseModel):
    release: str
    # "pypi" is the default so every existing caller (none of whom send
    # this field at all) keeps deploying exactly as before - see this
    # module's own docstring update below and cloud-logics/tests/
    # test_deploy_api.py's explicit test for this default.
    artifact_type: Literal["pypi", "docker"] = "pypi"
    batch: str | None = None
    division: str | None = None
    subdivision: str | None = None
    model: str | None = None
    mfg_after: datetime | None = None


def _build_engine(
    request: DeployRequest, pool: AsyncConnectionPool = Depends(get_db_pool)
) -> DeploymentEngine:
    """Composition root: the one place concrete infrastructure is wired
    into the engine's ports.

    Declaring ``request: DeployRequest`` here (the same model the route
    function below also declares) is a supported FastAPI pattern, not a
    double body-read: FastAPI parses the request body once and hands
    the same parsed instance to every function in the dependency tree
    that asks for it. This is what lets artifact selection - which
    ``ReleaseValidatorPort`` implementation gets wired in - live entirely
    in this one composition-root function, exactly where every other
    "which adapter" decision already lives, rather than a second
    ad-hoc branch in the route body.

    ``MQTTConfig``/``GHCRConfig`` are read fresh here rather than once
    at app startup (contrast with ``PostgresConfig``, computed once in
    ``main.py``'s lifespan): Postgres is load-bearing for nearly every
    route this service has; MQTT/GHCR are needed only by this one
    feature. Requiring their credentials just to start the whole
    service (or to serve ``/health``, ``/batches``,
    ``/devices/provision``, none of which touch either) would be
    exactly the kind of accidental coupling this module's design
    review explicitly checks for. A missing config surfaces as a clear
    503 on this feature alone, not a failure to start.
    """
    try:
        mqtt_config = MQTTConfig.from_env()
    except ConfigError as exc:
        raise HTTPException(
            status_code=503, detail=f"Deployment engine unavailable: {exc}"
        ) from exc

    if request.artifact_type == "docker":
        try:
            ghcr_config = GHCRConfig.from_env()
        except ConfigError as exc:
            raise HTTPException(
                status_code=503, detail=f"Docker/GHCR deployment unavailable: {exc}"
            ) from exc
        release_validator: ReleaseValidatorPort = GHCRReleaseValidator(
            registry=ghcr_config.registry,
            image=ghcr_config.image,
            username=ghcr_config.username,
            token=ghcr_config.token,
        )
    else:
        release_validator = PyPIReleaseValidator(package_name=_VEHICLE_SOFTWARE_PACKAGE_NAME)

    return DeploymentEngine(
        release_validator=release_validator,
        device_selector=PostgresDeviceSelector(pool),
        publisher=MqttDeploymentPublisher(mqtt_config),
    )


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
    except (GHCRAuthenticationError, GHCRRegistryError, GHCRMalformedResponseError) as exc:
        # GHCRReleaseValidator's own registry call failed - not a
        # release_version/filters problem, so it gets its own status
        # code (502: this service acting as a gateway to GHCR, which
        # itself failed) instead of falling through to the generic
        # catch-all in core/errors.py, which would report the identical
        # "An unexpected error occurred." for every distinct failure
        # (auth rejected, registry unreachable, malformed response) -
        # making them indistinguishable from the client side. str(exc)
        # is already token-free by construction (see
        # ghcr_release_validator.py's own docstring/tests) - only the
        # registry host, image name, version, and HTTP status code ever
        # appear in one of these three exceptions' messages.
        logger.warning("GHCR release validation failed for %s: %s", request.release, exc)
        raise HTTPException(status_code=502, detail=f"GHCR error: {exc}") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        # Same reasoning, for the PyPI path's own validator: see
        # pypi_release_validator.py's own docstring - an infrastructure
        # failure (network/DNS/PyPI-side error, not a definitive 404)
        # deliberately propagates from there rather than being silently
        # treated as "release not found". No secret ever reaches this
        # exception (PyPI requests carry no credentials at all).
        logger.warning("PyPI release validation failed for %s: %s", request.release, exc)
        raise HTTPException(status_code=502, detail=f"Could not reach PyPI: {exc}") from exc

    return _to_response(result)
