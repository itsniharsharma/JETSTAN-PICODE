"""Tests for jetstan_agent._dotenv."""

from __future__ import annotations

from jetstan_agent._dotenv import load_local_env


def test_load_local_env_loads_variables_from_the_env_file(tmp_path, mocker, monkeypatch) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("JETSTAN_TEST_DOTENV_VALUE=from-file\n")
    mocker.patch("jetstan_agent._dotenv._ENV_PATH", env_file)
    monkeypatch.delenv("JETSTAN_TEST_DOTENV_VALUE", raising=False)

    load_local_env()

    import os

    assert os.environ["JETSTAN_TEST_DOTENV_VALUE"] == "from-file"


def test_load_local_env_never_overrides_an_already_set_variable(tmp_path, mocker, monkeypatch) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("JETSTAN_TEST_DOTENV_VALUE=from-file\n")
    mocker.patch("jetstan_agent._dotenv._ENV_PATH", env_file)
    monkeypatch.setenv("JETSTAN_TEST_DOTENV_VALUE", "from-real-environment")

    load_local_env()

    import os

    assert os.environ["JETSTAN_TEST_DOTENV_VALUE"] == "from-real-environment"


def test_load_local_env_is_a_no_op_when_file_missing(tmp_path, mocker) -> None:
    mocker.patch("jetstan_agent._dotenv._ENV_PATH", tmp_path / "does-not-exist.env")

    load_local_env()  # must not raise
