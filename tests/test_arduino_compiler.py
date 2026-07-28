"""Tests for software.arduino_updates.compiler."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from software.arduino_updates.compiler import (
    SourceStateStore,
    _fingerprint_source,
    compile_sketch,
)
from software.arduino_updates.config import ArduinoConfig
from software.arduino_updates.exceptions import CompileError, FirmwareNotFoundError


def _config(tmp_path, **overrides) -> ArduinoConfig:
    values = dict(
        enabled=True,
        board="uno",
        port="auto",
        baud=115200,
        firmware_path=tmp_path / "state" / "firmware.hex",
        state_dir=tmp_path / "state",
        flash_retries=3,
        flash_timeout_seconds=60,
        verify_timeout_seconds=30,
        avrdude_path="avrdude",
        auto_compile=True,
        firmware_source=tmp_path / "sketch",
        arduino_cli_path="arduino-cli",
        compile_timeout_seconds=60,
    )
    values.update(overrides)
    return ArduinoConfig(**values)


def _write_sketch(sketch_dir: Path, content: bytes = b"void setup() {}\nvoid loop() {}\n") -> None:
    sketch_dir.mkdir(parents=True, exist_ok=True)
    (sketch_dir / "sketch.ino").write_bytes(content)


@pytest.fixture(autouse=True)
def _arduino_cli_on_path(mocker):
    mocker.patch(
        "software.arduino_updates.compiler.shutil.which", return_value="/usr/bin/arduino-cli"
    )


def _completed(returncode: int = 0, stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout="", stderr=stderr)


def test_compile_raises_when_source_missing(tmp_path) -> None:
    config = _config(tmp_path)  # firmware_source never created

    with pytest.raises(FirmwareNotFoundError):
        compile_sketch(config)


def test_fingerprint_source_is_deterministic_and_content_sensitive(tmp_path) -> None:
    sketch_a = tmp_path / "a"
    sketch_b = tmp_path / "b"
    _write_sketch(sketch_a, b"version one")
    _write_sketch(sketch_b, b"version one")

    assert _fingerprint_source(sketch_a) == _fingerprint_source(sketch_b)

    _write_sketch(sketch_b, b"version two")
    assert _fingerprint_source(sketch_a) != _fingerprint_source(sketch_b)


def test_compile_invokes_arduino_cli_and_writes_output(tmp_path, mocker) -> None:
    config = _config(tmp_path)
    _write_sketch(config.firmware_source)

    def fake_run(command, **kwargs):
        output_dir = Path(command[command.index("--output-dir") + 1])
        (output_dir / "sketch.ino.hex").write_bytes(b"compiled-bytes")
        return _completed(0)

    run = mocker.patch("software.arduino_updates.compiler.subprocess.run", side_effect=fake_run)

    result = compile_sketch(config)

    assert result.skipped is False
    assert result.hex_path == config.firmware_path
    assert config.firmware_path.read_bytes() == b"compiled-bytes"
    command = run.call_args.args[0]
    assert command[0] == "/usr/bin/arduino-cli"
    assert "--fqbn" in command and "arduino:avr:uno" in command


def test_compile_skips_when_source_unchanged_and_output_exists(tmp_path, mocker) -> None:
    config = _config(tmp_path)
    _write_sketch(config.firmware_source)
    config.firmware_path.parent.mkdir(parents=True, exist_ok=True)
    config.firmware_path.write_bytes(b"already-compiled")
    SourceStateStore(config.state_dir).write(_fingerprint_source(config.firmware_source))

    run = mocker.patch("software.arduino_updates.compiler.subprocess.run")

    result = compile_sketch(config)

    assert result.skipped is True
    run.assert_not_called()


def test_compile_recompiles_when_source_changed(tmp_path, mocker) -> None:
    config = _config(tmp_path)
    _write_sketch(config.firmware_source, b"old content")
    config.firmware_path.parent.mkdir(parents=True, exist_ok=True)
    config.firmware_path.write_bytes(b"old-compiled")
    SourceStateStore(config.state_dir).write(_fingerprint_source(config.firmware_source))

    _write_sketch(config.firmware_source, b"new content")

    def fake_run(command, **kwargs):
        output_dir = Path(command[command.index("--output-dir") + 1])
        (output_dir / "sketch.ino.hex").write_bytes(b"new-compiled")
        return _completed(0)

    mocker.patch("software.arduino_updates.compiler.subprocess.run", side_effect=fake_run)

    result = compile_sketch(config)

    assert result.skipped is False
    assert config.firmware_path.read_bytes() == b"new-compiled"


def test_compile_raises_compile_error_on_nonzero_exit(tmp_path, mocker) -> None:
    config = _config(tmp_path)
    _write_sketch(config.firmware_source)
    mocker.patch(
        "software.arduino_updates.compiler.subprocess.run",
        return_value=_completed(1, "sketch.ino:3:1: error: expected ';'"),
    )

    with pytest.raises(CompileError, match="expected"):
        compile_sketch(config)


def test_compile_raises_compile_error_on_timeout(tmp_path, mocker) -> None:
    config = _config(tmp_path)
    _write_sketch(config.firmware_source)
    mocker.patch(
        "software.arduino_updates.compiler.subprocess.run",
        side_effect=subprocess.TimeoutExpired(cmd="arduino-cli", timeout=60),
    )

    with pytest.raises(CompileError, match="did not finish"):
        compile_sketch(config)


def test_compile_raises_when_arduino_cli_missing(tmp_path, mocker) -> None:
    config = _config(tmp_path)
    _write_sketch(config.firmware_source)
    mocker.patch("software.arduino_updates.compiler.shutil.which", return_value=None)

    with pytest.raises(CompileError, match="arduino-cli not found"):
        compile_sketch(config)


def test_compile_uses_exact_expected_filename_when_extra_hex_files_present(
    tmp_path, mocker
) -> None:
    """Proves output selection matches ``<sketch-name>.ino.hex`` exactly,
    rather than grabbing whichever ``*.hex`` happens to sort first -
    important once a board profile's build can emit more than one .hex
    (e.g. a separate bootloader image)."""
    config = _config(tmp_path)
    _write_sketch(config.firmware_source)

    def fake_run(command, **kwargs):
        output_dir = Path(command[command.index("--output-dir") + 1])
        (output_dir / "sketch.ino.hex").write_bytes(b"correct-bytes")
        (output_dir / "aaa_bootloader.hex").write_bytes(b"wrong-bytes")
        return _completed(0)

    mocker.patch("software.arduino_updates.compiler.subprocess.run", side_effect=fake_run)

    result = compile_sketch(config)

    assert result.hex_path.read_bytes() == b"correct-bytes"


def test_compile_raises_when_no_hex_produced(tmp_path, mocker) -> None:
    config = _config(tmp_path)
    _write_sketch(config.firmware_source)
    mocker.patch(
        "software.arduino_updates.compiler.subprocess.run", return_value=_completed(0)
    )

    with pytest.raises(CompileError, match="was not found"):
        compile_sketch(config)


def test_source_state_store_round_trips(tmp_path) -> None:
    store = SourceStateStore(tmp_path / "state")
    assert store.read() is None

    store.write("abc123")
    assert store.read() == "abc123"
