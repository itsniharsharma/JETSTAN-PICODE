"""Dashboard motor control (software.test.server): the slider's requests,
the confirmed state the gauge shows, and which real Arduino readings the
dashboard is allowed to use."""

from __future__ import annotations

import json
import time

import pytest
from fastapi.testclient import TestClient

from software.gen_sample.simulator import SensorSimulator
from software.sensors import motor_control
from software.test import server
from software.test.server import app


@pytest.fixture
def state_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("ARDUINO_STATE_DIR", str(tmp_path))
    monkeypatch.delenv("MOTOR_MAX_RPM", raising=False)
    # Saved and restored by hand, not via monkeypatch.setattr: Starlette's
    # State keeps attributes in an internal dict behind __getattr__, and
    # pytest >= 9.2's monkeypatch records such an attribute as "absent" -
    # so its undo *deletes* it, breaking every later test that reads it.
    saved = (app.state.last_motor_request_id, app.state.last_motor_speed_percent)
    app.state.last_motor_request_id = None
    app.state.last_motor_speed_percent = None
    yield tmp_path
    app.state.last_motor_request_id, app.state.last_motor_speed_percent = saved


def test_slider_speed_requests_a_continuous_run(state_dir) -> None:
    response = TestClient(app).post("/motor/speed", json={"speed_percent": 55})

    assert response.status_code == 200
    request = motor_control.read_pending_test_request(state_dir)
    assert request.mode == motor_control.MODE_RUN
    assert request.target_percent == 55


def test_slider_at_zero_requests_a_stop(state_dir) -> None:
    TestClient(app).post("/motor/speed", json={"speed_percent": 0})

    assert motor_control.read_pending_test_request(state_dir).mode == motor_control.MODE_STOP


def test_slider_beyond_the_firmware_cap_is_rejected(state_dir) -> None:
    response = TestClient(app).post("/motor/speed", json={"speed_percent": 101})

    assert response.status_code == 422
    assert motor_control.read_pending_test_request(state_dir) is None


def test_gauge_reads_the_confirmed_speed_as_rpm_of_the_full_scale(state_dir) -> None:
    motor_control.write_motor_state(state_dir, "RUNNING", 50)

    body = TestClient(app).get("/motor/speed").json()

    assert body["state"] == "RUNNING"
    assert body["speed_percent"] == 50
    assert body["max_rpm"] == 3350
    assert body["rpm"] == 1675  # 50% of the 3350 rpm full circle


def test_full_scale_rpm_is_configurable(state_dir, monkeypatch) -> None:
    monkeypatch.setenv("MOTOR_MAX_RPM", "4000")
    motor_control.write_motor_state(state_dir, "RUNNING", 25)

    body = TestClient(app).get("/motor/speed").json()

    assert (body["max_rpm"], body["rpm"]) == (4000, 1000)


def test_a_stale_running_report_is_not_trusted(state_dir) -> None:
    (state_dir / motor_control.MOTOR_STATE_FILENAME).write_text(
        json.dumps({"state": "RUNNING", "percent": 70, "timestamp": time.time() - 60})
    )

    body = TestClient(app).get("/motor/speed").json()

    assert body["state"] == "unknown"
    assert body["rpm"] is None


def test_a_stopped_motor_reads_zero(state_dir) -> None:
    motor_control.write_motor_state(state_dir, "SAFE", 0)

    body = TestClient(app).get("/motor/speed").json()

    assert (body["state"], body["speed_percent"], body["rpm"]) == ("SAFE", 0, 0)


def test_the_outcome_of_this_dashboards_request_is_reported(state_dir) -> None:
    client = TestClient(app)
    client.post("/motor/speed", json={"speed_percent": 30})
    request = motor_control.read_pending_test_request(state_dir)
    motor_control.write_test_result(
        state_dir,
        request_timestamp=request.timestamp,
        request_id=request.request_id,
        passed=False,
        final_state="awaiting_pong",
        detail="timed out waiting for stage 'awaiting_pong'",
        reason_code="ARDUINO_NOT_RESPONDING",
    )

    result = client.get("/motor/speed").json()["last_result"]

    assert result["passed"] is False
    assert result["reason_code"] == "ARDUINO_NOT_RESPONDING"
    assert 0 <= result["age_seconds"] < 5


# ---- which real Arduino readings the dashboard may use ----


def _publish_reading(state_dir, *, voltage: float, temp: float, temp_valid: bool) -> None:
    (state_dir / "latest_telemetry.json").write_text(
        json.dumps(
            {"timestamp": time.time(), "pack_voltage_v": voltage, "pack_temp_c": temp, "pack_temp_valid": temp_valid}
        )
    )


def test_an_unvalidated_arduino_temperature_and_bench_voltage_are_not_used(state_dir, monkeypatch) -> None:
    """The real rig: a 9 V bench reading and the firmware's 25.0 default
    with t_valid=false must not replace the pack values."""
    monkeypatch.delenv("DASHBOARD_USE_ARDUINO_PACK_VOLTAGE", raising=False)
    _publish_reading(state_dir, voltage=9.2, temp=25.0, temp_valid=False)
    sample = SensorSimulator().sample()

    overlaid = server._overlay_real_readings(sample)

    assert overlaid.pack_voltage_v == sample.pack_voltage_v
    assert overlaid.pack_temp_c == sample.pack_temp_c


def test_a_valid_arduino_temperature_is_used(state_dir, monkeypatch) -> None:
    monkeypatch.delenv("DASHBOARD_USE_ARDUINO_PACK_VOLTAGE", raising=False)
    _publish_reading(state_dir, voltage=9.2, temp=31.5, temp_valid=True)
    sample = SensorSimulator().sample()

    overlaid = server._overlay_real_readings(sample)

    assert overlaid.pack_temp_c == 31.5
    assert overlaid.pack_voltage_v == sample.pack_voltage_v


def test_arduino_pack_voltage_is_opt_in(state_dir, monkeypatch) -> None:
    monkeypatch.setenv("DASHBOARD_USE_ARDUINO_PACK_VOLTAGE", "true")
    _publish_reading(state_dir, voltage=372.4, temp=25.0, temp_valid=False)

    overlaid = server._overlay_real_readings(SensorSimulator().sample())

    assert overlaid.pack_voltage_v == 372.4
