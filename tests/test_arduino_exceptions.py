"""Tests for software.arduino_updates.exceptions."""

from __future__ import annotations

import pytest

from software.arduino_updates import exceptions


@pytest.mark.parametrize(
    "exception_cls",
    [
        exceptions.BoardNotFoundError,
        exceptions.AmbiguousBoardError,
        exceptions.ArduinoPermissionError,
        exceptions.FirmwareNotFoundError,
        exceptions.UnsupportedBoardError,
        exceptions.FlashTimeoutError,
        exceptions.FlashError,
        exceptions.VerificationError,
    ],
)
def test_every_specific_exception_is_an_arduino_update_error(exception_cls) -> None:
    assert issubclass(exception_cls, exceptions.ArduinoUpdateError)
    assert issubclass(exception_cls, RuntimeError)


def test_catching_base_class_catches_any_specific_failure() -> None:
    with pytest.raises(exceptions.ArduinoUpdateError):
        raise exceptions.FlashTimeoutError("timed out")
