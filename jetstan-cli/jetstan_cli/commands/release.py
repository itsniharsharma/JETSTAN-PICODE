"""``jetstan release`` - build and publish a Jetstan package to PyPI.

Thin wrapper around ``jetstan_deploy.py``'s own ``main()`` - every real
step (test gate, build, identity verification, upload, OTA trigger)
lives there; this file only translates Typer options into that module's
own argv shape and exits with its return code, so the release tool is
reachable from the same ``jetstan`` command surface as everything else
without duplicating any of its logic.

Registered as a single flat command (``app.command("release")`` in
``cli.py``), matching ``deploy``'s own shape: one action, no
subcommands, no sub-app machinery needed.
"""

from __future__ import annotations

import typer

from jetstan_cli import jetstan_deploy

_PACKAGE_CHOICES = sorted(jetstan_deploy.PACKAGES)


def release(
    package: str = typer.Option(
        ...,
        "--package",
        help=f"Which package to release: {' or '.join(_PACKAGE_CHOICES)}.",
    ),
    wait_seconds: int = typer.Option(
        jetstan_deploy.DEFAULT_WAIT_SECONDS,
        "--wait-seconds",
        help="Seconds to wait after upload before triggering the OTA pull (agent only).",
    ),
    skip_tests: bool = typer.Option(False, "--skip-tests", help="Skip the test suite before building."),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Build (and test) only - do not upload or publish."
    ),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip the confirmation prompt."),
) -> None:
    """Build, test, and publish jetstan-agent or jetstan-cli to PyPI."""
    if package not in jetstan_deploy.PACKAGES:
        typer.echo(
            f"jetstan: --package must be one of: {', '.join(_PACKAGE_CHOICES)}", err=True
        )
        raise typer.Exit(code=1)

    argv = ["--package", package, "--wait-seconds", str(wait_seconds)]
    if skip_tests:
        argv.append("--skip-tests")
    if dry_run:
        argv.append("--dry-run")
    if yes:
        argv.append("--yes")

    raise typer.Exit(code=jetstan_deploy.main(argv))
