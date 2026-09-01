"""State-of-Charge (SoC) inference for the Jetstan EV battery pack.

Production model: ``jetstan_soc_production.onnx`` - a 64-timestep,
5-feature sequence model (see ``config.py``'s own docstring for the
exact, onnxruntime-verified input/output contract), replacing an earlier
single-shot XGBoost model. Layering is unchanged from before:
config/exceptions/telemetry/model/service/api, plus ``sequence_buffer.py``
(new - the rolling 64-sample window this model needs) and ``scaler.py``
(now mandatory, not best-effort - see that file's own docstring).

``feature_scaler.npz`` (the model's mandatory train-time feature scaler)
now ships alongside the model. Every module here still treats it as
mandatory, never best-effort: a missing or malformed scaler raises
:class:`~software.soc.exceptions.ScalerLoadError` rather than falling
back to fabricated scaling values - see ``scaler.py``'s own docstring
for the real file's verified structure.
"""
