"""Tests for the time window and the last-run marker."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from github_digest.window import (
    lookback_start,
    parse_since,
    read_marker,
    state_path,
    window_start,
    write_marker,
)

NOW = datetime(2026, 11, 11, 14, 0, tzinfo=UTC)


def test_parse_since_durations():
    assert parse_since("3d", NOW) == NOW - timedelta(days=3)
    assert parse_since("36h", NOW) == NOW - timedelta(hours=36)


def test_parse_since_date_is_local_midnight():
    got = parse_since("2026-11-08", NOW)
    assert got == datetime(2026, 11, 8).astimezone()
    assert got.tzinfo is not None


@pytest.mark.parametrize(
    "bad", ["", "3w", "-2d", "0d", "yesterday", "2026-13-01", "2026-12-01"]
)
def test_parse_since_rejects_future_and_garbage(bad):
    with pytest.raises(ValueError):
        parse_since(bad, NOW)


def test_window_start_precedence():
    since, marker = NOW - timedelta(days=1), NOW - timedelta(days=5)
    assert window_start(since, marker, NOW) == since
    assert window_start(None, marker, NOW) == marker + timedelta(microseconds=1)
    assert window_start(None, None, NOW) == NOW - timedelta(days=3)


def test_lookback_start_never_after_window():
    assert lookback_start(NOW - timedelta(days=2), NOW, 30) == NOW - timedelta(days=30)
    assert lookback_start(NOW - timedelta(days=45), NOW, 30) == NOW - timedelta(days=45)


def test_marker_roundtrip(tmp_path):
    p = tmp_path / "nested" / "state.json"
    assert read_marker(p) is None
    write_marker(p, NOW)
    assert read_marker(p) == NOW


def test_read_marker_corrupt_is_none(tmp_path):
    p = tmp_path / "state.json"
    p.write_text("{not json")
    assert read_marker(p) is None


def test_state_path_respects_xdg(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert state_path() == tmp_path / "github-digest" / "state.json"
    monkeypatch.delenv("XDG_STATE_HOME")
    assert state_path() == Path.home() / ".local/state/github-digest/state.json"
