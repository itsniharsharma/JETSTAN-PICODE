"""Tests for software.soc.service."""

from __future__ import annotations

import pytest

from software.soc.exceptions import InvalidTelemetryError
from software.soc.model import ONNXModel
from software.soc.schemas import SOCResponse
from software.soc.service import SOCService, get_service, reset_service_singleton


@pytest.fixture(autouse=True)
def _reset_singletons():
    ONNXModel.reset_singleton()
    reset_service_singleton()
    yield
    ONNXModel.reset_singleton()
    reset_service_singleton()


def test_estimate_soc_returns_a_soc_response() -> None:
    service = SOCService()

    response = service.estimate_soc(380.0, 12.5, 28.0)

    assert isinstance(response, SOCResponse)
    assert response.unit == "%"
    assert response.model == "xgboost_soc.onnx"
    assert response.voltage_v == 380.0
    assert response.current_a == 12.5
    assert response.temperature_c == 28.0
    assert response.power_w == pytest.approx(4750.0)


def test_estimate_soc_caches_the_latest_result() -> None:
    service = SOCService()
    assert service.get_latest() is None

    response = service.estimate_soc(380.0, 12.5, 28.0)

    assert service.get_latest() == response


def test_estimate_soc_propagates_invalid_telemetry_errors() -> None:
    service = SOCService()

    with pytest.raises(InvalidTelemetryError):
        service.estimate_soc(float("nan"), 12.5, 28.0)

    # A rejected sample must never overwrite the last good cached result.
    assert service.get_latest() is None


def test_model_status_reports_not_loaded_before_first_use() -> None:
    # model_status() doesn't touch self at all - bypass __init__ (which
    # builds a default SOCPredictor, which eagerly loads the model) so
    # this genuinely observes the "nothing has loaded it yet" state.
    service = SOCService.__new__(SOCService)
    assert ONNXModel.is_loaded() is False

    status = service.model_status()

    assert status.model_loaded is False
    assert status.model_path.endswith("xgboost_soc.onnx")


def test_model_status_reports_loaded_after_first_use() -> None:
    service = SOCService()  # constructing SOCService loads the model eagerly

    status = service.model_status()

    assert status.model_loaded is True
    assert status.input_name == "input"


def test_get_service_returns_the_same_instance() -> None:
    first = get_service()
    second = get_service()

    assert first is second


def test_reset_service_singleton_forces_a_new_instance() -> None:
    first = get_service()
    reset_service_singleton()
    second = get_service()

    assert first is not second
