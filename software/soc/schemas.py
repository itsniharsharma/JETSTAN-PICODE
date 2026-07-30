"""Request/response schemas for the SOC inference module.

``pydantic`` models (already a transitive dependency of ``fastapi``, the
same way ``software/test/server.py`` uses it) rather than plain
dataclasses - these are the module's outward-facing contract, so they
get real input validation and JSON (de)serialization for free, both at
the API boundary and anywhere else in this module that wants the same
shape (the service layer, for instance).
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class TelemetryRequest(BaseModel):
    """Raw telemetry submitted for one SOC prediction."""

    voltage_v: float
    current_a: float
    temperature_c: float


class SOCResponse(BaseModel):
    """One SOC prediction, plus the inputs and metadata that produced it.

    The four fields from the original spec (``soc``, ``unit``,
    ``timestamp``, ``model``) come first; the rest are additive - the
    dashboard needs the raw telemetry and latency displayed alongside
    the prediction, and echoing them back here means it never needs a
    second round-trip to get them.
    """

    soc: float
    unit: str = "%"
    timestamp: str
    model: str
    latency_ms: float
    voltage_v: float
    current_a: float
    temperature_c: float
    power_w: float


class ModelStatusResponse(BaseModel):
    """Whether the ONNX model is loaded and ready, for the dashboard's
    "Model status" indicator and for health checks."""

    model_loaded: bool
    model_path: str
    input_name: str | None = None
    providers: list[str] = Field(default_factory=list)


class ErrorResponse(BaseModel):
    """Uniform error body for every 4xx/5xx this module returns."""

    error: str
    detail: str
