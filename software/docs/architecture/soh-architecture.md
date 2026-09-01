# SOH Architecture

```
CycleRecord ×3 (caller-supplied - see "known gap" below)
        ↓
cycle_builder.build_charging_tensor / build_discharging_tensor   (pure, no I/O)
        ↓  raw (3,582,9) / (3,179,9) tensors
service.SOHService.estimate_soh()
        ↓
model.SOHModel.run(charging, discharging)      <- the stable inference boundary
        ↓  delegates to
inference.SoHModel.predict()                    <- verified deployment package (build_model() + .weights.h5 + feature_scaler.pkl)
        ↓  raw soh fraction (~0-1)
service applies output_scale/offset/clamp
        ↓
SOHResponse  →  api.py's /soh, /soh/predict, /soh/status
```

`api.py` never loads model files directly — it only calls
`service.get_service()`. `model.py` is the one and only place that knows
how the model is actually loaded, and it's a thin wrapper: the real
loading/scaling logic lives in the verified `inference.py` package
(shipped as-is, not reimplemented — see that file's own
`deployment_manifest.json`/`JETSTAN_SOH_INTEGRATION.md` for its
provenance and verification record).

## Why a wrapper, not a direct dependency

An earlier version of `model.py` loaded a frozen TensorFlow SavedModel
export directly (`tf.saved_model.load(...).signatures["serving_default"]`).
That export's LSTM layers were traced with a GPU-only `CudnnRNNV3` op
baked in with no CPU fallback — confirmed via direct GraphDef inspection
and independently corroborated by a `tf2onnx` conversion attempt hitting
the same op. `inference.py`'s approach (rebuild the architecture as live
Keras layers, load weights) avoids this: a live Keras model resolves its
LSTM implementation at *call* time based on the actual device present,
not at a different machine's export time. Verified directly: 319,997
params (matches the manifest), three repeated CPU inference calls
returning identical output, no `CudnnRNNV3` error.

## Traceability

`GET /soh/status` reports `model_loaded`, `scaler_calibrated`, and
`scaler_detail` — the scaler's calibration state is genuinely checked
(not assumed), independent of whether the model itself loaded.
`model_config.json` and `metrics.json` (both shipped alongside the
weights) carry model version/metrics; `deployment_manifest.json` carries
SHA256 hashes of every artifact, checked during integration.

## Known, disclosed gap — not fabricated

`QC, QD, IR, Tmax, Tmin, Tavg, chargetime, cycle_number` are per-cycle
scalars a caller must supply via `CycleRecord`. **Nothing in Jetstan's
live telemetry currently produces these** — no code computes
charge/discharge cycle capacity, internal resistance, or per-cycle
temperature stats from raw sensor readings. The only source of cycle
data today is `testbench`-adjacent: `software/tests/soh_cycle_simulator.py`,
explicitly test-only. This is stated here so it stays visible, not
buried — see `cycle_builder.py`'s own module docstring for the same
disclosure at the code level.
