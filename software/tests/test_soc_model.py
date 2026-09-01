"""Tests for software.soc.model against the REAL production ONNX file -
not a fake, since the model artifact itself is genuinely present and
unmodified (only the scaler is missing)."""

from __future__ import annotations

import pytest

from software.soc.config import SOCConfig
from software.soc.exceptions import InferenceError, ModelLoadError
from software.soc.model import ONNXModel


@pytest.fixture(autouse=True)
def _reset_singleton():
    ONNXModel.reset_singleton()
    yield
    ONNXModel.reset_singleton()


def test_real_model_loads_and_reports_the_authoritative_contract() -> None:
    model = ONNXModel.instance()

    assert model.input_name == "input"
    assert model.output_name == "soc"


def test_instance_is_a_singleton() -> None:
    first = ONNXModel.instance()
    second = ONNXModel.instance()

    assert first is second


def test_missing_model_file_raises_model_load_error(tmp_path) -> None:
    base = SOCConfig.from_env()
    bad_config = SOCConfig(
        model_path=tmp_path / "does_not_exist.onnx",
        scaler_path=base.scaler_path,
        min_voltage_v=base.min_voltage_v, max_voltage_v=base.max_voltage_v,
        min_current_a=base.min_current_a, max_current_a=base.max_current_a,
        min_temp_c=base.min_temp_c, max_temp_c=base.max_temp_c,
        output_scale=base.output_scale, output_offset=base.output_offset,
        clamp_enabled=base.clamp_enabled, clamp_min=base.clamp_min, clamp_max=base.clamp_max,
    )

    with pytest.raises(ModelLoadError, match="not found"):
        ONNXModel(bad_config)


def test_run_accepts_a_real_64x5_sequence_and_returns_a_float() -> None:
    """Not asserting a specific SOC value - without the real scaler, the
    input isn't meaningfully calibrated (see test_soc_scaler.py) - only
    that the real ONNX graph executes correctly against the documented
    (64, 5) shape and returns a finite scalar, exactly as verified
    manually during the integration's own model inspection."""
    model = ONNXModel.instance()
    sequence = [[380.0, 10.0, 25.0, 10.0, 1.0] for _ in range(64)]

    result = model.run(sequence)

    assert isinstance(result, float)
    assert result == result  # not NaN


def test_run_rejects_wrong_shaped_sequences() -> None:
    model = ONNXModel.instance()
    wrong_shape = [[380.0, 10.0, 25.0, 10.0, 1.0] for _ in range(10)]  # only 10 timesteps, not 64

    with pytest.raises(InferenceError):
        model.run(wrong_shape)
