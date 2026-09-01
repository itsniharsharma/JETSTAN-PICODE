"""Tests for the new GET /health endpoint (software.test.server) - a
real gap found during the architecture audit: this app had no unified
health view, unlike soc/api.py and soh/api.py's own lifespan-backed
status endpoints."""

from __future__ import annotations

from fastapi.testclient import TestClient

from software.test.server import app


def test_health_endpoint_reports_process_healthy() -> None:
    client = TestClient(app)

    response = client.get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["process"] == "healthy"
    assert body["hardware"] in ("connected", "unavailable")
    assert body["soc_model"] in ("loaded", "not_loaded")


def test_health_endpoint_reports_hardware_unavailable_with_no_real_telemetry() -> None:
    """No Arduino attached in this test environment (and no shared
    state_dir populated) - hardware must honestly report unavailable,
    not fabricate a "connected" status."""
    client = TestClient(app)

    response = client.get("/health")

    assert response.json()["hardware"] == "unavailable"
