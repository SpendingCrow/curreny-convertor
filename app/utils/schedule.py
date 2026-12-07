"""Working out when a weekly background job should next run.

The news generation job used to sleep a fixed number of seconds between runs.
That is fine for "every hour" but wrong for "every Monday": an interval loop
restarts its clock on every deploy, so after a few redeploys a weekly job fires
on an arbitrary day at an arbitrary hour. These helpers anchor it to a weekday
and an hour instead.

Everything here is pure, so the scheduling behaviour can be tested without a
running event loop, and every value handed back is **UTC** — the process, the
logs and the database all stay on one clock.

The slot itself is a *wall-clock* time in a named zone (`tz`, UTC by default).
That matters for anything anchored to a market or an office: "Friday 18:00 in
New York" is 23:00 UTC in winter and 22:00 UTC in summer, and a UTC-only slot
would silently drift an hour twice a year — which is also an hour of a
different trading session. Asking the zone on every run is what makes the two
yearly DST changes automatic instead of a diary entry. With the default UTC
zone the arithmetic is exactly what it was before.

The slot is built on a local *date* and then converted, so the wall-clock time
is what is preserved across a transition, not the UTC offset. Two DST corner
cases, both only reachable if someone points a slot straight at a transition
(in the US and Europe they happen in the small hours of a Sunday):

* a nonexistent local time (the hour that spring-forward skips) resolves
  through the pre-transition offset, so the job runs an hour later by the wall
  clock rather than not at all;
* an ambiguous one (the hour autumn repeats) takes the first pass, so it runs
  once, not twice.

Weekdays follow `datetime.weekday()`: Monday is 0, Sunday is 6 — in the slot's
own zone, so a Friday slot is a Friday there even when it lands on Saturday
UTC.
"""

from datetime import date, datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

UTC = timezone.utc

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


def resolve_timezone(name: str | None) -> tzinfo:
    """An IANA zone name ("America/New_York") as a tzinfo; UTC when unset.

    Raises ValueError on an unknown name rather than falling back to UTC: a
    typo would otherwise move the job by several hours and nothing would say
    so until someone compared timestamps.
    """
    if name is None or not name.strip() or name.strip().upper() == "UTC":
        return UTC
    try:
        return ZoneInfo(name.strip())
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(
            f"Unknown time zone {name!r}. Use an IANA name such as "
            "'America/New_York', 'Europe/London' or 'UTC'."
        ) from exc


def zone_name(tz: tzinfo) -> str:
    """The zone's IANA name for log lines ("UTC" for plain UTC)."""
    return getattr(tz, "key", None) or str(tz)


def weekday_name(weekday: int) -> str:
    """"Monday" for 0 … "Sunday" for 6; the number itself if it is out of range."""
    if 0 <= weekday < DAYS_IN_WEEK:
        return WEEKDAY_NAMES[weekday]
    return str(weekday)


def _as_utc(moment: datetime) -> datetime:
    """Treat a naive datetime as UTC rather than as local time."""
    if moment.tzinfo is None:
        return moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def _slot_on(day: date, hour: int, tz: tzinfo) -> datetime:
    """`hour`:00 wall-clock on `day` in `tz`, as a UTC instant."""
    return datetime(day.year, day.month, day.day, hour, tzinfo=tz).astimezone(UTC)


def next_run_at(
    now: datetime, weekday: int, hour: int, tz: tzinfo = UTC
) -> datetime:
    """The first slot strictly after `now`, in UTC.

    Strictly after, not "at or after": the loop wakes up at the slot it just
    slept to, and an inclusive answer would hand it a zero-second sleep and
    spin until the hour was over.
    """
    now = _as_utc(now)
    local = now.astimezone(tz)
    day = local.date() + timedelta(days=(weekday - local.weekday()) % DAYS_IN_WEEK)
    slot = _slot_on(day, hour, tz)
    if slot <= now:
        # Step a local week, not 7×24 hours: across a DST change those differ
        # by an hour and it is the wall-clock time we promised to keep.
        slot = _slot_on(day + timedelta(days=DAYS_IN_WEEK), hour, tz)
    return slot


def previous_run_at(
    now: datetime, weekday: int, hour: int, tz: tzinfo = UTC
) -> datetime:
    """The most recent slot at or before `now`, in UTC.

    Used to decide whether a run was missed while the service was down: if
    nothing has been generated since this moment, the schedule has a hole in it
    and the job should catch up instead of waiting for the next slot.
    """
    now = _as_utc(now)
    local = now.astimezone(tz)
    day = local.date() - timedelta(days=(local.weekday() - weekday) % DAYS_IN_WEEK)
    slot = _slot_on(day, hour, tz)
    if slot > now:
        slot = _slot_on(day - timedelta(days=DAYS_IN_WEEK), hour, tz)
    return slot


def describe_slot(moment: datetime, tz: tzinfo = UTC) -> str:
    """A slot for a log line: UTC first, and the local wall clock when it differs.

    Worth the extra words precisely because of DST — "22:00 UTC" one week and
    "23:00 UTC" the next looks like a bug until the local time is next to it.
    """
    moment = _as_utc(moment)
    stamp = moment.strftime("%a %Y-%m-%d %H:%M UTC")
    if tz is UTC or moment.utcoffset() == moment.astimezone(tz).utcoffset():
        return stamp
    local = moment.astimezone(tz)
    return f"{stamp} ({local.strftime('%a %H:%M')} {zone_name(tz)})"


def seconds_until(moment: datetime, now: datetime | None = None) -> float:
    """Seconds from `now` (default: now) until `moment`, never negative."""
    now = _as_utc(now or datetime.now(UTC))
    return max(0.0, (_as_utc(moment) - now).total_seconds())
