"""Tests for software.soc.api - the exception -> HTTP status mapping,
including the two new failure modes the 64-sample sequence model
introduced (InsufficientHistoryError, ScalerLoadError). Routes/prefix
are unchanged from the previous implementation.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from software.soc import api
from software.soc.exceptions import (
    InferenceError,
    InsufficientHistoryError,
    InvalidTelemetryError,
    ModelLoadError,
    ScalerLoadError,
)

client = TestClient(api.app)


class _RaisingService:
    def __init__(self, exc: Exception) -> None:
        self._exc = exc

    def estimate_soc(self, voltage_v, current_a, temperature_c):
        raise self._exc


def _post_predict():
    return client.post("/soc/predict", json={"voltage_v": 380.0, "current_a": 10.0, "temperature_c": 25.0})


def test_router_is_mounted_under_soc_prefix() -> None:
    """Hits the REAL, unmocked app - no fake service injected. The real
    feature_scaler.npz is now supplied (see test_soc_scaler.py), so real
    service construction succeeds; with nothing predicted yet on this
    fresh service instance, the correct response is 200 with an empty
    object - the same "no data yet" convention used before this
    integration, not a 503."""
    response = client.get("/soc")
    assert response.status_code == 200
    assert response.json() == {}


def test_invalid_telemetry_maps_to_422(mocker) -> None:
    mocker.patch.object(api, "get_service", return_value=_RaisingService(InvalidTelemetryError("bad")))
    assert _post_predict().status_code == 422


def test_insufficient_history_maps_to_425(mocker) -> None:
    """New this integration: the 64-sample window isn't full yet - a
    distinct, retriable condition from a genuine error."""
    mocker.patch.object(api, "get_service", return_value=_RaisingService(InsufficientHistoryError("wait")))
    assert _post_predict().status_code == 425


def test_model_load_error_maps_to_503(mocker) -> None:
    mocker.patch.object(api, "get_service", return_value=_RaisingService(ModelLoadError("no model")))
    assert _post_predict().status_code == 503


def test_scaler_load_error_maps_to_503(mocker) -> None:
    """New this integration: a missing/malformed feature_scaler.npz is
    a deployment problem, same category as a missing model."""
    mocker.patch.object(api, "get_service", return_value=_RaisingService(ScalerLoadError("no scaler")))
    assert _post_predict().status_code == 503


def test_inference_error_maps_to_500(mocker) -> None:
    mocker.patch.object(api, "get_service", return_value=_RaisingService(InferenceError("onnx blew up")))
    assert _post_predict().status_code == 500


def test_latest_soc_returns_empty_object_when_nothing_predicted_yet(mocker) -> None:
    class _EmptyService:
        def get_latest(self):
            return None

    mocker.patch.object(api, "get_service", return_value=_EmptyService())

    response = client.get("/soc")

    assert response.status_code == 200
    assert response.json() == {}


def test_predict_returns_503_when_service_construction_itself_fails(mocker) -> None:
    """Regression test: get_service() (which constructs SOCService, which
    can raise ScalerLoadError/ModelLoadError) must be inside the same
    try/except as the method calls it guards - not a bare call ahead of
    it, which previously crashed every /soc* route with an unhandled 500
    whenever the scaler was missing."""
    mocker.patch.object(api, "get_service", side_effect=ScalerLoadError("no scaler"))
    assert _post_predict().status_code == 503


def test_status_endpoint_reports_the_real_model_and_scaler_as_loaded() -> None:
    """Hits the REAL, unmocked app. With both the real ONNX model and the
    real feature_scaler.npz now loadable, /soc/status must report both
    as loaded. Forces a real get_service() call first rather than relying
    on some earlier test having already warmed the process-wide singleton
    - this test must be correct regardless of test execution order."""
    from software.soc.service import get_service as real_get_service

    real_get_service()  # ensures the real singleton is actually constructed

    response = client.get("/soc/status")

    assert response.status_code == 200
    body = response.json()
    assert body["model_loaded"] is True
    assert body["scaler_loaded"] is True


def test_status_endpoint_stays_reachable_when_service_construction_fails(mocker, monkeypatch) -> None:
    """Regression coverage for the bug this integration fixed: even if
    SOCService construction fails (forced here via a bad SOC_SCALER_PATH
    plus a get_service() that raises, standing in for a real deployment
    with a corrupt/missing scaler), /soc/status must still return 200
    with a diagnostic body - not 503 - since reporting "why it's broken"
    is exactly this endpoint's job. It falls back to the standalone,
    service-independent check (get_model_status()) rather than requiring
    a working service."""
    monkeypatch.setenv("SOC_SCALER_PATH", "/nonexistent/feature_scaler.npz")
    mocker.patch.object(api, "get_service", side_effect=ScalerLoadError("no scaler"))

    response = client.get("/soc/status")

    assert response.status_code == 200
    body = response.json()
    assert body["scaler_loaded"] is False
