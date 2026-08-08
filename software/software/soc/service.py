"""Transport-agnostic SOC estimation service.

This is the layer any transport (REST today - see ``api.py``; MQTT, a
CAN bus, serial, or WebSocket later) is meant to sit on top of.
``SOCService`` itself imports nothing from FastAPI, MQTT, or any other
transport - it just turns telemetry into a :class:`~software.soc.schemas.SOCResponse`
and remembers the latest one. Wiring up a new transport later means
writing a new thin adapter that calls :meth:`SOCService.estimate_soc`,
never touching this file.
"""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Optional

from software.soc.config import ONNX_PROVIDERS, SOCConfig
from software.soc.model import ONNXModel
from software.soc.predictor import SOCPredictor
from software.soc.schemas import ModelStatusResponse, SOCResponse


class SOCService:
    """Owns one continuous prediction stream and the latest result."""

    def __init__(self, predictor: SOCPredictor | None = None) -> None:
        self._predictor = predictor or SOCPredictor()
        self._lock = threading.Lock()
        self._latest: Optional[SOCResponse] = None

    def estimate_soc(self, voltage_v: float, current_a: float, temperature_c: float) -> SOCResponse:
        """Validate telemetry, run inference, and return (and cache) the result.

        Raises the same typed exceptions :class:`~software.soc.predictor.SOCPredictor.predict`
        does - this layer doesn't swallow them, since a transport adapter
        (an HTTP handler, an MQTT callback, ...) is the one that knows
        how its own protocol should represent an error.
        """
        result = self._predictor.predict(voltage_v, current_a, temperature_c)
        response = SOCResponse(
            soc=result.soc,
            unit="%",
            timestamp=datetime.now(timezone.utc).isoformat(),
            model=result.model_name,
            latency_ms=result.latency_ms,
            voltage_v=result.features.voltage_v,
            current_a=result.features.current_a,
            temperature_c=result.features.temperature_c,
            power_w=result.features.power_w,
        )
        with self._lock:
            self._latest = response
        return response

    def get_latest(self) -> Optional[SOCResponse]:
        """The most recent prediction, or ``None`` if nothing's been predicted yet."""
        with self._lock:
            return self._latest

    def model_status(self) -> ModelStatusResponse:
        """Whether the model is loaded, without forcing a load as a side effect."""
        config = SOCConfig.from_env()
        if not ONNXModel.is_loaded():
            return ModelStatusResponse(model_loaded=False, model_path=str(config.model_path))
        model = ONNXModel.instance(config)
        return ModelStatusResponse(
            model_loaded=True,
            model_path=str(model.model_path),
            input_name=model.input_name,
            providers=list(ONNX_PROVIDERS),
        )


_service: Optional[SOCService] = None
_service_lock = threading.Lock()


def get_service() -> SOCService:
    """The process-wide service singleton - one continuous telemetry
    stream per process, shared across every request/caller."""
    global _service
    if _service is None:
        with _service_lock:
            if _service is None:
                _service = SOCService()
    return _service


def reset_service_singleton() -> None:
    """Drop the cached service - test-only, for a clean slate per test."""
    global _service
    with _service_lock:
        _service = None
