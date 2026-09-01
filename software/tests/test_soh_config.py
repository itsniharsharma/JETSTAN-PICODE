"""Guards software.soh.config's hardcoded shape constants against
drifting from model_config.json - the same "duplicated constant + a
test that keeps them in sync" pattern already used for PYSERIAL_REQUIREMENT
(software/deployment/dependencies.py) and docker-runtime-requirements.txt.

model_config.json's own schema changed with the verified deployment
package update (see software/soh/JETSTAN_SOH_INTEGRATION.md): shapes now
live under "charge_input_shape"/"discharge_input_shape" (4-element lists)
rather than flat "cycles_per_subsample"/"charge_length"/"discharge_length"
keys, and the feature list key is "feature_names", not "features".
"""

from __future__ import annotations

import json

from software.soh import config

# Resolved via importlib.resources, exactly like config.py's own
# _default_model_dir() - NOT a hardcoded path relative to this test
# file's location. A prior version of this test hardcoded
# software/soh/model_config.json relative to tests/, which broke the
# moment the package moved from software/software/ to software/src/software/
# - the whole point of resolving packaged data through importlib.resources
# in the first place is that callers never need to know where the
# package physically lives on disk.
_MODEL_CONFIG_PATH = config._default_model_dir() / "model_config.json"


def _load_model_config() -> dict:
    return json.loads(_MODEL_CONFIG_PATH.read_text())


def test_model_config_file_exists() -> None:
    assert _MODEL_CONFIG_PATH.is_file()


def test_shape_constants_match_model_config() -> None:
    data = _load_model_config()
    charge_shape = data["charge_input_shape"]  # [1, cycles, charge_length, features]
    discharge_shape = data["discharge_input_shape"]  # [1, cycles, discharge_length, features]

    assert config.CYCLES_PER_SUBSAMPLE == charge_shape[1] == discharge_shape[1]
    assert config.CHARGE_LENGTH == charge_shape[2]
    assert config.DISCHARGE_LENGTH == discharge_shape[2]
    assert config.FEATURE_COUNT == charge_shape[3] == discharge_shape[3] == data["n_features"]


def test_feature_names_match_model_config() -> None:
    data = _load_model_config()
    assert list(config.FEATURE_NAMES) == data["feature_names"]
    assert config.FEATURE_COUNT == len(data["feature_names"])


def test_default_model_dir_resolves_to_the_directory_holding_all_three_artifacts() -> None:
    soh_config = config.SOHConfig.from_env()
    assert soh_config.model_dir.is_dir()
    assert (soh_config.model_dir / config.WEIGHTS_FILENAME).is_file()
    assert (soh_config.model_dir / config.SCALER_FILENAME).is_file()
    assert (soh_config.model_dir / config.MODEL_CONFIG_FILENAME).is_file()
    assert soh_config.scaler_path.name == "feature_scaler.pkl"
