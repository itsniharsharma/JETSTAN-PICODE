"""Tests for software.arduino_updates.firmware."""

from __future__ import annotations

import hashlib

import pytest

from software.arduino_updates.exceptions import FirmwareNotFoundError
from software.arduino_updates.firmware import Firmware, FirmwareStateStore


def test_load_raises_when_file_missing(tmp_path) -> None:
    with pytest.raises(FirmwareNotFoundError):
        Firmware.load(tmp_path / "nope.hex")


def test_load_computes_sha256_fingerprint(tmp_path) -> None:
    firmware_path = tmp_path / "firmware.hex"
    firmware_path.write_bytes(b"deadbeef")

    firmware = Firmware.load(firmware_path)

    assert firmware.fingerprint == hashlib.sha256(b"deadbeef").hexdigest()
    assert firmware.path == firmware_path


def test_different_content_produces_different_fingerprint(tmp_path) -> None:
    path_a = tmp_path / "a.hex"
    path_b = tmp_path / "b.hex"
    path_a.write_bytes(b"version-one")
    path_b.write_bytes(b"version-two")

    assert Firmware.load(path_a).fingerprint != Firmware.load(path_b).fingerprint


def test_state_store_read_returns_none_when_no_state_file(tmp_path) -> None:
    store = FirmwareStateStore(tmp_path)
    assert store.read() is None


def test_state_store_write_then_read_round_trips(tmp_path) -> None:
    store = FirmwareStateStore(tmp_path)
    store.write("abc123")

    assert store.read() == "abc123"


def test_state_store_write_creates_missing_state_dir(tmp_path) -> None:
    nested = tmp_path / "does" / "not" / "exist"
    store = FirmwareStateStore(nested)

    store.write("abc123")

    assert store.read() == "abc123"


def test_needs_flash_true_when_no_prior_state(tmp_path) -> None:
    firmware_path = tmp_path / "firmware.hex"
    firmware_path.write_bytes(b"content")
    firmware = Firmware.load(firmware_path)
    store = FirmwareStateStore(tmp_path / "state")

    assert store.needs_flash(firmware) is True


def test_needs_flash_false_when_fingerprint_matches(tmp_path) -> None:
    firmware_path = tmp_path / "firmware.hex"
    firmware_path.write_bytes(b"content")
    firmware = Firmware.load(firmware_path)
    store = FirmwareStateStore(tmp_path / "state")
    store.write(firmware.fingerprint)

    assert store.needs_flash(firmware) is False


def test_needs_flash_true_when_firmware_changed(tmp_path) -> None:
    firmware_path = tmp_path / "firmware.hex"
    firmware_path.write_bytes(b"content-v1")
    store = FirmwareStateStore(tmp_path / "state")
    store.write(Firmware.load(firmware_path).fingerprint)

    firmware_path.write_bytes(b"content-v2")
    new_firmware = Firmware.load(firmware_path)

    assert store.needs_flash(new_firmware) is True
