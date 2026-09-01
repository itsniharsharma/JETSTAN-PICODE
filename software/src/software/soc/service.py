"""Transport-agnostic SOC estimation service.

This is the layer any transport (REST today - see ``api.py``; MQTT, a
CAN bus, serial, or WebSocket later) is meant to sit on top of.
``SOCService`` itself imports nothing from FastAPI, MQTT, or any other
transport - it just turns telemetry into a
:class:`~software.soc.schemas.SOCResponse` and remembers the latest one.
External shape is unchanged from the previous implementation -
``test/server.py``'s existing ``get_service().estimate_soc(voltage_v,
current_a, temperature_c)`` call site required zero changes for this
integration.
"""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Optional

from software.soc.config import ONNX_PROVIDERS, SEQUENCE_LENGTH, SOCConfig
from software.soc.exceptions import ScalerLoadError
from software.soc.model import ONNXModel
from software.soc.predictor import SOCPredictor
from software.soc.scaler import load_scaler
from software.soc.schemas import ModelStatusResponse, SOCResponse


class SOCService:
    """Owns one continuous prediction stream (and its 64-sample rolling
    window) and the latest result."""

    def __init__(self, predictor: SOCPredictor | None = None) -> None:
        self._predictor = predictor or SOCPredictor()
        self._lock = threading.Lock()
        self._latest: Optional[SOCResponse] = None

    def estimate_soc(self, voltage_v: float, current_a: float, temperature_c: float) -> SOCResponse:
        """Validate telemetry, push it into the rolling window, and
        return (and cache) a fresh prediction once the window is full.

        Raises the same typed exceptions
        :meth:`~software.soc.predictor.SOCPredictor.predict` does -
        including :class:`~software.soc.exceptions.InsufficientHistoryError`
        while the 64-sample window is still filling - this layer doesn't
        swallow them; the transport adapter (``api.py``'s HTTP handler,
        ``test/server.py``'s background loop) is the one that knows how
        its own protocol should represent "not ready yet" vs. a real
        error.
        """
        result = self._predictor.predict(voltage_v, current_a, temperature_c)
        response = SOCResponse(
            soc=result.soc,
            unit="%",
            timestamp=datetime.now(timezone.utc).isoformat(),
            model=result.model_name,
            latency_ms=result.latency_ms,
            voltage_v=result.voltage_v,
            current_a=result.current_a,
            temperature_c=result.temperature_c,
            power_w=result.voltage_v * result.current_a,
            sample_count=result.sample_count,
        )
        with self._lock:
            self._latest = response
        return response

    def get_latest(self) -> Optional[SOCResponse]:
        """The most recent prediction, or ``None`` if nothing's been predicted yet."""
        with self._lock:
            return self._latest

    def model_status(self) -> ModelStatusResponse:
        """Whether the model is loaded, without forcing a load as a side effect.

        ``scaler_loaded`` is always ``True`` once this method is
        reachable at all: this ``SOCService`` instance could only have
        been constructed if its ``SOCPredictor`` (and therefore its
        scaler) already loaded successfully - see ``scaler.py``'s own
        docstring on why that load is mandatory, never best-effort. No
        need to re-load the scaler here just to confirm what's already
        proven by this object existing.
        """
        return get_model_status(sample_count=self._predictor.sample_count)


def get_model_status(sample_count: int = 0) -> ModelStatusResponse:
    """Standalone status check that does NOT require a working
    ``SOCService`` - deliberately independent of ``get_service()``, since
    the whole point of a status endpoint is to stay reachable and report
    *why* the service can't be built (e.g. the still-missing
    ``feature_scaler.npz``) rather than 503-ing itself.
    """
    config = SOCConfig.from_env()
    if not ONNXModel.is_loaded():
        return ModelStatusResponse(
            model_loaded=False, model_path=str(config.model_path), sequence_length=SEQUENCE_LENGTH
        )
    model = ONNXModel.instance(config)
    try:
        load_scaler(config)
        scaler_loaded = True
    except ScalerLoadError:
        scaler_loaded = False
    return ModelStatusResponse(
        model_loaded=True,
        model_path=str(model.model_path),
        input_name=model.input_name,
        providers=list(ONNX_PROVIDERS),
        scaler_loaded=scaler_loaded,
        sequence_length=SEQUENCE_LENGTH,
        sample_count=sample_count,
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
