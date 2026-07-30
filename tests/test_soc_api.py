"""Tests for software.soc.api."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from software.soc.model import ONNXModel
from software.soc.service import reset_service_singleton


@pytest.fixture(autouse=True)
def _reset_singletons():
    ONNXModel.reset_singleton()
    reset_service_singleton()
    yield
    ONNXModel.reset_singleton()
    reset_service_singleton()


@pytest.fixture()
def client():
    from software.soc.api import app

    with TestClient(app) as test_client:
        yield test_client


def test_dashboard_page_served_at_root(client) -> None:
    response = client.get("/")

    assert response.status_code == 200
    assert "Jetstan SOC Monitor" in response.text


def test_predict_returns_soc_response(client) -> None:
    response = client.post(
        "/soc/predict",
        json={"voltage_v": 380.0, "current_a": 12.5, "temperature_c": 28.0},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["unit"] == "%"
    assert body["model"] == "xgboost_soc.onnx"
    assert body["voltage_v"] == 380.0
    assert body["power_w"] == pytest.approx(4750.0)
    assert "timestamp" in body
    assert "latency_ms" in body


def test_predict_rejects_invalid_telemetry_with_422(client) -> None:
    response = client.post(
        "/soc/predict",
        json={"voltage_v": None, "current_a": 12.5, "temperature_c": 28.0},
    )

    assert response.status_code == 422


def test_predict_rejects_nan_with_422(client) -> None:
    # httpx's json= refuses client-side to even construct a body
    # containing NaN (strict JSON has no NaN token) - send the raw bytes
    # instead, the same way a non-strict client actually could, so this
    # genuinely exercises the server's own rejection path rather than
    # just httpx's.
    response = client.post(
        "/soc/predict",
        content=b'{"voltage_v": NaN, "current_a": 12.5, "temperature_c": 28.0}',
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 422


def test_get_soc_returns_empty_object_before_any_prediction(client) -> None:
    response = client.get("/soc")

    assert response.status_code == 200
    assert response.json() == {}


def test_get_soc_returns_latest_prediction_after_one(client) -> None:
    client.post(
        "/soc/predict",
        json={"voltage_v": 380.0, "current_a": 12.5, "temperature_c": 28.0},
    )

    response = client.get("/soc")

    assert response.status_code == 200
    assert response.json()["voltage_v"] == 380.0


def test_status_endpoint_reports_model_loaded(client) -> None:
    response = client.get("/soc/status")

    assert response.status_code == 200
    body = response.json()
    assert body["model_loaded"] is True
    assert body["input_name"] == "input"


def test_predict_returns_503_when_model_missing(client, mocker) -> None:
    from software.soc.exceptions import ModelLoadError

    mocker.patch(
        "software.soc.service.SOCPredictor.predict",
        side_effect=ModelLoadError("model file missing"),
    )

    response = client.post(
        "/soc/predict",
        json={"voltage_v": 380.0, "current_a": 12.5, "temperature_c": 28.0},
    )

    assert response.status_code == 503


def test_predict_returns_500_on_inference_failure(client, mocker) -> None:
    from software.soc.exceptions import InferenceError

    mocker.patch(
        "software.soc.service.SOCPredictor.predict",
        side_effect=InferenceError("onnxruntime exploded"),
    )

    response = client.post(
        "/soc/predict",
        json={"voltage_v": 380.0, "current_a": 12.5, "temperature_c": 28.0},
    )

    assert response.status_code == 500
