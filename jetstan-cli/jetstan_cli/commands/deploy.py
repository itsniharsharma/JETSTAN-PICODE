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

import httpx
import typer

from jetstan_cli.config import ConfigError, get_api_base_url

_REQUEST_TIMEOUT_SECONDS = 10.0


def _base_url() -> str:
    try:
        return get_api_base_url()
    except ConfigError as exc:
        typer.echo(f"jetstan: {exc}", err=True)
        raise typer.Exit(code=1) from exc


def _exit_on_error(response: httpx.Response) -> None:
    if response.is_success:
        return
    try:
        detail = response.json().get("detail", response.text)
    except ValueError:
        detail = response.text
    typer.echo(f"jetstan: {detail}", err=True)
    raise typer.Exit(code=1)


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
    try:
        response = httpx.post(
            f"{_base_url()}/deploy",
            json={
                "release": release,
                "batch": batch,
                "division": division,
                "subdivision": subdivision,
                "model": model,
                "mfg_after": mfg_after,
            },
            timeout=_REQUEST_TIMEOUT_SECONDS,
        )
    except httpx.RequestError as exc:
        typer.echo(f"jetstan: cannot reach the Control Plane ({exc}).", err=True)
        raise typer.Exit(code=1) from exc

    _exit_on_error(response)
    body = response.json()
    if not body["published"]:
        typer.echo(
            f"jetstan: {body['matched_device_count']} device(s) matched, but the MQTT "
            f"publish failed.",
            err=True,
        )
        raise typer.Exit(code=1)

    typer.echo(f"Deployed {body['release']} to {body['matched_device_count']} device(s).")
