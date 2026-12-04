"""Tests for the weekly slot arithmetic behind the news generation job.

Two things here are easy to get wrong and expensive to notice in production:
a slot that resolves to "now" (the loop spins through the whole hour), and a
missed-run check that thinks a run is due when one already happened this week.
"""

from datetime import datetime, timedelta, timezone

from app.utils.schedule import (
    next_run_at,
    previous_run_at,
    seconds_until,
    weekday_name,
)

MONDAY = 0
FRIDAY = 4
HOUR = 6

# 2026-12-04 is a Friday, so these two are a known-good anchor pair.
FRIDAY_NOON = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
MONDAY_SLOT = datetime(2026, 12, 7, 6, 0, tzinfo=timezone.utc)


def test_next_run_is_the_coming_monday():
    assert next_run_at(FRIDAY_NOON, MONDAY, HOUR) == MONDAY_SLOT


def test_next_run_skips_a_slot_that_passed_earlier_today():
    """Friday 12:00 is past Friday 06:00, so the next Friday slot is next week."""
    assert next_run_at(FRIDAY_NOON, FRIDAY, HOUR) == FRIDAY_NOON.replace(
        hour=HOUR
    ) + timedelta(days=7)


def test_next_run_is_strictly_after_now():
    """Standing exactly on the slot must return next week, not zero seconds.

    The loop wakes at the slot it slept to; an inclusive answer would hand it a
    zero-length sleep and spin until the hour was over.
    """
    assert next_run_at(MONDAY_SLOT, MONDAY, HOUR) == MONDAY_SLOT + timedelta(days=7)


def test_next_run_later_the_same_day_is_still_today():
    before_the_slot = MONDAY_SLOT - timedelta(hours=1)
    assert next_run_at(before_the_slot, MONDAY, HOUR) == MONDAY_SLOT


def test_naive_input_is_read_as_utc_not_local_time():
    naive = FRIDAY_NOON.replace(tzinfo=None)
    assert next_run_at(naive, MONDAY, HOUR) == MONDAY_SLOT


def test_previous_run_is_the_last_slot_that_passed():
    assert previous_run_at(FRIDAY_NOON, MONDAY, HOUR) == MONDAY_SLOT - timedelta(days=7)


def test_previous_run_includes_a_slot_from_earlier_today():
    """A run at 06:00 today counts as done, so the job must not catch up again."""
    assert previous_run_at(FRIDAY_NOON, FRIDAY, HOUR) == FRIDAY_NOON.replace(hour=HOUR)


def test_previous_and_next_bracket_now_exactly_one_week_apart():
    for weekday in range(7):
        earlier = previous_run_at(FRIDAY_NOON, weekday, HOUR)
        later = next_run_at(FRIDAY_NOON, weekday, HOUR)
        assert earlier <= FRIDAY_NOON < later
        assert later - earlier == timedelta(days=7)


def test_seconds_until_a_future_moment():
    assert seconds_until(FRIDAY_NOON + timedelta(hours=2), FRIDAY_NOON) == 7200


def test_seconds_until_a_past_moment_is_zero_not_negative():
    """A negative sleep would raise; the clock jumping backwards must not crash."""
    assert seconds_until(FRIDAY_NOON - timedelta(hours=2), FRIDAY_NOON) == 0


def test_weekday_names_match_datetime_weekday():
    assert weekday_name(FRIDAY_NOON.weekday()) == "Friday"
    assert weekday_name(MONDAY) == "Monday"
    assert weekday_name(6) == "Sunday"
    # Out of range stays printable: it is only ever used in a log line.
    assert weekday_name(-1) == "-1"
