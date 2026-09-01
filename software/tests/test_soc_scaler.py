"""Tests for software.soc.scaler - the mandatory (non-best-effort)
feature scaler loader.

Includes a direct regression test loading the REAL, now-supplied
``feature_scaler.npz`` and asserting its actual on-disk structure
(mean/scale arrays, feature order) rather than assuming it - see
scaler.py's own docstring for the container format this was verified
against.
"""

from __future__ import annotations

import numpy as np
import pytest

from software.soc.config import FEATURE_COUNT, FEATURE_NAMES, SOCConfig
from software.soc.exceptions import ScalerLoadError
from software.soc.scaler import FeatureScaler, load_scaler


def _config_with_scaler_path(path) -> SOCConfig:
    base = SOCConfig.from_env()
    return SOCConfig(
        model_path=base.model_path,
        scaler_path=path,
        min_voltage_v=base.min_voltage_v,
        max_voltage_v=base.max_voltage_v,
        min_current_a=base.min_current_a,
        max_current_a=base.max_current_a,
        min_temp_c=base.min_temp_c,
        max_temp_c=base.max_temp_c,
        output_scale=base.output_scale,
        output_offset=base.output_offset,
        clamp_enabled=base.clamp_enabled,
        clamp_min=base.clamp_min,
        clamp_max=base.clamp_max,
    )


def test_the_real_shipped_feature_scaler_npz_loads_with_the_expected_structure() -> None:
    """Regression test against the REAL, now-supplied
    src/software/soc/feature_scaler.npz - not a fake. Confirms both that
    it loads (the file exists, is well-formed, and matches the model's
    5-feature contract) and that its actual on-disk values are what a
    direct numpy.load() inspection found: a mean/scale (StandardScaler)
    export with a 'features' array whose order matches FEATURE_NAMES
    exactly."""
    config = SOCConfig.from_env()
    assert config.scaler_path.is_file()

    scaler = load_scaler(config)

    assert scaler.source_keys == "mean/scale"
    assert len(scaler.mean) == FEATURE_COUNT
    assert len(scaler.scale) == FEATURE_COUNT
    assert all(s > 0 for s in scaler.scale)  # a zero/negative scale would be a malformed export

    with np.load(config.scaler_path, allow_pickle=True) as raw:
        assert tuple(str(n) for n in raw["features"].reshape(-1).tolist()) == FEATURE_NAMES
        assert tuple(raw["mean"].reshape(-1).tolist()) == scaler.mean
        assert tuple(raw["scale"].reshape(-1).tolist()) == scaler.scale


def test_scaler_with_mismatched_feature_order_is_rejected(tmp_path) -> None:
    """The real file happens to ship a 'features' array naming its
    columns - load_scaler() cross-checks it against FEATURE_NAMES so a
    reordered/renamed scaler fails loudly instead of silently scaling
    the wrong column with the wrong stats."""
    path = tmp_path / "feature_scaler.npz"
    wrong_order = np.array(
        ["Current_measured", "Voltage_measured", "Temperature_measured", "current_abs", "time_delta_s"],
        dtype=object,
    )
    np.savez(path, mean=np.zeros(5), scale=np.ones(5), features=wrong_order)

    with pytest.raises(ScalerLoadError, match="does not match"):
        load_scaler(_config_with_scaler_path(path))


def test_missing_scaler_file_raises_with_the_expected_path_named(tmp_path) -> None:
    config = _config_with_scaler_path(tmp_path / "does_not_exist.npz")

    with pytest.raises(ScalerLoadError, match="does_not_exist.npz"):
        load_scaler(config)


def test_standard_scaler_convention_mean_scale_loads_correctly(tmp_path) -> None:
    path = tmp_path / "feature_scaler.npz"
    mean = np.array([1.0, 2.0, 3.0, 4.0, 5.0])
    scale = np.array([0.5, 0.5, 0.5, 0.5, 0.5])
    np.savez(path, mean=mean, scale=scale)

    scaler = load_scaler(_config_with_scaler_path(path))

    assert scaler.mean == (1.0, 2.0, 3.0, 4.0, 5.0)
    assert scaler.scale == (0.5, 0.5, 0.5, 0.5, 0.5)
    assert scaler.source_keys == "mean/scale"


def test_minmax_scaler_convention_min_max_loads_correctly(tmp_path) -> None:
    path = tmp_path / "feature_scaler.npz"
    data_min = np.array([0.0, -10.0, 0.0, 0.0, 0.0])
    data_max = np.array([10.0, 10.0, 100.0, 100.0, 60.0])
    np.savez(path, min=data_min, max=data_max)

    scaler = load_scaler(_config_with_scaler_path(path))

    assert scaler.mean == tuple(data_min.tolist())
    assert scaler.scale == pytest.approx(tuple((data_max - data_min).tolist()))
    assert scaler.source_keys == "min/max"


def test_unrecognized_keys_raise_rather_than_guess(tmp_path) -> None:
    path = tmp_path / "feature_scaler.npz"
    np.savez(path, some_other_array=np.array([1, 2, 3]))

    with pytest.raises(ScalerLoadError, match="some_other_array"):
        load_scaler(_config_with_scaler_path(path))


def test_wrong_feature_count_raises(tmp_path) -> None:
    path = tmp_path / "feature_scaler.npz"
    np.savez(path, mean=np.array([1.0, 2.0]), scale=np.array([1.0, 1.0]))

    with pytest.raises(ScalerLoadError, match="expected 5"):
        load_scaler(_config_with_scaler_path(path))


def test_transform_applies_standardization() -> None:
    scaler = FeatureScaler(
        mean=(10.0,) * FEATURE_COUNT, scale=(2.0,) * FEATURE_COUNT, source_keys="test"
    )

    result = scaler.transform([12.0] * FEATURE_COUNT)

    assert result == [1.0] * FEATURE_COUNT


def test_transform_rejects_wrong_length() -> None:
    scaler = FeatureScaler(
        mean=(0.0,) * FEATURE_COUNT, scale=(1.0,) * FEATURE_COUNT, source_keys="test"
    )

    with pytest.raises(ScalerLoadError):
        scaler.transform([1.0, 2.0])
