"""Loads ``jetstan_soc_production.onnx`` exactly once and keeps it warm
in memory.

Same singleton shape as the previous SOC implementation (and
``software.soh.model``) - the first caller pays the load cost, every
caller after that reuses the same ``onnxruntime.InferenceSession``. The
input/output tensor names below (``"input"``, ``"soc"``) were confirmed
by directly loading the packaged model and reading
``session.get_inputs()``/``get_outputs()`` - not assumed from the
integration brief's prose, though they do match it exactly. File
integrity was independently confirmed too: this file's SHA256
(``ab21259f...d2c4a``) matches the documented hash.
"""

from __future__ import annotations

import logging
import threading

import numpy as np

from software.soc.config import MODEL_INPUT_NAME, MODEL_OUTPUT_NAME, ONNX_PROVIDERS, SOCConfig
from software.soc.exceptions import InferenceError, ModelLoadError

logger = logging.getLogger(__name__)

try:
    import onnxruntime as ort
except ImportError as exc:  # pragma: no cover - onnxruntime is a core dependency (pyproject.toml)
    raise ModelLoadError(
        f"onnxruntime is not installed (it is a core dependency - check the install): {exc}"
    ) from exc


class ONNXModel:
    """A loaded ONNX model, ready to run inference.

    Construct via :meth:`instance`, not directly - direct construction
    (``ONNXModel(config)``) is still available for tests that want an
    isolated instance.
    """

    _instance: "ONNXModel | None" = None
    _instance_lock = threading.Lock()

    def __init__(self, config: SOCConfig) -> None:
        if not config.model_path.is_file():
            raise ModelLoadError(f"ONNX model not found at {config.model_path}.")

        try:
            self._session = ort.InferenceSession(
                str(config.model_path), providers=list(ONNX_PROVIDERS)
            )
        except Exception as exc:  # noqa: BLE001 - wrap whatever onnxruntime raises
            raise ModelLoadError(f"Failed to load ONNX model: {exc}") from exc

        input_names = [i.name for i in self._session.get_inputs()]
        if MODEL_INPUT_NAME not in input_names:
            raise ModelLoadError(
                f"Expected input '{MODEL_INPUT_NAME}' not found in model "
                f"(model declares: {input_names})."
            )
        output_names = [o.name for o in self._session.get_outputs()]
        if MODEL_OUTPUT_NAME not in output_names:
            raise ModelLoadError(
                f"Expected output '{MODEL_OUTPUT_NAME}' not found in model "
                f"(model declares: {output_names})."
            )

        self.model_path = config.model_path
        self.input_name = MODEL_INPUT_NAME
        self.output_name = MODEL_OUTPUT_NAME
        logger.info(
            "SOC model loaded: %s (input=%s, output=%s, providers=%s)",
            config.model_path.name,
            self.input_name,
            self.output_name,
            self._session.get_providers(),
        )

    @classmethod
    def instance(cls, config: SOCConfig | None = None) -> "ONNXModel":
        """Return the process-wide singleton, loading it on first call."""
        if cls._instance is None:
            with cls._instance_lock:
                if cls._instance is None:
                    cls._instance = cls(config or SOCConfig.from_env())
        return cls._instance

    @classmethod
    def is_loaded(cls) -> bool:
        return cls._instance is not None

    @classmethod
    def reset_singleton(cls) -> None:
        """Drop the cached instance - test-only, so each test gets a
        clean slate instead of leaking a loaded model across tests."""
        with cls._instance_lock:
            cls._instance = None

    def run(self, sequence: list[list[float]]) -> float:
        """Run inference on one (64, 5) scaled sequence and return the
        raw SOC fraction (per the model's own [0, 1] output contract).

        ``sequence`` must already be scaled (see ``scaler.py``) and
        already validated as the right shape - this method's own job is
        purely tensor plumbing + onnxruntime invocation, not validation.
        """
        input_array = np.asarray([sequence], dtype=np.float32)  # (1, 64, 5)
        try:
            outputs = self._session.run([self.output_name], {self.input_name: input_array})
        except Exception as exc:  # noqa: BLE001 - onnxruntime's own exception types vary
            raise InferenceError(f"ONNX Runtime inference failed: {exc}") from exc

        if not outputs:
            raise InferenceError("ONNX Runtime returned no outputs.")

        raw_output = np.asarray(outputs[0]).reshape(-1)
        if raw_output.size != 1:
            raise InferenceError(
                f"Expected a single scalar output, got shape {outputs[0].shape}."
            )
        value = float(raw_output[0])
        if value != value:  # NaN check without importing math for one use
            raise InferenceError("ONNX Runtime returned NaN.")
        return value
