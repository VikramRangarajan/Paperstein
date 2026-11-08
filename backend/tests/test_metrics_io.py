"""Tests for the shared, pure metrics/log helpers in :mod:`app.pipeline.metrics_io`.

These exercise the single validator both worker pools share directly, including
the error branches: a missing file, non-JSON, a non-object, a non-numeric value,
and a boolean (rejected), plus the log-tail convenience returning ``None`` when
the file cannot be read (a directory stands in for an unreadable path).
"""

from pathlib import Path

import pytest

from app.pipeline.metrics_io import log_tail, read_metrics


def test_read_metrics_parses_numbers(tmp_path: Path) -> None:
    path = tmp_path / "m.json"
    path.write_text('{"a": 1, "b": 2.5}', encoding="utf-8")
    assert read_metrics(path) == {"a": 1.0, "b": 2.5}


def test_read_metrics_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="was not written"):
        read_metrics(tmp_path / "absent.json")


def test_read_metrics_non_json(tmp_path: Path) -> None:
    path = tmp_path / "m.json"
    path.write_text("not json{", encoding="utf-8")
    with pytest.raises(ValueError, match="not valid JSON"):
        read_metrics(path)


def test_read_metrics_non_object(tmp_path: Path) -> None:
    path = tmp_path / "m.json"
    path.write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(ValueError, match="must be a JSON object"):
        read_metrics(path)


def test_read_metrics_non_numeric(tmp_path: Path) -> None:
    path = tmp_path / "m.json"
    path.write_text('{"name": "oops"}', encoding="utf-8")
    with pytest.raises(ValueError, match="is not a number"):
        read_metrics(path)


def test_read_metrics_boolean_rejected(tmp_path: Path) -> None:
    path = tmp_path / "m.json"
    path.write_text('{"passed": true}', encoding="utf-8")
    with pytest.raises(ValueError, match="is not a number"):
        read_metrics(path)


def test_log_tail_returns_trailing_lines(tmp_path: Path) -> None:
    path = tmp_path / "run.log"
    path.write_text("one\ntwo\nthree\n", encoding="utf-8")
    assert log_tail(path, lines=2) == "two\nthree"


def test_log_tail_unreadable_file_is_none(tmp_path: Path) -> None:
    # A path that cannot be read as a file (here, a directory) yields None —
    # the tail is a convenience and must never raise.
    assert log_tail(tmp_path) is None
