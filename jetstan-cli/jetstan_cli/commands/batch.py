"""``jetstan batch`` - manufacturing batch management.

Thin HTTP client only, matching this package's own README ("no business
logic, no deployment logic, no database logic"): every command here does
argument parsing, one HTTP call to cloud-logics, and result formatting.
cloud-logics owns every actual rule - a batch must exist before a device
can be assigned to it, a device must exist, what counts as a no-op
reassignment, and so on (see ``cloud_logics/batch_assignments/service.py``
and ``cloud_logics/deployment_groups/repository.py``). This module never
decides any of that - it only reports what the API said.
"""

from __future__ import annotations

import httpx
import typer

from jetstan_cli.config import ConfigError, get_api_base_url

app = typer.Typer(help="Manage manufacturing batches.", no_args_is_help=True)

_REQUEST_TIMEOUT_SECONDS = 10.0


def _base_url() -> str:
    try:
        return get_api_base_url()
    except ConfigError as exc:
        typer.echo(f"jetstan: {exc}", err=True)
        raise typer.Exit(code=1) from exc


def _request(method: str, path: str, **kwargs) -> httpx.Response:
    """One place every command below routes through - a network failure
    (unreachable Control Plane, timeout) reports the same way `jetstan
    health` already does, rather than each command handling it separately.
    """
    try:
        return httpx.request(method, f"{_base_url()}{path}", timeout=_REQUEST_TIMEOUT_SECONDS, **kwargs)
    except httpx.RequestError as exc:
        typer.echo(f"jetstan: cannot reach the Control Plane ({exc}).", err=True)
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


@app.command("create")
def create_batch(
    batch_id: str = typer.Argument(..., help="Batch id, e.g. MFG-20260807-L01."),
) -> None:
    """Create a new manufacturing batch."""
    response = _request("POST", "/batches", json={"batch_id": batch_id})
    _exit_on_error(response)
    typer.echo(f"Created batch '{response.json()['batch_id']}'.")


@app.command("list")
def list_batches() -> None:
    """List every manufacturing batch."""
    response = _request("GET", "/batches")
    _exit_on_error(response)
    batches = response.json()
    if not batches:
        typer.echo("No batches yet.")
        return
    for batch in batches:
        typer.echo(f"{batch['batch_id']}\tcreated {batch['created_at']}")


@app.command("show")
def show_batch(batch_id: str = typer.Argument(..., help="Batch id to show.")) -> None:
    """Show one manufacturing batch's details."""
    response = _request("GET", f"/batches/{batch_id}")
    _exit_on_error(response)
    batch = response.json()
    typer.echo(f"Batch:   {batch['batch_id']}")
    typer.echo(f"Created: {batch['created_at']}")


@app.command("assign")
def assign_device(
    device: str = typer.Option(..., "--device", help="Device serial number."),
    to: str = typer.Option(..., "--to", help="Batch id to assign the device to."),
) -> None:
    """Assign a device's current batch to a different batch.

    The device's manufacturing batch (where it was originally
    provisioned) never changes - only its current batch does, and the
    move is recorded in cloud-logics's assignment history either way.
    """
    response = _request(
        "POST", "/batches/assign", json={"device_serial_number": device, "to_batch_id": to}
    )
    _exit_on_error(response)
    body = response.json()
    if not body["changed"]:
        typer.echo(f"Device '{device}' is already in batch '{to}'.")
        return
    typer.echo(f"Device '{device}' reassigned: {body['from_batch_id']} -> {body['to_batch_id']}.")
