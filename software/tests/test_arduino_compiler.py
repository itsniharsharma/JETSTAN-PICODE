"""Tests for software.arduino_updates.compiler."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from software.arduino_updates.compiler import (
    SourceStateStore,
    build_subprocess_env,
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
        flash_retry_delay_seconds=0,
        flash_timeout_seconds=60,
        verify_timeout_seconds=30,
        avrdude_path="avrdude",
        auto_compile=True,
        firmware_source=tmp_path / "sketch",
        arduino_cli_path="arduino-cli",
        arduino_cli_config_file=tmp_path / "state" / "arduino-cli" / "arduino-cli.yaml",
        compile_timeout_seconds=60,
        core_version=None,
        cli_min_version=None,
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
    # Explicit --config-file, never $HOME-derived - see ArduinoConfig's
    # docstring for why (the jetstan service account has no home dir).
    assert "--config-file" in command
    config_file_index = command.index("--config-file") + 1
    assert command[config_file_index] == str(config.arduino_cli_config_file)


def test_compile_pins_home_env_var_for_arduino_clis_own_build_cache(tmp_path, mocker) -> None:
    """Regression test: --config-file alone isn't enough - arduino-cli
    separately resolves a build-cache directory straight from $HOME,
    independent of --config-file, and fails with
    'mkdir /home/jetstan: permission denied' if $HOME isn't writable."""
    config = _config(tmp_path)
    _write_sketch(config.firmware_source)

    def fake_run(command, **kwargs):
        output_dir = Path(command[command.index("--output-dir") + 1])
        (output_dir / "sketch.ino.hex").write_bytes(b"compiled-bytes")
        return _completed(0)

    run = mocker.patch("software.arduino_updates.compiler.subprocess.run", side_effect=fake_run)

    compile_sketch(config)

    env = run.call_args.kwargs["env"]
    assert env["HOME"] == str(config.arduino_cli_config_file.parent)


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


def test_compile_error_summarizes_multiline_stderr_to_first_line(tmp_path, mocker) -> None:
    """The DAG's own per-task log line must stay short (see dag.py) - the
    exception message is a one-line summary, not the whole compiler
    output verbatim."""
    config = _config(tmp_path)
    _write_sketch(config.firmware_source)
    multiline_stderr = (
        "motor_test.ino: In function 'void handleTestCommand(const char*)':\n"
        "motor_test.ino:210:3: error: 'strtol' was not declared in this scope\n"
        "   (many more lines of compiler context would normally follow)\n"
    )
    mocker.patch(
        "software.arduino_updates.compiler.subprocess.run",
        return_value=_completed(1, multiline_stderr),
    )

    with pytest.raises(CompileError) as exc_info:
        compile_sketch(config)

    message = str(exc_info.value)
    assert "strtol" in message
    assert "many more lines" not in message  # only the first line, not the whole blob


def test_compile_logs_full_stderr_separately_from_the_summary(tmp_path, mocker, caplog) -> None:
    """Per your own requirement: the full detailed compiler output must
    still be available in the log, even though the exception/DAG summary
    is deliberately short."""
    import logging

    config = _config(tmp_path)
    _write_sketch(config.firmware_source)
    multiline_stderr = "line one: error: bad\nline two: note: context\nline three: note: more context\n"
    mocker.patch(
        "software.arduino_updates.compiler.subprocess.run",
        return_value=_completed(1, multiline_stderr),
    )

    with caplog.at_level(logging.ERROR):
        with pytest.raises(CompileError):
            compile_sketch(config)

    assert "line two: note: context" in caplog.text
    assert "line three: note: more context" in caplog.text


def test_compile_logs_resolved_configuration(tmp_path, mocker, caplog) -> None:
    """Part of the diagnostic-visibility requirement: board/port/paths
    must be visible in the log without needing to guess at runtime state -
    and none of these are credentials (MQTT auth is a separate config
    class), so logging them in full is safe."""
    import logging

    config = _config(tmp_path)
    _write_sketch(config.firmware_source)
    mocker.patch(
        "software.arduino_updates.compiler.subprocess.run",
        side_effect=lambda command, **kwargs: (
            (Path(command[command.index("--output-dir") + 1]) / "sketch.ino.hex").write_bytes(b"x"),
            _completed(0),
        )[-1],
    )

    with caplog.at_level(logging.INFO):
        compile_sketch(config)

    assert "board=uno" in caplog.text
    assert str(config.firmware_source) in caplog.text
    assert "Resolved arduino-cli executable: /usr/bin/arduino-cli" in caplog.text


def test_compile_raises_when_no_hex_produced(tmp_path, mocker) -> None:
    config = _config(tmp_path)
    _write_sketch(config.firmware_source)
    mocker.patch(
        "software.arduino_updates.compiler.subprocess.run", return_value=_completed(0)
    )

    with pytest.raises(CompileError, match="was not found"):
        compile_sketch(config)


def testbuild_subprocess_env_overrides_home_but_keeps_rest_of_environment(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setenv("HOME", "/home/jetstan")
    config = _config(tmp_path)

    env = build_subprocess_env(config)

    home = config.arduino_cli_config_file.parent
    assert env["HOME"] == str(home)
    # Both $HOME-direct and XDG-base-directory-style internal lookups are
    # pinned - arduino-cli (a Go binary) uses either depending on the
    # internal code path, and only one of them showed up in production.
    assert env["XDG_CACHE_HOME"] == str(home / ".cache")
    assert env["XDG_CONFIG_HOME"] == str(home / ".config")
    assert env["PATH"] == "/usr/bin:/bin"  # rest of the environment is untouched


def test_source_state_store_round_trips(tmp_path) -> None:
    store = SourceStateStore(tmp_path / "state")
    assert store.read() is None

    store.write("abc123")
    assert store.read() == "abc123"
