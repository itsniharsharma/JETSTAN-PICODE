"""``jetstan-cli publish`` - Phase 1 placeholder.

Will eventually wrap the release flow ``jetstan_deploy.py`` (a sibling
module in this same package) performs today - test gate, build, PyPI
upload, wait for propagation, MQTT OTA trigger - through
``cloud_logics.releases`` and ``cloud_logics.messaging``, once that
logic is ready to move off a release engineer's own machine.
``jetstan_deploy.py`` remains the canonical, working tool until then;
this module does not reimplement it.
"""

from __future__ import annotations


def run() -> None:
    raise NotImplementedError(
        "publish: not implemented yet - use `python -m jetstan_cli.jetstan_deploy` for now"
    )
