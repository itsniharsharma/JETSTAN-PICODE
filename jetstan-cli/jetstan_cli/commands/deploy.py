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


def deploy(
    release: str = typer.Option(..., "--release", help="Release version to deploy, e.g. 2.5.0."),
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
    response = request(
        "POST",
        "/deploy",
        json={
            "release": release,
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
