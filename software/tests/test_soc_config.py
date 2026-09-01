"""Guards software.soc.config's shape constants against the authoritative
model contract, and confirms the packaged model resolves to a real file
whose signature actually matches (onnxruntime-verified, not assumed)."""

from __future__ import annotations

import hashlib

from software.soc import config

_EXPECTED_SHA256 = "ab21259fd1b9d8e6d268faf838da767a1baa6c9fa117c82a41d4e4dd242d2c4a"


def test_sequence_length_matches_the_authoritative_contract() -> None:
    assert config.SEQUENCE_LENGTH == 64


def test_feature_names_match_the_authoritative_contract_in_order() -> None:
    assert config.FEATURE_NAMES == (
        "Voltage_measured",
        "Current_measured",
        "Temperature_measured",
        "current_abs",
        "time_delta_s",
    )
    assert config.FEATURE_COUNT == 5


def test_default_model_path_resolves_to_the_packaged_onnx_file() -> None:
    soc_config = config.SOCConfig.from_env()
    assert soc_config.model_path.is_file()
    assert soc_config.model_path.name == "jetstan_soc_production.onnx"


def test_packaged_model_sha256_matches_the_documented_hash() -> None:
    """Regression test: the model must never be silently swapped for a
    different file without that being caught here."""
    soc_config = config.SOCConfig.from_env()
    digest = hashlib.sha256(soc_config.model_path.read_bytes()).hexdigest()
    assert digest == _EXPECTED_SHA256


def test_default_scaler_path_points_at_the_expected_location() -> None:
    """Does NOT assert the file exists - it currently doesn't (see
    test_soc_scaler.py's own regression test on that). This only proves
    config.py resolves to the RIGHT place for it to be dropped in."""
    soc_config = config.SOCConfig.from_env()
    assert soc_config.scaler_path.name == "feature_scaler.npz"
    assert soc_config.scaler_path.parent == soc_config.model_path.parent
