"""Resilience of Arduino toolchain provisioning and the deployment worker.

Covers the failure modes seen on a real device: a slow download killed by
a fixed time limit and never retried, partial downloads piling up on the
SD card, slow failures while offline, and one failed attempt leaving the
Arduino un-provisioned until the next restart.
"""

from __future__ import annotations

import dataclasses
import sys
import threading
import time
import types

import pytest

from software import deployment
from software.arduino_updates import provisioner
from software.arduino_updates.config import ArduinoConfig
from software.arduino_updates.exceptions import ToolchainDeferredError
from software.deployment.dag import DagResult, TaskOutcome


@pytest.fixture
def config(tmp_path, monkeypatch) -> ArduinoConfig:
    monkeypatch.setenv("ARDUINO_STATE_DIR", str(tmp_path))
    return ArduinoConfig.from_env()


@pytest.fixture
def fast_polling(monkeypatch):
    monkeypatch.setattr(provisioner, "_PROGRESS_POLL_SECONDS", 0.1)


# ---- progress-aware download watch ----


def test_a_stalled_command_is_killed_and_reported_not_raised(tmp_path, fast_polling) -> None:
    result = provisioner.run_with_progress_watch(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        watch_dir=tmp_path,
        stall_seconds=0.5,
        max_seconds=20,
    )

    assert result.returncode == 124
    assert "stalled" in result.stderr


def test_a_slow_but_progressing_command_is_not_killed(tmp_path, fast_polling) -> None:
    """Total run time (~6s) well past stall_seconds (2.5s), but bytes keep
    arriving every 0.4s - a slow link must not be mistaken for a dead one.
    The stall window is deliberately several times the write interval so
    interpreter start-up on a loaded machine can't look like a stall."""
    script = (
        "import pathlib, sys, time\n"
        "f = pathlib.Path(sys.argv[1]) / 'download.part'\n"
        "for _ in range(15):\n"
        "    with f.open('ab') as h: h.write(b'x' * 1024)\n"
        "    time.sleep(0.4)\n"
    )
    started = time.monotonic()
    result = provisioner.run_with_progress_watch(
        [sys.executable, "-c", script, str(tmp_path)],
        watch_dir=tmp_path,
        stall_seconds=2.5,
        max_seconds=60,
    )

    assert result.returncode == 0, result.stderr
    assert time.monotonic() - started > 2.5  # it really did outlive the stall window


def test_the_outer_ceiling_still_applies_to_a_progressing_command(tmp_path, fast_polling) -> None:
    script = (
        "import pathlib, sys, time\n"
        "f = pathlib.Path(sys.argv[1]) / 'download.part'\n"
        "while True:\n"
        "    with f.open('ab') as h: h.write(b'x')\n"
        "    time.sleep(0.05)\n"
    )
    result = provisioner.run_with_progress_watch(
        [sys.executable, "-c", script, str(tmp_path)],
        watch_dir=tmp_path,
        stall_seconds=5,
        max_seconds=0.8,
    )

    assert result.returncode == 124
    assert "ceiling" in result.stderr


def test_a_timed_out_local_query_is_a_failed_result_not_an_exception(config, mocker) -> None:
    import subprocess

    mocker.patch.object(
        provisioner.subprocess, "run", side_effect=subprocess.TimeoutExpired(cmd="arduino-cli", timeout=60)
    )

    result = provisioner.ArduinoAVRProvisioner()._run("arduino-cli", config, ["core", "list"])

    assert result.returncode == 124


# ---- pre-download checks ----


def test_stale_extraction_temp_is_removed_but_downloads_and_cores_are_kept(tmp_path) -> None:
    data = tmp_path / ".arduino15"
    (data / "tmp" / "package-1").mkdir(parents=True)
    (data / "tmp" / "package-1" / "avr-gcc.bin").write_bytes(b"x" * 5000)
    (data / "staging").mkdir()
    (data / "staging" / "avr-gcc.tar.bz2").write_bytes(b"y" * 100)
    (data / "packages").mkdir()
    (data / "packages" / "core.txt").write_bytes(b"z")

    reclaimed = provisioner._clean_stale_temp(tmp_path)

    assert reclaimed == 5000
    assert list((data / "tmp").iterdir()) == []
    assert (data / "staging" / "avr-gcc.tar.bz2").exists()  # completed-download cache kept
    assert (data / "packages" / "core.txt").exists()


def test_offline_defers_instead_of_attempting_a_download(config, mocker) -> None:
    mocker.patch.object(provisioner.socket, "create_connection", side_effect=OSError("no route to host"))

    with pytest.raises(ToolchainDeferredError, match="unreachable"):
        provisioner._prepare_for_download(config)


def test_low_disk_defers_instead_of_filling_the_card(config, mocker) -> None:
    low_disk = types.SimpleNamespace(total=16 * 10**9, used=15.95 * 10**9, free=50 * 10**6)
    mocker.patch.object(provisioner.shutil, "disk_usage", return_value=low_disk)

    with pytest.raises(ToolchainDeferredError, match="free"):
        provisioner._prepare_for_download(dataclasses.replace(config, min_free_disk_mb=600))


def test_download_limits_come_from_the_environment(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ARDUINO_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("ARDUINO_DOWNLOAD_STALL_SECONDS", "300")
    monkeypatch.setenv("ARDUINO_DOWNLOAD_MAX_SECONDS", "3600")
    monkeypatch.setenv("ARDUINO_MIN_FREE_DISK_MB", "900")

    config = ArduinoConfig.from_env()

    assert (config.download_stall_seconds, config.download_max_seconds, config.min_free_disk_mb) == (300, 3600, 900)


# ---- deployment worker ----


def _result(status: str) -> DagResult:
    return DagResult(outcomes=[TaskOutcome(name="bootstrap_environment", status=status)])


def test_worker_retries_with_back_off_until_the_dag_succeeds(mocker, monkeypatch) -> None:
    monkeypatch.setenv("DEPLOYMENT_RETRY_INITIAL_SECONDS", "30")
    monkeypatch.setenv("DEPLOYMENT_RETRY_MAX_SECONDS", "50")
    runs = mocker.patch.object(
        deployment,
        "run_deployment_dag_once",
        side_effect=[_result("failed"), _result("failed"), _result("failed"), _result("success")],
    )
    sleep = mocker.patch.object(deployment.time, "sleep")

    deployment._run_until_settled()

    assert runs.call_count == 4
    assert [c.args[0] for c in sleep.call_args_list] == [30, 50, 50]  # doubled, then capped


def test_run_deployment_dag_returns_immediately(mocker) -> None:
    release = threading.Event()
    mocker.patch.object(deployment, "_worker", None)
    mocker.patch.object(deployment, "_run_until_settled", side_effect=lambda: release.wait(5))

    deployment.run_deployment_dag()  # must not block on the (still running) worker

    try:
        assert deployment._worker is not None and deployment._worker.is_alive()
        deployment.run_deployment_dag()  # a second call while it's alive is a no-op
    finally:
        release.set()
        deployment._worker.join(5)
