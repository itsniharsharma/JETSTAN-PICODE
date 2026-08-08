"""Tests for software.soc.predictor."""

from __future__ import annotations

from pathlib import Path

import pytest

from software.soc.config import SOCConfig
from software.soc.exceptions import InvalidTelemetryError
from software.soc.features import FeatureEngineer
from software.soc.model import ONNXModel
from software.soc.predictor import SOCPredictor


def _config(**overrides) -> SOCConfig:
    values = dict(
        model_path=Path(__file__).resolve().parent.parent / "software" / "soc" / "xgboost_soc.onnx",
        rolling_window_size=10,
        min_voltage_v=0.0,
        max_voltage_v=1000.0,
        min_current_a=-1000.0,
        max_current_a=1000.0,
        min_temp_c=-40.0,
        max_temp_c=100.0,
        output_scale=1.0,
        output_offset=0.0,
        clamp_enabled=True,
        clamp_min=0.0,
        clamp_max=100.0,
        feature_means=(0.0,) * 8,
        feature_stds=(1.0,) * 8,
    )
    values.update(overrides)
    return SOCConfig(**values)


@pytest.fixture(autouse=True)
def _reset_singleton():
    ONNXModel.reset_singleton()
    yield
    ONNXModel.reset_singleton()


def _predictor(**config_overrides) -> SOCPredictor:
    config = _config(**config_overrides)
    return SOCPredictor(
        config=config,
        model=ONNXModel.instance(config),
        feature_engineer=FeatureEngineer(config.rolling_window_size),
    )


def test_predict_returns_a_prediction_result() -> None:
    predictor = _predictor()

    result = predictor.predict(380.0, 12.5, 28.0)

    assert isinstance(result.soc, float)
    assert result.model_name == "xgboost_soc.onnx"
    assert result.latency_ms >= 0.0


def test_predict_clamps_to_configured_bounds() -> None:
    # output_scale=0 forces the scaled result to exactly output_offset,
    # regardless of what the real model returns - deterministic clamp test.
    predictor = _predictor(output_scale=0.0, output_offset=500.0, clamp_min=0.0, clamp_max=100.0)

    result = predictor.predict(380.0, 12.5, 28.0)

    assert result.soc == 100.0


def test_predict_does_not_clamp_when_disabled() -> None:
    predictor = _predictor(output_scale=0.0, output_offset=500.0, clamp_enabled=False)

    result = predictor.predict(380.0, 12.5, 28.0)

    assert result.soc == 500.0


def test_predict_applies_scale_and_offset() -> None:
    predictor = _predictor(output_scale=0.0, output_offset=42.0, clamp_enabled=False)

    result = predictor.predict(380.0, 12.5, 28.0)

    assert result.soc == 42.0


def test_predict_rejects_invalid_telemetry() -> None:
    predictor = _predictor()

    with pytest.raises(InvalidTelemetryError):
        predictor.predict(float("nan"), 12.5, 28.0)


def test_feature_standardization_changes_the_raw_model_output() -> None:
    # Same telemetry, different feature_means/stds - the ONNX model must
    # actually see different input values, proving the standardization
    # step really is applied before inference, not silently skipped.
    unscaled = _predictor(feature_means=(0.0,) * 8, feature_stds=(1.0,) * 8, clamp_enabled=False)
    scaled = _predictor(
        feature_means=(350.0, 0.0, 25.0, 0.0, 0.0, 0.0, 350.0, 0.0),
        feature_stds=(40.0, 50.0, 10.0, 5000.0, 5.0, 5.0, 40.0, 50.0),
        clamp_enabled=False,
    )

    unscaled_result = unscaled.predict(380.0, 12.5, 28.0)
    scaled_result = scaled.predict(380.0, 12.5, 28.0)

    assert unscaled_result.soc_raw != scaled_result.soc_raw


def test_predict_maintains_rolling_state_across_calls() -> None:
    predictor = _predictor()

    first = predictor.predict(380.0, 12.5, 28.0)
    second = predictor.predict(375.0, 15.0, 28.5)

    assert first.features.dv == 0.0
    assert second.features.dv == pytest.approx(-5.0)
    assert second.features.di == pytest.approx(2.5)


def test_predict_logs_prediction(caplog) -> None:
    import logging

    predictor = _predictor()

    with caplog.at_level(logging.INFO):
        predictor.predict(380.0, 12.5, 28.0)

    assert "SOC prediction" in caplog.text


def test_predict_logs_invalid_telemetry(caplog) -> None:
    import logging

    predictor = _predictor()

    with caplog.at_level(logging.WARNING):
        with pytest.raises(InvalidTelemetryError):
            predictor.predict(float("nan"), 12.5, 28.0)

    assert "Rejected invalid telemetry" in caplog.text
