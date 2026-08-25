"""Tests for jetstan_agent.uninstaller."""

from __future__ import annotations

import subprocess

import pytest

from jetstan_agent import uninstaller


def _ok(command: list[str]) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=command, returncode=0, stdout="", stderr="")


@pytest.fixture
def rig(tmp_path, mocker):
    mocker.patch.object(uninstaller, "ETC_DIR", tmp_path / "etc" / "jetstan")
    mocker.patch.object(uninstaller, "ENV_FILE", tmp_path / "etc" / "jetstan" / "agent.env")
    mocker.patch.object(uninstaller, "OPT_DIR", tmp_path / "opt" / "jetstan")
    mocker.patch.object(uninstaller, "STATE_DIR", tmp_path / "var" / "lib" / "jetstan")
    mocker.patch.object(uninstaller, "CACHE_DIR", tmp_path / "var" / "cache" / "jetstan")
    mocker.patch.object(uninstaller, "RUNTIME_DIR", tmp_path / "run" / "jetstan")
    mocker.patch.object(uninstaller, "UNIT_PATH", tmp_path / "systemd" / "jetstan-agent.service")
    (tmp_path / "systemd").mkdir()

    uninstaller.ETC_DIR.mkdir(parents=True)
    uninstaller.ENV_FILE.write_text("MQTT_HOST=example.com\n")
    uninstaller.OPT_DIR.mkdir(parents=True)
    uninstaller.UNIT_PATH.write_text("[Unit]\n")

    calls: list[list[str]] = []
    mocker.patch.object(
        uninstaller.subprocess,
        "run",
        side_effect=lambda command, **kwargs: (calls.append(command), _ok(command))[1],
    )
    return calls


def test_default_run_preserves_config_and_state(rig) -> None:
    result = uninstaller.main([])

    assert result == 0
    assert any(cmd[:2] == ["systemctl", "stop"] for cmd in rig)
    assert any(cmd[:2] == ["systemctl", "disable"] for cmd in rig)
    assert not uninstaller.UNIT_PATH.exists()
    assert uninstaller.ENV_FILE.exists()
    assert uninstaller.OPT_DIR.exists()
    assert not any(cmd[:1] == ["userdel"] for cmd in rig)


def test_purge_config_removes_etc_dir(rig) -> None:
    result = uninstaller.main(["--purge-config"])

    assert result == 0
    assert not uninstaller.ETC_DIR.exists()
    assert uninstaller.OPT_DIR.exists()


def test_purge_state_removes_opt_dir_and_account(rig) -> None:
    result = uninstaller.main(["--purge-state"])

    assert result == 0
    assert not uninstaller.OPT_DIR.exists()
    assert uninstaller.ETC_DIR.exists()
    assert any(cmd[:1] == ["userdel"] for cmd in rig)
    assert any(cmd[:1] == ["groupdel"] for cmd in rig)


def test_purge_both_removes_everything(rig) -> None:
    result = uninstaller.main(["--purge-config", "--purge-state"])

    assert result == 0
    assert not uninstaller.ETC_DIR.exists()
    assert not uninstaller.OPT_DIR.exists()


def test_uninstall_never_removes_docker(rig) -> None:
    """Requirement 15: Docker is shared host infrastructure jetstan-agent
    only ever provisions, never something it un-provisions - true under
    every flag combination, including --purge-state (which removes
    everything else this project owns the lifecycle of)."""
    for argv in ([], ["--purge-config"], ["--purge-state"], ["--purge-config", "--purge-state"]):
        rig.clear()
        result = uninstaller.main(argv)

        assert result == 0
        assert not any("docker" in " ".join(cmd).lower() for cmd in rig)
