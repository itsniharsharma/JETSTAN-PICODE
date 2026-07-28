"""Tests for software.arduino_updates.discovery."""

from __future__ import annotations

import pytest

from software.arduino_updates import discovery
from software.arduino_updates.exceptions import (
    AmbiguousBoardError,
    ArduinoPermissionError,
    BoardNotFoundError,
)


def test_list_candidate_ports_merges_and_sorts_both_globs(mocker) -> None:
    def fake_glob(pattern):
        if pattern == "/dev/ttyUSB*":
            return ["/dev/ttyUSB1", "/dev/ttyUSB0"]
        if pattern == "/dev/ttyACM*":
            return ["/dev/ttyACM0"]
        return []

    mocker.patch("software.arduino_updates.discovery.glob.glob", side_effect=fake_glob)

    assert discovery.list_candidate_ports() == ["/dev/ttyACM0", "/dev/ttyUSB0", "/dev/ttyUSB1"]


def test_resolve_port_uses_explicit_port_without_scanning(mocker) -> None:
    glob_spy = mocker.patch("software.arduino_updates.discovery.glob.glob")
    mocker.patch("software.arduino_updates.discovery.os.path.exists", return_value=True)
    mocker.patch("software.arduino_updates.discovery.os.access", return_value=True)

    assert discovery.resolve_port("/dev/ttyACM3") == "/dev/ttyACM3"
    glob_spy.assert_not_called()


def test_resolve_port_explicit_but_missing_raises_board_not_found(mocker) -> None:
    mocker.patch("software.arduino_updates.discovery.os.path.exists", return_value=False)

    with pytest.raises(BoardNotFoundError):
        discovery.resolve_port("/dev/ttyACM9")


def test_resolve_port_explicit_but_unreadable_raises_permission_error(mocker) -> None:
    mocker.patch("software.arduino_updates.discovery.os.path.exists", return_value=True)
    mocker.patch("software.arduino_updates.discovery.os.access", return_value=False)

    with pytest.raises(ArduinoPermissionError):
        discovery.resolve_port("/dev/ttyACM0")


def test_resolve_port_auto_with_no_candidates_raises(mocker) -> None:
    mocker.patch("software.arduino_updates.discovery.list_candidate_ports", return_value=[])

    with pytest.raises(BoardNotFoundError):
        discovery.resolve_port("auto")


def test_resolve_port_auto_with_multiple_candidates_raises_ambiguous(mocker) -> None:
    mocker.patch(
        "software.arduino_updates.discovery.list_candidate_ports",
        return_value=["/dev/ttyACM0", "/dev/ttyUSB0"],
    )

    with pytest.raises(AmbiguousBoardError):
        discovery.resolve_port("auto")


def test_resolve_port_auto_with_single_candidate_selects_it(mocker) -> None:
    mocker.patch(
        "software.arduino_updates.discovery.list_candidate_ports",
        return_value=["/dev/ttyACM0"],
    )
    mocker.patch("software.arduino_updates.discovery.os.path.exists", return_value=True)
    mocker.patch("software.arduino_updates.discovery.os.access", return_value=True)

    assert discovery.resolve_port("auto") == "/dev/ttyACM0"
