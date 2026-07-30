"""Tests for software.soc.model.

Uses the real bundled xgboost_soc.onnx for the happy-path tests
(loading a small local ONNX file is pure local computation, not a
network/hardware call - the same reasoning that lets test_arduino_flasher.py
etc. stay mock-only for subprocess/serial doesn't apply here) - and
mocks onnxruntime directly for failure paths the real model can't
easily be made to hit (a corrupt session, a malformed output shape).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from software.soc.config import SOCConfig
from software.soc.exceptions import InferenceError, ModelLoadError
from software.soc.model import ONNXModel, _ensure_soc_dependencies_installed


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


def test_loads_real_model_and_exposes_metadata() -> None:
    model = ONNXModel(_config())

    assert model.input_name == "input"
    assert model.output_names
    assert model.model_path.name == "xgboost_soc.onnx"


def test_run_returns_a_float() -> None:
    model = ONNXModel(_config())

    result = model.run([380.0, 12.5, 28.0, 4750.0, 0.0, 0.0, 380.0, 12.5])

    assert isinstance(result, float)


def test_instance_is_a_singleton() -> None:
    first = ONNXModel.instance(_config())
    second = ONNXModel.instance(_config())

    assert first is second


def test_is_loaded_reflects_singleton_state() -> None:
    assert ONNXModel.is_loaded() is False

    ONNXModel.instance(_config())

    assert ONNXModel.is_loaded() is True


def test_raises_model_load_error_when_file_missing(tmp_path) -> None:
    with pytest.raises(ModelLoadError, match="not found"):
        ONNXModel(_config(model_path=tmp_path / "does_not_exist.onnx"))


def test_raises_model_load_error_when_expected_input_missing(mocker, tmp_path) -> None:
    fake_model_path = tmp_path / "fake.onnx"
    fake_model_path.write_bytes(b"not a real onnx file, existence check only")

    fake_input = mocker.Mock(name="wrong_input_name")
    fake_session = mocker.Mock()
    fake_session.get_inputs.return_value = [fake_input]
    mocker.patch("software.soc.model.ort.InferenceSession", return_value=fake_session)

    with pytest.raises(ModelLoadError, match="Expected input"):
        ONNXModel(_config(model_path=fake_model_path))


def test_raises_model_load_error_when_session_construction_fails(mocker, tmp_path) -> None:
    fake_model_path = tmp_path / "fake.onnx"
    fake_model_path.write_bytes(b"garbage")
    mocker.patch(
        "software.soc.model.ort.InferenceSession", side_effect=RuntimeError("corrupt model")
    )

    with pytest.raises(ModelLoadError, match="corrupt model"):
        ONNXModel(_config(model_path=fake_model_path))


def test_run_raises_inference_error_when_session_run_fails(mocker) -> None:
    model = ONNXModel(_config())
    mocker.patch.object(model, "_session")
    model._session.run.side_effect = RuntimeError("boom")

    with pytest.raises(InferenceError, match="boom"):
        model.run([0.0] * 8)


def test_run_raises_inference_error_on_unexpected_output_shape(mocker) -> None:
    import numpy as np

    model = ONNXModel(_config())
    mocker.patch.object(model, "_session")
    model._session.run.return_value = [np.array([[1.0, 2.0]], dtype=np.float32)]

    with pytest.raises(InferenceError, match="single scalar"):
        model.run([0.0] * 8)


class TestEnsureSocDependenciesInstalled:
    """software.soc.model's self-healing bootstrap for an already-deployed
    device that never picks up new pyproject.toml dependencies via a
    normal OTA push (--no-deps) - see the function's own docstring."""

    def test_no_op_and_no_subprocess_when_already_importable(self, mocker) -> None:
        mocker.patch("software.soc.model.importlib.util.find_spec", return_value=object())
        run = mocker.patch("software.soc.model.subprocess.run")

        _ensure_soc_dependencies_installed()

        run.assert_not_called()

    def test_installs_only_the_missing_ones(self, mocker) -> None:
        # numpy "present" (find_spec returns non-None), onnxruntime "missing".
        mocker.patch(
            "software.soc.model.importlib.util.find_spec",
            side_effect=lambda name: object() if name == "numpy" else None,
        )
        run = mocker.patch(
            "software.soc.model.subprocess.run",
            return_value=__import__("subprocess").CompletedProcess(
                args=[], returncode=0, stdout="", stderr=""
            ),
        )

        _ensure_soc_dependencies_installed()

        run.assert_called_once()
        command = run.call_args.args[0]
        assert "numpy==2.5.1" not in command
        assert "onnxruntime==1.28.0" in command

    def test_raises_model_load_error_when_pip_install_fails(self, mocker) -> None:
        import subprocess

        mocker.patch("software.soc.model.importlib.util.find_spec", return_value=None)
        mocker.patch(
            "software.soc.model.subprocess.run",
            return_value=subprocess.CompletedProcess(
                args=[], returncode=1, stdout="", stderr="network unreachable"
            ),
        )

        with pytest.raises(ModelLoadError, match="network unreachable"):
            _ensure_soc_dependencies_installed()

    def test_raises_model_load_error_on_timeout(self, mocker) -> None:
        import subprocess

        mocker.patch("software.soc.model.importlib.util.find_spec", return_value=None)
        mocker.patch(
            "software.soc.model.subprocess.run",
            side_effect=subprocess.TimeoutExpired(cmd="pip", timeout=180),
        )

        with pytest.raises(ModelLoadError, match="did not finish"):
            _ensure_soc_dependencies_installed()
