# SOC Architecture

Same shape as SOH, and predates this migration — used as the template
for SOH's own layering:

```
TelemetryRequest (voltage/current/temperature)
        ↓
telemetry.validate_telemetry()        (range/NaN/inf checks - pure)
        ↓
features.FeatureEngineer.transform()  (stateful: dv/di, rolling means - pure)
        ↓
predictor.SOCPredictor.predict()      (composes the above + model.run())
        ↓
model.ONNXModel.run()                 (the stable inference boundary - onnxruntime)
        ↓
service.SOCService.estimate_soc()     (applies output scale/offset/clamp, caches latest)
        ↓
SOCResponse  →  api.py's /soc, /soc/predict, /soc/status
```

Testable without hardware: `SOCPredictor`/`SOCService` accept an injected
`model`/`feature_engineer` (see `test_soh_service.py`'s `_FakeModel` for
the equivalent pattern now used by SOH's own tests) — no ONNX runtime or
real telemetry required to test the math.

`GET /soc/status` reports whether the ONNX model is loaded, mirroring
SOH's own status endpoint.
