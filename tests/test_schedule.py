"""Tests for the weekly slot arithmetic behind the news generation job.

Two things here are easy to get wrong and expensive to notice in production:
a slot that resolves to "now" (the loop spins through the whole hour), and a
missed-run check that thinks a run is due when one already happened this week.
"""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from app.utils.schedule import (
    describe_slot,
    next_run_at,
    previous_run_at,
    resolve_timezone,
    seconds_until,
    weekday_name,
)

MONDAY = 0
FRIDAY = 4
SUNDAY = 6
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


# --- Slots in a named zone -------------------------------------------------
#
# The whole point of a zone instead of a bare UTC hour: a slot anchored to a
# market's local clock has to survive the two daylight-saving changes a year
# without anyone editing the environment. New York closes the week at 18:00
# local, which is 23:00 UTC under EST and 22:00 UTC under EDT.

NEW_YORK = ZoneInfo("America/New_York")
SIX_PM = 18


def test_unknown_zone_is_rejected_not_silently_utc():
    """A typo must fail loudly: as UTC it would run hours off and say nothing."""
    with pytest.raises(ValueError):
        resolve_timezone("America/Nowhere")


def test_blank_and_utc_names_mean_utc():
    assert resolve_timezone(None) is timezone.utc
    assert resolve_timezone("") is timezone.utc
    assert resolve_timezone(" utc ") is timezone.utc


def test_friday_6pm_new_york_is_2300_utc_in_winter():
    now = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)  # Tuesday
    assert next_run_at(now, FRIDAY, SIX_PM, NEW_YORK) == datetime(
        2026, 12, 11, 23, 0, tzinfo=timezone.utc
    )


def test_friday_6pm_new_york_is_2200_utc_in_summer():
    """Same configuration, one hour earlier in UTC — nothing was edited."""
    now = datetime(2026, 7, 1, 12, 0, tzinfo=timezone.utc)  # Wednesday
    assert next_run_at(now, FRIDAY, SIX_PM, NEW_YORK) == datetime(
        2026, 7, 3, 22, 0, tzinfo=timezone.utc
    )


def test_the_week_spanning_spring_forward_keeps_the_local_hour():
    """The run before the change is 23:00 UTC, the one after is 22:00 UTC.

    That week is 167 hours, not 168: stepping a local week rather than 7×24
    hours is what keeps the wall clock at 18:00 on both sides.
    """
    before = datetime(2026, 3, 6, 23, 0, tzinfo=timezone.utc)  # Fri 18:00 EST
    after = next_run_at(before, FRIDAY, SIX_PM, NEW_YORK)
    assert after == datetime(2026, 3, 13, 22, 0, tzinfo=timezone.utc)
    assert after - before == timedelta(hours=167)
    assert after.astimezone(NEW_YORK).hour == SIX_PM


def test_the_week_spanning_fall_back_keeps_the_local_hour():
    before = datetime(2026, 10, 30, 22, 0, tzinfo=timezone.utc)  # Fri 18:00 EDT
    after = next_run_at(before, FRIDAY, SIX_PM, NEW_YORK)
    assert after == datetime(2026, 11, 6, 23, 0, tzinfo=timezone.utc)
    assert after - before == timedelta(hours=169)
    assert after.astimezone(NEW_YORK).hour == SIX_PM


def test_weekday_is_read_in_the_slots_own_zone():
    """Friday 18:00 New York is Friday 23:00 UTC — but Friday 21:00 is Saturday
    in Sydney, and a Friday slot there must still be a local Friday."""
    sydney = ZoneInfo("Australia/Sydney")
    now = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
    slot = next_run_at(now, FRIDAY, SIX_PM, sydney)
    assert slot.astimezone(sydney).weekday() == FRIDAY
    assert slot.astimezone(sydney).hour == SIX_PM
    assert slot.weekday() == FRIDAY  # 07:00 UTC that same Friday


def test_previous_run_in_a_zone_is_the_last_local_slot():
    now = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)  # Tuesday
    assert previous_run_at(now, FRIDAY, SIX_PM, NEW_YORK) == datetime(
        2026, 12, 4, 23, 0, tzinfo=timezone.utc
    )


def test_previous_and_next_still_bracket_now_across_a_dst_change():
    """One slot each side, whatever the offsets did in between."""
    for day in (datetime(2026, 3, 9, 12, 0), datetime(2026, 11, 2, 12, 0)):
        now = day.replace(tzinfo=timezone.utc)
        earlier = previous_run_at(now, FRIDAY, SIX_PM, NEW_YORK)
        later = next_run_at(now, FRIDAY, SIX_PM, NEW_YORK)
        assert earlier <= now < later
        assert later - earlier in (timedelta(hours=167), timedelta(hours=169))


def test_a_slot_on_the_spring_forward_gap_still_fires():
    """02:00 Sunday does not exist that night; the run must not vanish.

    Nobody should schedule here, but silently skipping a week would be the
    worst way to find that out. It resolves through the pre-transition offset,
    i.e. 03:00 local.
    """
    now = datetime(2026, 3, 7, 12, 0, tzinfo=timezone.utc)
    slot = next_run_at(now, SUNDAY, 2, NEW_YORK)
    assert slot == datetime(2026, 3, 8, 7, 0, tzinfo=timezone.utc)
    assert slot.astimezone(NEW_YORK).hour == 3


def test_a_slot_in_the_repeated_hour_fires_once():
    """01:00 Sunday happens twice in November; the first pass wins."""
    now = datetime(2026, 11, 1, 2, 0, tzinfo=timezone.utc)
    slot = next_run_at(now, SUNDAY, 1, NEW_YORK)
    assert slot == datetime(2026, 11, 1, 5, 0, tzinfo=timezone.utc)  # 01:00 EDT
    # The hour comes round again at 06:00 UTC (01:00 EST); the next run is a
    # local week later, so the job does not fire twice that night.
    assert next_run_at(slot, SUNDAY, 1, NEW_YORK) == datetime(
        2026, 11, 8, 6, 0, tzinfo=timezone.utc
    )


def test_describe_slot_shows_both_clocks_only_when_they_differ():
    winter = datetime(2026, 12, 11, 23, 0, tzinfo=timezone.utc)
    assert describe_slot(winter, NEW_YORK) == (
        "Fri 2026-12-11 23:00 UTC (Fri 18:00 America/New_York)"
    )
    assert describe_slot(winter) == "Fri 2026-12-11 23:00 UTC"


def test_utc_slots_are_unchanged_by_the_zone_argument():
    """The default path must behave exactly as it did before zones existed."""
    for weekday in range(7):
        assert next_run_at(FRIDAY_NOON, weekday, HOUR) == next_run_at(
            FRIDAY_NOON, weekday, HOUR, timezone.utc
        )
        assert previous_run_at(FRIDAY_NOON, weekday, HOUR) == previous_run_at(
            FRIDAY_NOON, weekday, HOUR, timezone.utc
        )
