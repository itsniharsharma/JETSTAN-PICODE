"""``jetstan deploy`` - trigger a software deployment.

Thin HTTP client only (see this package's own README: "no business
logic, no deployment logic, no database logic"). Every actual rule -
release validation, device selection, MQTT publish - lives entirely in
cloud-logics (see ``cloud_logics/deployment_engine/``). This file
parses arguments, makes one HTTP call, and prints whatever the API
said - it makes zero deployment decisions of its own.

v1 scope: one action, one command, no history to list or show (see
``deployment_engine/service.py``'s own docstring on why there is no
deployment log). Registered as a single top-level command
(``app.command("deploy")`` in ``cli.py``), not a Typer sub-app: with no
subcommands, the sub-app/``invoke_without_command`` machinery a
multi-command group like ``batch`` needs would only be unused
complexity here.
"""

from __future__ import annotations

import typer

from jetstan_cli.api_client import exit_on_error, request

# The only two artifact types cloud-logics' POST /deploy currently
# understands (see cloud_logics/api/deploy.py's own
# `Literal["pypi", "docker"]`) - kept here as a tuple, not an Enum, to
# match this file's existing minimal style (no other option here uses
# one either).
_ARTIFACT_TYPES = ("pypi", "docker")


def deploy(
    release: str = typer.Option(..., "--release", help="Release version to deploy, e.g. 2.5.0."),
    artifact: str = typer.Option(
        "pypi",
        "--artifact",
        help="Artifact type to deploy: 'pypi' (default, existing production path) or 'docker'.",
    ),
    batch: str = typer.Option(None, "--batch", help="Target devices currently in this batch."),
    division: str = typer.Option(None, "--division", help="Target devices in this division."),
    subdivision: str = typer.Option(
        None, "--subdivision", help="Target devices in this subdivision."
    ),
    model: str = typer.Option(None, "--model", help="Target devices of this model."),
    mfg_after: str = typer.Option(
        None,
        "--mfg-after",
        help="Target devices manufactured on or after this date (YYYY-MM-DD).",
    ),
) -> None:
    """Deploy a release to devices matching the given filters (composable with AND)."""
    if artifact not in _ARTIFACT_TYPES:
        typer.echo(
            f"jetstan: --artifact must be one of {_ARTIFACT_TYPES}, got '{artifact}'.", err=True
        )
        raise typer.Exit(code=1)

    response = request(
        "POST",
        "/deploy",
        json={
            "release": release,
            # Same key cloud-logics' DeployRequest declares
            # (`artifact_type`, defaulting to "pypi" there too) - the
            # CLI flag is named `--artifact` for brevity, the wire field
            # keeps the API's own, more explicit name.
            "artifact_type": artifact,
            "batch": batch,
            "division": division,
            "subdivision": subdivision,
            "model": model,
            "mfg_after": mfg_after,
        },
    )
    exit_on_error(response)
    body = response.json()
    if not body["published"]:
        typer.echo(
            f"jetstan: {body['matched_device_count']} device(s) matched, but the MQTT "
            f"publish failed.",
            err=True,
        )
        raise typer.Exit(code=1)

    typer.echo(f"Deployed {body['release']} to {body['matched_device_count']} device(s).")
