"""Shared HTTP client plumbing for every ``jetstan`` subcommand that
talks to the Control Plane.

Factored out because ``batch`` and ``deploy`` (and, once wired up,
``publish``/``deployment`` - see their own docstrings) all need the
exact same three things: resolve the base URL, make the request, and
report failure the same way ``jetstan health`` already does. No
business logic lives here (see this package's own README) - only the
mechanics common to every thin HTTP client command.
"""

from __future__ import annotations

import httpx
import typer

from jetstan_cli.config import ConfigError, get_api_base_url

REQUEST_TIMEOUT_SECONDS = 10.0


def request(method: str, path: str, **kwargs) -> httpx.Response:
    """Make one Control Plane request.

    Exits the CLI (code 1) on a missing ``JETSTAN_API`` or an
    unreachable Control Plane - every command using this reports both
    failures identically.
    """
    try:
        base_url = get_api_base_url()
    except ConfigError as exc:
        typer.echo(f"jetstan: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    try:
        return httpx.request(method, f"{base_url}{path}", timeout=REQUEST_TIMEOUT_SECONDS, **kwargs)
    except httpx.RequestError as exc:
        typer.echo(f"jetstan: cannot reach the Control Plane ({exc}).", err=True)
        raise typer.Exit(code=1) from exc


def exit_on_error(response: httpx.Response) -> None:
    """Exit the CLI (code 1) with the API's own error detail if
    ``response`` wasn't successful; a no-op otherwise."""
    if response.is_success:
        return
    try:
        detail = response.json().get("detail", response.text)
    except ValueError:
        detail = response.text
    typer.echo(f"jetstan: {detail}", err=True)
    raise typer.Exit(code=1)
