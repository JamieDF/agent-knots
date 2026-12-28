"""Tests for the zero-dependency 5-field cron parser."""

from datetime import datetime

import pytest

from agent_knots.scheduler.cron import (
    describe_cron,
    next_cron_time,
    preview_cron_times,
    validate_cron,
)


def _ts(y: int, mo: int, d: int, h: int = 0, mi: int = 0, s: int = 0) -> float:
    return datetime(y, mo, d, h, mi, s).timestamp()


def test_validate_cron_normalizes_and_rejects_invalid():
    assert validate_cron("  0   9 * *  1-5 ") == "0 9 * * 1-5"
    assert validate_cron("*/15 * * * *") == "*/15 * * * *"
    assert validate_cron("0 8 1 JAN-DEC MON-FRI") == "0 8 1 JAN-DEC MON-FRI"
    assert validate_cron("0 0 * * 7") == "0 0 * * 7"

    for bad in ("", "* * *", "60 * * * *", "* 24 * * *", "*/0 * * * *", "5-2 * * * *", "abc * * * *"):
        with pytest.raises(ValueError):
            validate_cron(bad)


def test_next_cron_time_steps_and_weekdays():
    # Friday 2026-01-02 09:00 -> next weekday 09:00 is Monday 2026-01-05 09:00
    base = _ts(2026, 1, 2, 9, 0, 0)
    nxt = datetime.fromtimestamp(next_cron_time("0 9 * * 1-5", after=base))
    assert (nxt.year, nxt.month, nxt.day, nxt.hour, nxt.minute) == (2026, 1, 5, 9, 0)

    # Every 15 minutes from 10:07 -> 10:15
    nxt15 = datetime.fromtimestamp(next_cron_time("*/15 * * * *", after=_ts(2026, 1, 2, 10, 7)))
    assert (nxt15.hour, nxt15.minute) == (10, 15)


def test_next_cron_time_vixie_or_semantics_for_dom_and_dow():
    # Day 15 OR Monday (2026-01-05 is Monday, 2026-01-15 is Thursday)
    nxt = datetime.fromtimestamp(next_cron_time("0 9 15 * 1", after=_ts(2026, 1, 2, 10, 0)))
    assert (nxt.year, nxt.month, nxt.day) == (2026, 1, 5)


def test_preview_cron_times_returns_monotonic_sequence():
    times = preview_cron_times("0 * * * *", count=3, after=_ts(2026, 1, 2, 10, 30))
    assert len(times) == 3
    assert times[0] < times[1] < times[2]
    assert [datetime.fromtimestamp(t).hour for t in times] == [11, 12, 13]


def test_describe_cron_common_patterns():
    assert describe_cron("*/15 * * * *") == "Every 15 minutes"
    assert describe_cron("0 * * * *") == "Every hour"
    assert describe_cron("0 9 * * *") == "Daily at 09:00"
    assert describe_cron("0 9 * * 1-5") == "Weekdays at 09:00"
    assert describe_cron("0 9 * * 1") == "Mondays at 09:00"
