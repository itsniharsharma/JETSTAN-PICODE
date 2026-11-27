"""The dashboard's per-tick SOC update must not log the model's normal
warm-up (InsufficientHistoryError, raised every tick until a full window
of samples exists) as an error with a traceback - that flooded the
container logs for the first ~minute after every start - while genuine
SOC failures must still be logged as errors."""

from __future__ import annotations

import logging

from software.gen_sample.simulator import SensorSimulator
from software.soc.exceptions import InferenceError, InsufficientHistoryError
from software.test import server


class _RaisingService:
    def __init__(self, exc: Exception) -> None:
        self._exc = exc

    def estimate_soc(self, *args, **kwargs):
        raise self._exc


def test_warm_up_is_not_logged_as_an_error(mocker, caplog) -> None:
    mocker.patch.object(
        server,
        "get_service",
        return_value=_RaisingService(InsufficientHistoryError("Only 5/64 valid samples accumulated so far")),
    )

    with caplog.at_level(logging.DEBUG, logger=server.logger.name):
        server._update_soc_prediction(SensorSimulator().sample())

    # Only this module's own records: background threads from other tests
    # (serial readers, the dashboard's sample loop) log into the same
    # capture, and are not what this test is about.
    own = [r for r in caplog.records if r.name == server.logger.name]
    assert not [r for r in own if r.levelno >= logging.WARNING]
    assert any("warming up" in r.getMessage() for r in own)


def test_real_soc_failure_is_still_logged_as_an_error(mocker, caplog) -> None:
    mocker.patch.object(server, "get_service", return_value=_RaisingService(InferenceError("bad output shape")))

    with caplog.at_level(logging.DEBUG, logger=server.logger.name):
        server._update_soc_prediction(SensorSimulator().sample())

    errors = [r for r in caplog.records if r.name == server.logger.name and r.levelno >= logging.ERROR]
    assert errors and errors[0].exc_info is not None
