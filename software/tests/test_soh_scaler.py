"""Tests for software.soh.scaler.

Includes a direct regression test against the actually-shipped
feature_scaler.pkl, confirming it loads and calibrates correctly. An
earlier version of this file shipped a joblib-serialized scaler that
plain pickle.load() (what scaler.py has always used) could not read; the
verified deployment package replaced it with a plain-pickle-compatible
file (see JETSTAN_SOH_INTEGRATION.md) - this test exists so that if a
future artifact update breaks that again, it fails loudly here instead
of silently degrading to an uncalibrated identity fallback.
"""

from __future__ import annotations

import pickle

import pytest

from software.soh.config import FEATURE_COUNT, SOHConfig
from software.soh.exceptions import ScalerUnavailableError
from software.soh.scaler import load_scaler


class _FakeFittedScaler:
    """A minimal stand-in for a fitted sklearn StandardScaler - only the
    two attributes scaler.py actually reads, so these tests don't need a
    real sklearn install."""

    def __init__(self, mean, scale) -> None:
        self.mean_ = mean
        self.scale_ = scale


def _config_with_scaler_path(path) -> SOHConfig:
    base = SOHConfig.from_env()
    return SOHConfig(
        model_dir=base.model_dir,
        scaler_path=path,
        output_scale=base.output_scale,
        output_offset=base.output_offset,
        clamp_enabled=base.clamp_enabled,
        clamp_min=base.clamp_min,
        clamp_max=base.clamp_max,
    )


def test_the_currently_shipped_scaler_pkl_loads_and_calibrates() -> None:
    """Regression test, not a design assertion: today's packaged
    feature_scaler.pkl (from the verified deployment package) loads
    cleanly via plain pickle.load() and is a real, fitted, 9-feature
    StandardScaler. If this test ever fails, a future artifact update
    broke loading again - fix scaler.py or the artifact, don't "fix"
    this test to expect failure."""
    scaler = load_scaler(SOHConfig.from_env())

    assert scaler.is_calibrated is True
    assert len(scaler.mean) == FEATURE_COUNT
    assert len(scaler.scale) == FEATURE_COUNT
    assert scaler.detail == "loaded"


def test_missing_scaler_file_falls_back_to_identity(tmp_path) -> None:
    config = _config_with_scaler_path(tmp_path / "does_not_exist.pkl")

    scaler = load_scaler(config)

    assert scaler.is_calibrated is False
    assert "not found" in scaler.detail


def test_a_genuinely_valid_scaler_pickle_loads_and_calibrates(tmp_path) -> None:
    mean = tuple(float(i) for i in range(FEATURE_COUNT))
    scale = tuple(float(i + 1) for i in range(FEATURE_COUNT))
    path = tmp_path / "feature_scaler.pkl"
    with path.open("wb") as f:
        pickle.dump(_FakeFittedScaler(mean, scale), f)

    scaler = load_scaler(_config_with_scaler_path(path))

    assert scaler.is_calibrated is True
    assert scaler.mean == mean
    assert scaler.scale == scale


def test_wrong_feature_count_falls_back_to_identity(tmp_path) -> None:
    path = tmp_path / "feature_scaler.pkl"
    with path.open("wb") as f:
        pickle.dump(_FakeFittedScaler((0.0, 1.0), (1.0, 1.0)), f)

    scaler = load_scaler(_config_with_scaler_path(path))

    assert scaler.is_calibrated is False
    assert "expected" in scaler.detail.lower()


def test_transform_applies_standardization() -> None:
    mean = (10.0,) * FEATURE_COUNT
    scale = (2.0,) * FEATURE_COUNT
    from software.soh.scaler import FeatureScaler

    scaler = FeatureScaler(mean=mean, scale=scale, is_calibrated=True, detail="test")

    result = scaler.transform([12.0] * FEATURE_COUNT)

    assert result == [1.0] * FEATURE_COUNT


def test_transform_rejects_wrong_length() -> None:
    from software.soh.scaler import FeatureScaler

    scaler = FeatureScaler(
        mean=(0.0,) * FEATURE_COUNT, scale=(1.0,) * FEATURE_COUNT, is_calibrated=True, detail="test"
    )

    with pytest.raises(ScalerUnavailableError):
        scaler.transform([1.0, 2.0])
