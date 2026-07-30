"""Tests for software.soc.config."""

from __future__ import annotations

from pathlib import Path

import pytest

from software.soc.config import SOCConfig

_ENV_VARS = (
    "SOC_MODEL_PATH",
    "SOC_ROLLING_WINDOW_SIZE",
    "SOC_MIN_VOLTAGE_V",
    "SOC_MAX_VOLTAGE_V",
    "SOC_MIN_CURRENT_A",
    "SOC_MAX_CURRENT_A",
    "SOC_MIN_TEMP_C",
    "SOC_MAX_TEMP_C",
    "SOC_OUTPUT_SCALE",
    "SOC_OUTPUT_OFFSET",
    "SOC_CLAMP_ENABLED",
    "SOC_CLAMP_MIN",
    "SOC_CLAMP_MAX",
    "SOC_FEATURE_MEANS",
    "SOC_FEATURE_STDS",
)


def _clear_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _ENV_VARS:
        monkeypatch.delenv(name, raising=False)


def test_from_env_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_env(monkeypatch)

    config = SOCConfig.from_env()

    assert config.rolling_window_size == 10
    assert config.min_voltage_v == 0.0
    assert config.max_voltage_v == 1000.0
    assert config.output_scale == 1.0
    assert config.output_offset == 0.0
    assert config.clamp_enabled is True
    assert config.clamp_min == 0.0
    assert config.clamp_max == 100.0
    assert config.feature_means == (0.0,) * 8
    assert config.feature_stds == (1.0,) * 8
    # Packaged model resolves to a real file in this repo checkout.
    assert config.model_path.name == "xgboost_soc.onnx"
    assert config.model_path.is_file()


def test_from_env_reads_explicit_values(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_env(monkeypatch)
    monkeypatch.setenv("SOC_ROLLING_WINDOW_SIZE", "5")
    monkeypatch.setenv("SOC_OUTPUT_SCALE", "100")
    monkeypatch.setenv("SOC_CLAMP_ENABLED", "false")
    monkeypatch.setenv("SOC_MODEL_PATH", "/custom/model.onnx")

    config = SOCConfig.from_env()

    assert config.rolling_window_size == 5
    assert config.output_scale == 100.0
    assert config.clamp_enabled is False
    assert config.model_path == Path("/custom/model.onnx")


@pytest.mark.parametrize("value", ["true", "TRUE", "1", "yes", "on"])
def test_parse_bool_accepts_common_truthy_spellings(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    _clear_env(monkeypatch)
    monkeypatch.setenv("SOC_CLAMP_ENABLED", value)

    assert SOCConfig.from_env().clamp_enabled is True


@pytest.mark.parametrize("value", ["false", "0", "no", "off"])
def test_parse_bool_treats_anything_else_as_false(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    _clear_env(monkeypatch)
    monkeypatch.setenv("SOC_CLAMP_ENABLED", value)

    assert SOCConfig.from_env().clamp_enabled is False


def test_parse_bool_empty_string_falls_back_to_default(monkeypatch: pytest.MonkeyPatch) -> None:
    # An empty env var means "not really set" - falls back to
    # DEFAULT_CLAMP_ENABLED (True), not to False specifically. Kept as
    # its own test since SOC_CLAMP_ENABLED's default is True, unlike
    # ARDUINO_ENABLED's False default (where this distinction is invisible).
    _clear_env(monkeypatch)
    monkeypatch.setenv("SOC_CLAMP_ENABLED", "")

    assert SOCConfig.from_env().clamp_enabled is True


def test_feature_means_and_stds_parse_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_env(monkeypatch)
    monkeypatch.setenv("SOC_FEATURE_MEANS", "350,0,25,3500,0,0,350,0")
    monkeypatch.setenv("SOC_FEATURE_STDS", "40,50,10,5000,5,5,40,50")

    config = SOCConfig.from_env()

    assert config.feature_means == (350.0, 0.0, 25.0, 3500.0, 0.0, 0.0, 350.0, 0.0)
    assert config.feature_stds == (40.0, 50.0, 10.0, 5000.0, 5.0, 5.0, 40.0, 50.0)


def test_feature_means_wrong_count_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_env(monkeypatch)
    monkeypatch.setenv("SOC_FEATURE_MEANS", "1,2,3")

    with pytest.raises(ValueError, match="Expected 8"):
        SOCConfig.from_env()
