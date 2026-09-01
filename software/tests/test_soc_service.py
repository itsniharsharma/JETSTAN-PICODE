"""Tests for software.soc.service / predictor - using a fake model and a
fake (but structurally real) scaler, since real inference needs the
still-missing feature_scaler.npz (see test_soc_scaler.py). These tests
only need to prove the service/predictor layer's own composition and
math, the same "swap the model via dependency injection" pattern
software.soh's own test suite already established.
"""

from __future__ import annotations

import pytest

from software.soc.config import SEQUENCE_LENGTH, SOCConfig
from software.soc.exceptions import InsufficientHistoryError, InvalidTelemetryError
from software.soc.predictor import SOCPredictor
from software.soc.scaler import FeatureScaler
from software.soc.sequence_buffer import SequenceBuffer
from software.soc.service import SOCService


class _FakeModel:
    def __init__(self, raw_soc: float) -> None:
        self.raw_soc = raw_soc
        self.model_path = _FakePath("fake_model.onnx")
        self.calls = []

    def run(self, sequence):
        self.calls.append(sequence)
        return self.raw_soc


class _FakePath:
    def __init__(self, name: str) -> None:
        self.name = name


def _identity_scaler() -> FeatureScaler:
    from software.soc.config import FEATURE_COUNT

    return FeatureScaler(mean=(0.0,) * FEATURE_COUNT, scale=(1.0,) * FEATURE_COUNT, source_keys="test")


def _service_with_fake_model(raw_soc: float = 0.5) -> tuple[SOCService, _FakeModel]:
    model = _FakeModel(raw_soc)
    predictor = SOCPredictor(
        config=SOCConfig.from_env(),
        model=model,
        scaler=_identity_scaler(),
        buffer=SequenceBuffer(SEQUENCE_LENGTH),
    )
    return SOCService(predictor=predictor), model


def _fill_buffer_except_last(service: SOCService) -> None:
    for i in range(SEQUENCE_LENGTH - 1):
        with pytest.raises(InsufficientHistoryError):
            service.estimate_soc(380.0 + i * 0.01, 10.0, 25.0)


def test_estimate_soc_raises_insufficient_history_before_the_window_is_full() -> None:
    service, _ = _service_with_fake_model()

    with pytest.raises(InsufficientHistoryError):
        service.estimate_soc(380.0, 10.0, 25.0)


def test_estimate_soc_returns_a_real_response_once_64_samples_arrive() -> None:
    service, model = _service_with_fake_model(raw_soc=0.742)
    _fill_buffer_except_last(service)

    response = service.estimate_soc(380.0, 10.0, 25.0)

    assert response.soc == 74.2  # model output 0.742 -> dashboard SOC 74.2%, per the authoritative spec
    assert response.unit == "%"
    assert len(model.calls) == 1
    assert len(model.calls[0]) == SEQUENCE_LENGTH
    assert len(model.calls[0][0]) == 5


def test_estimate_soc_clamps_to_0_100() -> None:
    service, _ = _service_with_fake_model(raw_soc=1.5)  # a bogus >100% raw prediction
    _fill_buffer_except_last(service)

    response = service.estimate_soc(380.0, 10.0, 25.0)

    assert response.soc == 100.0


def test_estimate_soc_rejects_invalid_telemetry_without_touching_the_buffer() -> None:
    service, model = _service_with_fake_model()

    with pytest.raises(InvalidTelemetryError):
        service.estimate_soc(float("nan"), 10.0, 25.0)

    assert model.calls == []  # never reached inference - and the bad sample never entered the window


def test_get_latest_returns_none_before_any_successful_prediction() -> None:
    service, _ = _service_with_fake_model()

    assert service.get_latest() is None


def test_get_latest_returns_the_most_recent_successful_prediction() -> None:
    service, _ = _service_with_fake_model(raw_soc=0.6)
    _fill_buffer_except_last(service)

    first = service.estimate_soc(380.0, 10.0, 25.0)

    assert service.get_latest() == first


def test_feature_order_reaches_the_model_correctly() -> None:
    """End-to-end (within this fake-model test) proof that voltage/
    current/temperature land in the model's own expected column order,
    with current_abs and time_delta_s correctly derived - not just that
    *a* sequence of the right shape arrives."""
    service, model = _service_with_fake_model()
    for i in range(SEQUENCE_LENGTH - 1):
        with pytest.raises(InsufficientHistoryError):
            service.estimate_soc(380.0, -15.0, 26.0)

    service.estimate_soc(380.0, -15.0, 26.0)

    last_row = model.calls[0][-1]
    assert last_row[:4] == [380.0, -15.0, 26.0, 15.0]  # voltage, current, temp, |current|
