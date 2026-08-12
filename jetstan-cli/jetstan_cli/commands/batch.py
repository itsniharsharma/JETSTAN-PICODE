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

import typer

from jetstan_cli.api_client import exit_on_error, request

app = typer.Typer(help="Manage manufacturing batches.", no_args_is_help=True)


@app.command("create")
def create_batch(
    batch_id: str = typer.Argument(..., help="Batch id, e.g. MFG-20260807-L01."),
) -> None:
    """Create a new manufacturing batch."""
    response = request("POST", "/batches", json={"batch_id": batch_id})
    exit_on_error(response)
    typer.echo(f"Created batch '{response.json()['batch_id']}'.")


@app.command("list")
def list_batches() -> None:
    """List every manufacturing batch."""
    response = request("GET", "/batches")
    exit_on_error(response)
    batches = response.json()
    if not batches:
        typer.echo("No batches yet.")
        return
    for batch in batches:
        typer.echo(f"{batch['batch_id']}\tcreated {batch['created_at']}")


@app.command("show")
def show_batch(batch_id: str = typer.Argument(..., help="Batch id to show.")) -> None:
    """Show one manufacturing batch's details."""
    response = request("GET", f"/batches/{batch_id}")
    exit_on_error(response)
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
    response = request(
        "POST", "/batches/assign", json={"device_serial_number": device, "to_batch_id": to}
    )
    exit_on_error(response)
    body = response.json()
    if not body["changed"]:
        typer.echo(f"Device '{device}' is already in batch '{to}'.")
        return
    typer.echo(f"Device '{device}' reassigned: {body['from_batch_id']} -> {body['to_batch_id']}.")
