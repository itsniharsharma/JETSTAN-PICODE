"""Tests for jetstan_agent._atomic_write."""

from __future__ import annotations

from jetstan_agent._atomic_write import atomic_write


def test_atomic_write_creates_file_with_content(tmp_path) -> None:
    path = tmp_path / "file.txt"
    atomic_write(path, "hello")
    assert path.read_text() == "hello"


def test_atomic_write_creates_missing_parent_dirs(tmp_path) -> None:
    path = tmp_path / "does" / "not" / "exist" / "file.txt"
    atomic_write(path, "hello")
    assert path.read_text() == "hello"


def test_atomic_write_overwrites_existing_file(tmp_path) -> None:
    path = tmp_path / "file.txt"
    path.write_text("old")
    atomic_write(path, "new")
    assert path.read_text() == "new"


def test_atomic_write_leaves_no_tmp_file_behind(tmp_path) -> None:
    path = tmp_path / "file.txt"
    atomic_write(path, "hello")
    assert not (tmp_path / "file.txt.tmp").exists()
