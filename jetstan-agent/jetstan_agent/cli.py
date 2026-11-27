"""Command-line entrypoint for the ``jetstan-agent`` console script.

``run`` is the in-process foreground agent (what the systemd unit's
``ExecStart=`` invokes). ``status``/``start``/``stop``/``restart``/``logs``
are a separate concern: they operate on the *systemd service* from the
operator's side, delegating to ``service_cli``. Keeping these as distinct
subcommands avoids the ambiguity of "start" meaning two different things.
"""

from __future__ import annotations

import argparse
import logging
import sys
import threading
from typing import Callable

from jetstan_agent import docker_updater, service_cli
from jetstan_agent.agent import JetstanAgent
from jetstan_agent.config import ConfigError, MQTTConfig
from jetstan_agent.logger import configure_logging

logger = logging.getLogger(__name__)


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="jetstan-agent",
        description="Jetstan OTA agent for Linux-based vehicles.",
    )
    subparsers = parser.add_subparsers(dest="command")
    subparsers.add_parser("run", help="Run the agent in the foreground (used by systemd).")
    subparsers.add_parser("status", help="Show systemd service status.")
    subparsers.add_parser("start", help="Start the systemd service.")
    subparsers.add_parser("stop", help="Stop the systemd service.")
    subparsers.add_parser("restart", help="Restart the systemd service.")
    logs_parser = subparsers.add_parser("logs", help="Show/follow service logs via journalctl.")
    logs_parser.add_argument("-n", "--lines", type=int, default=100)
    logs_parser.add_argument(
        "--no-follow", action="store_true", help="Print recent logs and exit."
    )
    # Listed here for `--help` discoverability only - see main()'s own
    # comment for why actual "provision" invocations never reach this
    # parser's parse_args() at all.
    subparsers.add_parser(
        "provision",
        help="Register this device with cloud-logics and start the OTA agent "
        "(see `jetstan-agent provision --help`).",
    )
    parser.set_defaults(command="run")
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint. Returns a process exit code."""
    # "provision" has its own required flags (--batch/--division/...) and
    # forwards anything it doesn't recognize straight through to
    # installer.main() (see provision.py) - a second, independent
    # argparse.ArgumentParser, not something this module's own
    # build_parser() can express. Intercepted before parse_args() runs so
    # neither parser ever has to know about the other's flags.
    raw_argv = sys.argv[1:] if argv is None else argv
    if raw_argv[:1] == ["provision"]:
        from jetstan_agent import provision

        return provision.main(raw_argv[1:])

    args = build_parser().parse_args(argv)

    if args.command == "run":
        configure_logging()
        return _run()
    if args.command == "status":
        return service_cli.status()
    if args.command == "start":
        return service_cli.start()
    if args.command == "stop":
        return service_cli.stop()
    if args.command == "restart":
        return service_cli.restart()
    if args.command == "logs":
        return service_cli.logs(lines=args.lines, follow=not args.no_follow)

    return 1


def _run() -> int:
    try:
        config = MQTTConfig.from_env()
    except ConfigError as exc:
        logger.error("Configuration error: %s", exc)
        return 1

    # Neither may delay the MQTT loop: hardware provisioning (toolchain
    # downloads, compiling, flashing) can take minutes on a slow link, and
    # anything that holds up the OTA channel also blocks the one path that
    # could deliver a fix for it.
    _start_background("deployment-pipeline", _run_deployment_pipeline)
    _start_background("docker-reconcile", docker_updater.reconcile_on_startup)

    JetstanAgent(config=config).run()
    return 0


def _start_background(name: str, target: Callable[[], object]) -> None:
    """Run a best-effort startup step on a daemon thread. Never raises -
    a failure inside ``target`` is logged, not propagated."""

    def _guarded() -> None:
        try:
            target()
        except Exception:  # noqa: BLE001 - a startup step must never take the agent down
            logger.exception("Background startup step '%s' failed.", name)

    threading.Thread(target=_guarded, name=name, daemon=True).start()


def _run_deployment_pipeline() -> None:
    """Best-effort post-update deployment steps, run alongside the MQTT loop
    (on a background thread - see ``_run``), never ahead of it.

    Optional and self-contained, the same way ``software.handlers``
    custom MQTT commands are: if ``software.deployment`` isn't present,
    this is a no-op, and any failure inside it is already caught and
    logged by ``run_deployment_dag`` itself - the OTA agent must start
    regardless of what this pipeline does. Deliberately generic:
    ``jetstan_agent`` has no idea what's actually in the pipeline (today
    that's Arduino firmware; that's ``software/deployment/pipeline.py``'s
    business, not this file's).
    """
    try:
        from software.deployment import run_deployment_dag
    except ImportError:
        return
    run_deployment_dag()


if __name__ == "__main__":
    sys.exit(main())
