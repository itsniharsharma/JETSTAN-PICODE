# software/soc — Battery SOC Inference

Self-contained battery State-of-Charge estimation, built around a
trained `xgboost_soc.onnx` model. Nothing in this package is imported
by `jetstan_agent` or the OTA/Arduino pipeline, and nothing outside this
package is imported by it (other than the shared `fastapi`/`pydantic`/
`onnxruntime`/`numpy` libraries already in `pyproject.toml`) — it's a
standalone module that happens to live in the same repository.

## Module architecture

```
telemetry.py   Raw input validation: is this a physically sane reading?
     |
features.py    Stateful feature engineering: raw reading -> the exact
     |         8-value vector the model was trained on.
     v
model.py       The ONNX model itself: loaded once, singleton, thread-safe.
     |
predictor.py   Composes the three above behind one call:
     |         predict(voltage, current, temperature) -> PredictionResult
     v
service.py     Transport-agnostic: turns a PredictionResult into a
     |         SOCResponse, caches the latest one, exposes model status.
     v
api.py         One transport (HTTP/FastAPI) on top of the service.
               Nothing above this line knows FastAPI exists.
```

`config.py`, `schemas.py`, and `exceptions.py` are used throughout the
stack rather than owned by one layer — config for every tunable (env
vars), schemas for the request/response contracts, exceptions for the
typed failure modes every layer above `model.py` can raise.

## Feature engineering flow

The model expects exactly 8 features, in this order (`features.FEATURE_NAMES`):

```
voltage_v, current_a, temperature_c, power_w, dv, di, voltage_mean, current_mean
```

`power_w`, `dv`, and `di` are derived per-sample; `voltage_mean`/
`current_mean` are rolling averages (window size: `SOC_ROLLING_WINDOW_SIZE`,
default 10). `dv`/`di` only mean anything relative to the *previous*
reading, so `FeatureEngineer` keeps that state internally (previous
voltage/current, plus a bounded rolling window) and updates it on every
call — one `FeatureEngineer` instance represents one continuous
telemetry stream, the same single-vehicle assumption
`software/logic/calculations.py`'s `BatteryState` already makes
elsewhere in this repo. On the very first sample (no history yet),
`dv`/`di` are `0.0` and the rolling means equal the sample itself.

`FeatureEngineer` is thread-safe (a lock around its internal state), so
concurrent prediction requests never corrupt or race on the rolling
window.

## How the ONNX model is loaded

`model.ONNXModel` is a thread-safe singleton (double-checked locking).
`ONNXModel.instance()` loads `xgboost_soc.onnx` via
`onnxruntime.InferenceSession(..., providers=["CPUExecutionProvider"])`
the *first* time it's called, and every call after that — from any
predictor, any request — reuses the same in-memory session. It's never
reloaded per prediction.

`api.py` eagerly calls `ONNXModel.instance()` in the FastAPI app's
`lifespan` startup hook, so the model is warm before the first request
ever arrives (rather than paying the load cost on whichever request
happens to be first). If loading fails at startup (missing file,
corrupt model, ...), it's logged and the app still starts — `/soc/status`
correctly reports `model_loaded: false`, and the first real prediction
request surfaces the same error as a proper `503`, instead of the whole
service being unreachable.

The model file itself is discovered via `importlib.resources` (see
`config._default_model_path`), the same pattern
`software/arduino_updates/config.py` uses for its packaged sketch — this
means it resolves correctly whether you're running from a git checkout
or a real `pip install`. Override with `SOC_MODEL_PATH` if you ever need
to point at a different `.onnx` file (a retrained model, say) without a
code change.

## How inference works

1. `telemetry.validate_telemetry()` rejects `None`, non-numeric, `NaN`,
   `inf`, or out-of-range (`SOC_MIN_VOLTAGE_V`/`SOC_MAX_VOLTAGE_V`, etc.)
   values with a specific `InvalidTelemetryError`.
2. `features.FeatureEngineer.transform()` computes the 8-value vector.
3. `predictor._standardize()` applies `(value - mean) / std` per feature
   (`SOC_FEATURE_MEANS` / `SOC_FEATURE_STDS`, identity by default).
4. `model.ONNXModel.run()` runs the (possibly standardized) vector
   through the session and returns the raw scalar output.
5. `predictor.SOCPredictor.predict()` applies a configurable linear
   transform (`SOC_OUTPUT_SCALE` * raw + `SOC_OUTPUT_OFFSET`), then
   (unless `SOC_CLAMP_ENABLED=false`) clamps to `[SOC_CLAMP_MIN, SOC_CLAMP_MAX]`
   (default `0`–`100`) — a tree-ensemble regressor can extrapolate
   outside a physically valid range on unusual inputs, and a battery can
   never really be negative or over 100% charged.

### Calibrating the input — read this first, it's the bigger issue

A diagnostic sweep of `xgboost_soc.onnx` (feeding it a wide range of
synthetic voltage/current/temperature values directly, bypassing real
sensors entirely, to check whether the model responds to input at all)
found: **it does respond** — different inputs produce different raw
outputs, so the model and this pipeline are mechanically working, not
broken. But its learned sensitivity only exists in roughly a `[-5, +5]`
window per feature. Sweeping voltage from 25V to 450V (current/temp
held fixed) returned the *exact same* output the entire way — the tree
ensemble has no splits out there, because it almost certainly never saw
raw-unit values like that during training. Feeding it real EV-scale
telemetry (300+ V, tens of amps) lands every single reading on the same
flat boundary leaf, which is why the AI SOC tile sits at a constant
`0%` regardless of what the vehicle is actually doing.

This is strong evidence the model was trained on **standardized
features** (typically mean-0, unit-variance — `[-5, +5]` covers ~5
standard deviations, comfortably wide for that), not raw physical
units. That scaling isn't recoverable from the ONNX file (confirmed via
`onnx.load(...)`: it's a bare `TreeEnsembleRegressor`, no embedded
`Scaler`/`Normalizer` node) — only the original training pipeline knows
the exact per-feature mean/std used.

**The fix, once you have (or can recompute) those numbers** — from the
training script/notebook, or by computing `mean`/`std` yourself over
the same training dataset for each of the 8 features in
`features.FEATURE_NAMES` order:

```
SOC_FEATURE_MEANS=350,0,25,3500,0,0,350,0
SOC_FEATURE_STDS=40,50,10,5000,5,5,40,50
```
(example numbers only — replace with your real training statistics).

`predictor._standardize()` applies these before every prediction. Set
both to all-zero-mean/unit-std (the default) to disable standardization
entirely if it turns out the training data genuinely wasn't scaled.

### Calibrating the output

Independently of the above: once inputs are properly scaled, the raw
output may *still* not be a direct 0–100 percentage (e.g. if training
labels were a 0–1 fraction). Feed the model a few readings you know the
true SOC for, compare against `soc_raw` (logged on every prediction),
and set `SOC_OUTPUT_SCALE`/`SOC_OUTPUT_OFFSET` accordingly. Both this
and the input scaling ship with identity defaults rather than a guess
deliberately — a wrong guess here would look plausible while being
silently wrong on every single prediction.

## API usage

Run standalone (separate from the main dashboard, its own port):

```bash
uvicorn software.soc.api:app --host 0.0.0.0 --port 8100
```

| Endpoint | Method | Purpose |
|---|---|---|
| `/soc/predict` | `POST` | Submit `{"voltage_v": .., "current_a": .., "temperature_c": ..}`, get a fresh `SOCResponse`. |
| `/soc` | `GET` | The latest cached prediction (`{}` if none yet — same convention as `software/test/server.py`'s `/telemetry`). |
| `/soc/status` | `GET` | `{"model_loaded": bool, "model_path": ..., ...}` |
| `/` | `GET` | The dashboard page (`soc_dashboard.html`), styled to match `software/frontend/index.html`. |

Example:

```bash
curl -X POST http://localhost:8100/soc/predict \
  -H "Content-Type: application/json" \
  -d '{"voltage_v": 380.0, "current_a": 12.5, "temperature_c": 28.0}'
```

```json
{
  "soc": 82.47,
  "unit": "%",
  "timestamp": "2026-07-30T10:15:00.123456+00:00",
  "model": "xgboost_soc.onnx",
  "latency_ms": 1.284,
  "voltage_v": 380.0,
  "current_a": 12.5,
  "temperature_c": 28.0,
  "power_w": 4750.0
}
```

Invalid input (missing/NaN/inf/out-of-range) returns `422` with a
message naming the offending field; a model/inference problem returns
`503`/`500` — never an unhandled crash.

## Logging

Every layer logs at the point that actually knows something happened:
model load (`model.py`, at `INFO`), rejected telemetry (`predictor.py`,
`WARNING`, before the exception propagates), every prediction's raw/
scaled/final SOC and latency (`predictor.py`, `INFO`), and inference
failures (`predictor.py`, `ERROR`, with the full traceback via
`logger.exception`).

## Future extension points

- **New transport (MQTT, CAN, serial, WebSocket)**: write a thin adapter
  that calls `service.get_service().estimate_soc(...)` — `service.py`
  has no FastAPI/HTTP-specific code in it at all, by design.
- **A better/retrained model**: point `SOC_MODEL_PATH` at the new
  `.onnx` file. As long as it still takes an `input` tensor of shape
  `(N, 8)` in the same feature order, nothing else changes. A model with
  a *different* feature set would mean updating `features.FEATURE_NAMES`
  and `FeatureEngineer.transform()` — still isolated to one file.
- **More battery analytics** (SOH, RUL, thermal warnings, ...): add
  sibling modules next to `predictor.py` following the same
  telemetry -> features -> model -> service shape; `api.py` gains new
  routes on the same router, `service.py` gains new methods. Nothing
  about the existing SOC path needs to change.
- **Mounting into the main dashboard** instead of running standalone:
  `from software.soc.api import router as soc_router` and
  `app.include_router(soc_router)` in `software/test/server.py` — the
  router's already prefixed under `/soc` and self-contained, so this is
  a two-line change whenever that's wanted.
