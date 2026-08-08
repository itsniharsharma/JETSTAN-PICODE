"""Tests for jetstan_cli.config."""

from __future__ import annotations

import pytest

from jetstan_cli.config import ConfigError, get_api_base_url


def test_get_api_base_url_returns_value_from_env(monkeypatch) -> None:
    monkeypatch.setenv("JETSTAN_API", "http://127.0.0.1:8123")

    assert get_api_base_url() == "http://127.0.0.1:8123"


def test_get_api_base_url_strips_trailing_slash(monkeypatch) -> None:
    monkeypatch.setenv("JETSTAN_API", "http://127.0.0.1:8123/")

    assert get_api_base_url() == "http://127.0.0.1:8123"


def test_get_api_base_url_raises_when_unset(monkeypatch) -> None:
    monkeypatch.delenv("JETSTAN_API", raising=False)

    with pytest.raises(ConfigError):
        get_api_base_url()
