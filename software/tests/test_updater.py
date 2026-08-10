"""Tests for software.updater."""

import subprocess

from software import updater


def _completed(returncode: int = 0, stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout="", stderr=stderr)


def test_apply_update_skips_when_version_matches(mocker) -> None:
    mocker.patch("software.updater.current_version", return_value="0.0.1")
    run = mocker.patch("software.updater.subprocess.run")

    result = updater.apply_update("0.0.1")

    assert result is False
    run.assert_not_called()


def test_apply_update_runs_pip_install_for_pinned_version(mocker) -> None:
    mocker.patch("software.updater.current_version", return_value="0.0.1")
    run = mocker.patch("software.updater.subprocess.run", return_value=_completed(0))

    result = updater.apply_update("0.0.2")

    assert result is True
    command = run.call_args.args[0]
    assert command[-1] == "jetstan_ev_software==0.0.2"
    assert "install" in command
    assert "--upgrade" in command
    # A software push must only ever change jetstan_ev_software's own
    # code - never silently re-resolve numpy/onnxruntime/fastapi.
    assert "--no-deps" in command


def test_apply_update_without_version_uses_unpinned_install(mocker) -> None:
    mocker.patch("software.updater.current_version", return_value="0.0.1")
    run = mocker.patch("software.updater.subprocess.run", return_value=_completed(0))

    result = updater.apply_update(None)

    assert result is True
    assert run.call_args.args[0][-1] == "jetstan_ev_software"


def test_apply_update_returns_false_when_pip_fails(mocker) -> None:
    mocker.patch("software.updater.current_version", return_value="0.0.1")
    mocker.patch(
        "software.updater.subprocess.run",
        return_value=_completed(1, "version not found"),
    )

    assert updater.apply_update("9.9.9") is False


def test_apply_update_treats_timeout_as_failure(mocker) -> None:
    mocker.patch("software.updater.current_version", return_value="0.0.1")
    mocker.patch(
        "software.updater.subprocess.run",
        side_effect=subprocess.TimeoutExpired(cmd="pip", timeout=300),
    )

    assert updater.apply_update("0.0.2") is False


def test_current_version_returns_none_when_not_installed(mocker) -> None:
    from importlib.metadata import PackageNotFoundError

    mocker.patch("software.updater.version", side_effect=PackageNotFoundError())

    assert updater.current_version() is None
