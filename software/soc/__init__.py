"""Battery SOC (State of Charge) inference, self-contained.

Everything related to estimating SOC from live voltage/current/temperature
telemetry lives in this package - the trained ``xgboost_soc.onnx`` model,
feature engineering, inference, a transport-agnostic service layer, an
HTTP API, and a dashboard. It has no dependency on, and is not depended
on by, ``jetstan_agent`` or the OTA/Arduino pipeline - see ``README.md``
for the full architecture.

Public surface most callers need:

    from software.soc.predictor import SOCPredictor
    result = SOCPredictor().predict(voltage_v=380.0, current_a=12.5, temperature_c=28.0)

or, for the cached/service-oriented form any transport adapter should use:

    from software.soc.service import get_service
    response = get_service().estimate_soc(380.0, 12.5, 28.0)
"""

from __future__ import annotations
