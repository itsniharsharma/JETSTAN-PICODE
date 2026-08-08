"""Command-line entrypoint for the ``jetstan`` console script.

Typer-based (Click underneath) rather than the hand-rolled argparse
this package used before - a real, standalone CLI with its own console
script warrants a framework built for exactly this (``--help``,
subcommand dispatch, option parsing) instead of reinventing it.

Top-level commands: ``--help`` (Typer's own), ``--version``, ``health``,
``deploy``, and ``release`` (see ``commands/deploy.py``,
``commands/release.py`` - both single flat commands, registered
directly, since neither has subcommands of its own). ``batch`` is a
sub-app (see ``commands/batch.py``) with its own
create/list/show/assign subcommands - Typer's ``add_typer`` groups them
under ``jetstan batch ...`` without this file needing to know anything
about batches itself.
``jetstan_cli/commands/{deployment,publish}.py`` remain documented
placeholders for future subcommands - deliberately not wired in here;
see their own docstrings for what each will eventually do, once the
Control Plane has the business logic to back them.
"""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

import httpx
import typer

from jetstan_cli.commands import batch, deploy, release
from jetstan_cli.config import ConfigError, get_api_base_url

app = typer.Typer(
    name="jetstan",
    help="Engineer-facing CLI for Jetstan fleet operations.",
    add_completion=False,
    no_args_is_help=True,
)
app.add_typer(batch.app, name="batch")
app.command("deploy")(deploy.deploy)
app.command("release")(release.release)

# A CLI health check should fail fast, not hang - this is a human
# waiting at a terminal, not a background retry loop.
_HEALTH_TIMEOUT_SECONDS = 5.0


def _package_version() -> str:
    try:
        return version("jetstan-cli")
    except PackageNotFoundError:
        # Only reachable running from an uninstalled source checkout -
        # `pip install -e .` (required to get the `jetstan` command at
        # all) always registers this metadata.
        return "unknown"


def _version_callback(show_version: bool) -> None:
    if show_version:
        typer.echo(_package_version())
        raise typer.Exit()


@app.callback()
def _main(
    show_version: bool = typer.Option(
        False,
        "--version",
        help="Show the installed jetstan-cli version and exit.",
        callback=_version_callback,
        is_eager=True,
    ),
) -> None:
    """Engineer-facing CLI for Jetstan fleet operations."""


@app.command()
def health() -> None:
    """Check whether the Control Plane is reachable."""
    try:
        base_url = get_api_base_url()
    except ConfigError as exc:
        typer.echo(f"jetstan: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    try:
        response = httpx.get(f"{base_url}/health", timeout=_HEALTH_TIMEOUT_SECONDS)
        healthy = response.status_code == 200
    except httpx.RequestError:
        healthy = False

    if healthy:
        typer.echo("✓ Control Plane Healthy")
        return

    typer.echo("✗ Control Plane Unreachable")
    raise typer.Exit(code=1)


def main() -> None:
    """Entry point for ``[project.scripts]`` and ``python -m jetstan_cli``.

    ``app()`` (Click's ``BaseCommand.main`` under the hood, standalone
    mode) already calls ``sys.exit()`` with the right code on every
    path - nothing here needs to re-raise or wrap that.
    """
    app()


if __name__ == "__main__":
    main()
