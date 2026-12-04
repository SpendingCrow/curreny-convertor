"""Working out when a weekly background job should next run.

The news generation job used to sleep a fixed number of seconds between runs.
That is fine for "every hour" but wrong for "every Monday": an interval loop
restarts its clock on every deploy, so after a few redeploys a weekly job fires
on an arbitrary day at an arbitrary hour. These helpers anchor it to a weekday
and an hour instead.

Everything here is UTC and pure, so the scheduling behaviour can be tested
without a running event loop. UTC also sidesteps daylight saving: a local-time
slot would shift twice a year and silently change which week a card covers.

Weekdays follow `datetime.weekday()`: Monday is 0, Sunday is 6.
"""

from datetime import datetime, timedelta, timezone

DAYS_IN_WEEK = 7

WEEKDAY_NAMES = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)


def weekday_name(weekday: int) -> str:
    """"Monday" for 0 … "Sunday" for 6; the number itself if it is out of range."""
    if 0 <= weekday < DAYS_IN_WEEK:
        return WEEKDAY_NAMES[weekday]
    return str(weekday)


def _as_utc(moment: datetime) -> datetime:
    """Treat a naive datetime as UTC rather than as local time."""
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def next_run_at(now: datetime, weekday: int, hour: int) -> datetime:
    """The first slot strictly after `now`.

    Strictly after, not "at or after": the loop wakes up at the slot it just
    slept to, and an inclusive answer would hand it a zero-second sleep and
    spin until the hour was over.
    """
    now = _as_utc(now)
    slot = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    slot += timedelta(days=(weekday - slot.weekday()) % DAYS_IN_WEEK)
    if slot <= now:
        slot += timedelta(days=DAYS_IN_WEEK)
    return slot


def previous_run_at(now: datetime, weekday: int, hour: int) -> datetime:
    """The most recent slot at or before `now`.

    Used to decide whether a run was missed while the service was down: if
    nothing has been generated since this moment, the schedule has a hole in it
    and the job should catch up instead of waiting for the next slot.
    """
    return next_run_at(now, weekday, hour) - timedelta(days=DAYS_IN_WEEK)


def seconds_until(moment: datetime, now: datetime | None = None) -> float:
    """Seconds from `now` (default: now) until `moment`, never negative."""
    now = _as_utc(now or datetime.now(timezone.utc))
    return max(0.0, (_as_utc(moment) - now).total_seconds())
