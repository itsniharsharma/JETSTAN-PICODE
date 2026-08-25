"""Tests for software._dotenv.

Uses a custom, unique env var name for the loader-level tests (never
ARDUINO_*/MQTT_* etc.) - load_dotenv() sets os.environ directly, which
monkeypatch does not track/auto-revert, so a real project variable name
here would risk leaking into other tests in the same session.
"""

from __future__ import annotations

import logging
import os

import pytest

from software._dotenv import load_config_env

_TEST_VAR = "JETSTAN_TEST_DOTENV_VALUE"


@pytest.fixture(autouse=True)
def _cleanup_test_var():
    yield
    os.environ.pop(_TEST_VAR, None)


def test_load_config_env_loads_from_the_production_file(tmp_path, mocker, monkeypatch) -> None:
    prod_file = tmp_path / "agent.env"
    prod_file.write_text(f"{_TEST_VAR}=from-production-file\n")
    mocker.patch("software._dotenv.PRODUCTION_ENV_FILE", prod_file)
    mocker.patch("software._dotenv._LOCAL_ENV_FILE", tmp_path / "does-not-exist.env")
    monkeypatch.delenv(_TEST_VAR, raising=False)

    load_config_env()

    assert os.environ[_TEST_VAR] == "from-production-file"


def test_load_config_env_never_overrides_an_already_set_variable(tmp_path, mocker, monkeypatch) -> None:
    """The existing project convention (load_dotenv's own default):
    real environment variables explicitly set always win."""
    prod_file = tmp_path / "agent.env"
    prod_file.write_text(f"{_TEST_VAR}=from-production-file\n")
    mocker.patch("software._dotenv.PRODUCTION_ENV_FILE", prod_file)
    mocker.patch("software._dotenv._LOCAL_ENV_FILE", tmp_path / "does-not-exist.env")
    monkeypatch.setenv(_TEST_VAR, "from-real-environment")

    load_config_env()

    assert os.environ[_TEST_VAR] == "from-real-environment"


def test_local_env_file_never_overrides_the_production_file(tmp_path, mocker, monkeypatch) -> None:
    prod_file = tmp_path / "agent.env"
    prod_file.write_text(f"{_TEST_VAR}=from-production-file\n")
    local_file = tmp_path / ".env"
    local_file.write_text(f"{_TEST_VAR}=from-local-dev-file\n")
    mocker.patch("software._dotenv.PRODUCTION_ENV_FILE", prod_file)
    mocker.patch("software._dotenv._LOCAL_ENV_FILE", local_file)
    monkeypatch.delenv(_TEST_VAR, raising=False)

    load_config_env()

    assert os.environ[_TEST_VAR] == "from-production-file"


def test_load_config_env_is_a_no_op_when_neither_file_exists(tmp_path, mocker, monkeypatch) -> None:
    mocker.patch("software._dotenv.PRODUCTION_ENV_FILE", tmp_path / "does-not-exist.env")
    mocker.patch("software._dotenv._LOCAL_ENV_FILE", tmp_path / "also-missing.env")
    monkeypatch.delenv(_TEST_VAR, raising=False)

    load_config_env()  # must not raise

    assert _TEST_VAR not in os.environ


def test_load_config_env_survives_a_permission_error_on_the_production_file(mocker, tmp_path) -> None:
    """The production file is root-owned, mode 600 - an unprivileged
    invocation of jetstan-ev without sudo must degrade gracefully
    (falling through to each config class's own defaults/validation),
    never crash with a raw PermissionError traceback."""
    mocker.patch("software._dotenv.PRODUCTION_ENV_FILE", tmp_path / "agent.env")
    mocker.patch("software._dotenv._LOCAL_ENV_FILE", tmp_path / "does-not-exist.env")
    mocker.patch(
        "software._dotenv.load_dotenv",
        side_effect=[PermissionError("Permission denied"), None],
    )

    load_config_env()  # must not raise


def test_load_config_env_never_logs_file_contents(tmp_path, mocker, monkeypatch, caplog) -> None:
    prod_file = tmp_path / "agent.env"
    prod_file.write_text("MQTT_PASSWORD=super-secret-value-should-never-appear-in-logs\n")
    mocker.patch("software._dotenv.PRODUCTION_ENV_FILE", prod_file)
    mocker.patch("software._dotenv._LOCAL_ENV_FILE", tmp_path / "does-not-exist.env")
    monkeypatch.delenv("MQTT_PASSWORD", raising=False)

    with caplog.at_level(logging.DEBUG):
        load_config_env()

    assert "super-secret-value-should-never-appear-in-logs" not in caplog.text
    os.environ.pop("MQTT_PASSWORD", None)
