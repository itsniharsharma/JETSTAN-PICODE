"""State-of-Health (SoH) inference for the Jetstan EV battery pack.

Mirrors ``software/soc/``'s shape (config/exceptions/model/service/api).
The model itself takes the last few charge/discharge *cycles* as input
(a CNN+LSTM, "OptiCNN-SLSTM" - see ``model_config.json``), not a
single-shot reading the way SOC's XGBoost model does.

``inference.py`` in this same package is a verified deployment artifact
(see ``JETSTAN_SOH_INTEGRATION.md`` and ``deployment_manifest.json``,
also in this directory) - it rebuilds the exact trained Keras
architecture from ``model_config.json``'s hyperparameters and loads
``OptiCNN_SLSTM_B0005.weights.h5`` into it, then runs eagerly on
whatever device is actually present. ``model.py`` is a thin wrapper
around it (see that file's own docstring for why a wrapper, not a
direct dependency, is used elsewhere in this package).
"""
