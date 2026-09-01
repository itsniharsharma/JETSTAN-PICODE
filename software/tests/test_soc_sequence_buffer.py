"""Tests for software.soc.sequence_buffer - the new rolling 64x5 window."""

from __future__ import annotations

import pytest

from software.soc.exceptions import InsufficientHistoryError
from software.soc.sequence_buffer import SequenceBuffer
from software.soc.telemetry import TelemetrySample


def _sample(voltage=380.0, current=10.0, temp=25.0) -> TelemetrySample:
    return TelemetrySample(voltage_v=voltage, current_a=current, temperature_c=temp)


def test_is_ready_only_once_sequence_length_samples_pushed() -> None:
    buffer = SequenceBuffer(sequence_length=4)
    for i in range(3):
        assert buffer.is_ready is False
        buffer.push(_sample(), timestamp=float(i))
    buffer.push(_sample(), timestamp=3.0)
    assert buffer.is_ready is True


def test_as_sequence_raises_before_the_window_is_full() -> None:
    buffer = SequenceBuffer(sequence_length=64)
    buffer.push(_sample(), timestamp=0.0)

    with pytest.raises(InsufficientHistoryError, match=r"1/64"):
        buffer.as_sequence()


def test_row_feature_order_matches_the_authoritative_contract() -> None:
    """[Voltage_measured, Current_measured, Temperature_measured,
    current_abs, time_delta_s] - exact order, confirmed against
    config.FEATURE_NAMES, not just eyeballed here."""
    buffer = SequenceBuffer(sequence_length=1)
    buffer.push(_sample(voltage=380.0, current=-15.0, temp=26.5), timestamp=100.0)

    row = buffer.as_sequence()[0]

    assert row == [380.0, -15.0, 26.5, 15.0, 0.0]  # first sample: time_delta_s is 0.0


def test_time_delta_s_is_computed_from_the_previous_push() -> None:
    buffer = SequenceBuffer(sequence_length=2)
    buffer.push(_sample(), timestamp=100.0)
    buffer.push(_sample(), timestamp=101.5)

    rows = buffer.as_sequence()

    assert rows[0][4] == 0.0  # first-ever sample has nothing to diff against
    assert rows[1][4] == pytest.approx(1.5)


def test_time_delta_s_never_goes_negative_on_a_clock_anomaly() -> None:
    buffer = SequenceBuffer(sequence_length=2)
    buffer.push(_sample(), timestamp=100.0)
    buffer.push(_sample(), timestamp=90.0)  # clock went backwards

    rows = buffer.as_sequence()

    assert rows[1][4] == 0.0  # clamped, not negative


def test_window_slides_oldest_first_once_full() -> None:
    buffer = SequenceBuffer(sequence_length=3)
    for i in range(5):
        buffer.push(_sample(voltage=float(i)), timestamp=float(i))

    rows = buffer.as_sequence()

    # only the last 3 pushes (voltage=2,3,4) should remain, oldest first
    assert [row[0] for row in rows] == [2.0, 3.0, 4.0]


def test_reset_clears_the_window_and_the_timestamp_baseline() -> None:
    buffer = SequenceBuffer(sequence_length=2)
    buffer.push(_sample(), timestamp=100.0)
    buffer.push(_sample(), timestamp=101.0)
    assert buffer.is_ready is True

    buffer.reset()

    assert buffer.is_ready is False
    assert buffer.sample_count == 0
    buffer.push(_sample(), timestamp=500.0)
    assert buffer.sample_count == 1
    # a push right after reset must not compute a huge stale time_delta_s
    # against the pre-reset timestamp baseline
    buffer.push(_sample(), timestamp=501.0)
    assert buffer.as_sequence()[-1][4] == pytest.approx(1.0)


def test_construction_rejects_a_non_positive_sequence_length() -> None:
    with pytest.raises(ValueError):
        SequenceBuffer(sequence_length=0)
