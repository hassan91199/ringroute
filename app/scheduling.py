"""Fixed business-hours scheduling policy for RingRoute's demo booking tools.

This is a hardcoded policy, not a configurable scheduling product — fitting
for a portfolio demo, not a real scheduling SaaS:

- **Open Monday-Friday, 9:00 AM - 5:00 PM, in a single fixed timezone**
  (``America/Los_Angeles``, matching the agent's ``timezone`` in
  ``retell/agent_config.json``). Closed Saturday/Sunday.
- **60-minute slots**, on the hour (9:00, 10:00, ... 4:00 PM is the last
  bookable slot, ending at 5:00 PM).
- **No external calendar integration** (Google Calendar, Cal.com, etc.).
  Availability is computed purely as "this day's fixed business-hour slots"
  minus "rows already in this service's own ``appointments`` table for that
  day" — nothing else is consulted.

If this policy ever needs to change, change the constants below (and the
docstrings that quote them) — it's deliberately not wired up to a config
file or database row for a demo of this size.
"""

from __future__ import annotations

from datetime import date as date_
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

# Matches retell/agent_config.json's agent-level "timezone". A real multi
# location business would need one of these per location; out of scope here.
BUSINESS_TIMEZONE = ZoneInfo("America/Los_Angeles")

UTC = ZoneInfo("UTC")

# Monday=0 ... Sunday=6 (Python's datetime.weekday() convention). Open Mon-Fri.
BUSINESS_WEEKDAYS = {0, 1, 2, 3, 4}

BUSINESS_START = time(9, 0)
BUSINESS_END = time(17, 0)
SLOT_MINUTES = 60

BUSINESS_HOURS_DESCRIPTION = "Monday-Friday, 9:00 AM-5:00 PM America/Los_Angeles, 60-minute slots"


def day_slots_local(day: date_) -> list[tuple[datetime, datetime]]:
    """The fixed business-hour slots for ``day`` as (start, end) tuples of
    timezone-aware datetimes in ``BUSINESS_TIMEZONE``. Empty on closed days.
    """
    if day.weekday() not in BUSINESS_WEEKDAYS:
        return []

    step = timedelta(minutes=SLOT_MINUTES)
    current = datetime.combine(day, BUSINESS_START, tzinfo=BUSINESS_TIMEZONE)
    end_of_day = datetime.combine(day, BUSINESS_END, tzinfo=BUSINESS_TIMEZONE)

    slots = []
    while current + step <= end_of_day:
        slots.append((current, current + step))
        current += step
    return slots


def is_aligned_slot(start_local: datetime) -> bool:
    """True if ``start_local`` lands exactly on one of its day's slot boundaries."""
    return any(start_local == slot_start for slot_start, _ in day_slots_local(start_local.date()))


def to_utc_naive(dt_aware: datetime) -> datetime:
    """Convert a timezone-aware datetime to the naive-UTC convention ``calls``/
    ``appointments`` store their timestamps in."""
    return dt_aware.astimezone(UTC).replace(tzinfo=None)


def from_utc_naive(dt_naive: datetime) -> datetime:
    """Inverse of ``to_utc_naive``: interpret a naive datetime read back out of
    ``appointments.start_time``/``end_time`` as UTC, and convert it to an
    aware datetime in ``BUSINESS_TIMEZONE`` — used by RR-8's SMS confirmation
    copy to show the caller their appointment time in local business hours
    rather than a bare UTC timestamp."""
    return dt_naive.replace(tzinfo=UTC).astimezone(BUSINESS_TIMEZONE)


def parse_local_datetime(value: str) -> datetime:
    """Parse an ISO-8601 datetime string from a tool-call arg into an aware
    datetime in ``BUSINESS_TIMEZONE``. A naive string (no UTC offset) is
    assumed to already be local business time, since that's what the agent
    will naturally produce from a caller saying "2pm Thursday"."""
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=BUSINESS_TIMEZONE)
    return dt.astimezone(BUSINESS_TIMEZONE)
