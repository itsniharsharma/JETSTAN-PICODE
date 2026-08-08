"""Tests for jetstan_cli.commands.release - the `jetstan release` command.

`jetstan_deploy.main` is mocked at the module boundary - this file only
proves the CLI translates its options into the right argv and exits
with jetstan_deploy's own return code; every real release step is
already covered by test_jetstan_deploy.py.
"""

from __future__ import annotations

from typer.testing import CliRunner

from jetstan_cli.cli import app

runner = CliRunner()


def test_release_forwards_package_to_jetstan_deploy(mocker) -> None:
    main = mocker.patch("jetstan_cli.commands.release.jetstan_deploy.main", return_value=0)

    result = runner.invoke(app, ["release", "--package", "agent"])

    assert result.exit_code == 0
    main.assert_called_once_with(["--package", "agent", "--wait-seconds", "45"])


def test_release_forwards_all_flags(mocker) -> None:
    main = mocker.patch("jetstan_cli.commands.release.jetstan_deploy.main", return_value=0)

    runner.invoke(
        app,
        [
            "release",
            "--package",
            "cli",
            "--wait-seconds",
            "10",
            "--skip-tests",
            "--dry-run",
            "--yes",
        ],
    )

    main.assert_called_once_with(
        ["--package", "cli", "--wait-seconds", "10", "--skip-tests", "--dry-run", "--yes"]
    )


def test_release_exits_with_jetstan_deploys_own_return_code(mocker) -> None:
    mocker.patch("jetstan_cli.commands.release.jetstan_deploy.main", return_value=1)

    result = runner.invoke(app, ["release", "--package", "agent"])

    assert result.exit_code == 1


def test_release_rejects_an_unknown_package_before_calling_jetstan_deploy(mocker) -> None:
    main = mocker.patch("jetstan_cli.commands.release.jetstan_deploy.main")

    result = runner.invoke(app, ["release", "--package", "nonexistent"])

    assert result.exit_code == 1
    assert "must be one of" in result.output
    main.assert_not_called()


def test_release_requires_package_option() -> None:
    result = runner.invoke(app, ["release"])

    assert result.exit_code != 0


def test_help_lists_the_release_command() -> None:
    result = runner.invoke(app, ["--help"])

    assert result.exit_code == 0
    assert "release" in result.output
