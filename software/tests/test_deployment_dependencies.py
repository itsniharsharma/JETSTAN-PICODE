"""Tests for software.deployment.dependencies."""

from __future__ import annotations

import subprocess
import tomllib
from pathlib import Path

import pytest

from software.deployment.dependencies import (
    PYSERIAL_REQUIREMENT,
    DependencyInstallError,
    ensure_pyserial_installed,
)


def test_pyserial_pin_matches_pyprojects_declared_arduino_extra() -> None:
    """pyproject.toml is the authoritative source for this version pin
    (see its own [project.optional-dependencies] comment) - this test is
    what actually keeps this module's runtime-install constant and that
    declaration from silently drifting apart."""
    pyproject_path = Path(__file__).resolve().parent.parent / "pyproject.toml"
    data = tomllib.loads(pyproject_path.read_text())

    arduino_extra = data["project"]["optional-dependencies"]["arduino"]

    assert PYSERIAL_REQUIREMENT in arduino_extra


def _completed(returncode: int = 0, stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout="", stderr=stderr)


def test_no_op_and_no_subprocess_when_already_importable(mocker) -> None:
    mocker.patch(
        "software.deployment.dependencies._is_importable", return_value=True
    )
    run = mocker.patch("software.deployment.dependencies.subprocess.run")

    ensure_pyserial_installed()

    run.assert_not_called()


def test_installs_via_pip_when_missing(mocker) -> None:
    mocker.patch(
        "software.deployment.dependencies._is_importable", side_effect=[False, True]
    )
    run = mocker.patch(
        "software.deployment.dependencies.subprocess.run", return_value=_completed(0)
    )

    ensure_pyserial_installed()

    run.assert_called_once()
    command = run.call_args.args[0]
    assert command[-1] == PYSERIAL_REQUIREMENT
    assert "install" in command


def test_raises_when_pip_install_fails(mocker) -> None:
    mocker.patch("software.deployment.dependencies._is_importable", return_value=False)
    mocker.patch(
        "software.deployment.dependencies.subprocess.run",
        return_value=_completed(1, "network unreachable"),
    )

    with pytest.raises(DependencyInstallError, match="network unreachable"):
        ensure_pyserial_installed()


def test_raises_when_pip_times_out(mocker) -> None:
    mocker.patch("software.deployment.dependencies._is_importable", return_value=False)
    mocker.patch(
        "software.deployment.dependencies.subprocess.run",
        side_effect=subprocess.TimeoutExpired(cmd="pip", timeout=120),
    )

    with pytest.raises(DependencyInstallError, match="did not finish"):
        ensure_pyserial_installed()


def test_raises_when_pip_succeeds_but_still_not_importable(mocker) -> None:
    mocker.patch(
        "software.deployment.dependencies._is_importable", side_effect=[False, False]
    )
    mocker.patch(
        "software.deployment.dependencies.subprocess.run", return_value=_completed(0)
    )

    with pytest.raises(DependencyInstallError, match="still not importable"):
        ensure_pyserial_installed()
