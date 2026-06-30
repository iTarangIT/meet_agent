from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

# Maps an English weekday name to Python's date.weekday() index (Mon=0).
_WEEKDAYS = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}

_ISO_DATE_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")


def today_in_tz(tz: str = "Asia/Kolkata") -> date:
    """Current calendar date in the given timezone."""
    return datetime.now(ZoneInfo(tz)).date()


def time_in_tz(hhmm: str, tz: str = "Asia/Kolkata") -> time:
    """Parse 'HH:MM' into a tz-aware datetime.time (for discord.py tasks.loop)."""
    hour, minute = (int(part) for part in hhmm.strip().split(":", 1))
    return time(hour=hour, minute=minute, tzinfo=ZoneInfo(tz))


def parse_base_date(value: str | None) -> date | None:
    """Parse a meeting date string into a date. Mirrors formatters._format_date_ddmmyyyy.

    Handles "%Y-%m-%d %H:%M UTC", ISO datetimes, bare YYYY-MM-DD, and epoch
    seconds/milliseconds. Returns None when the value is missing or unparseable.
    """
    if not value:
        return None
    text = str(value).strip()
    for fmt in ("%Y-%m-%d %H:%M UTC", "%Y-%m-%d", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    match = _ISO_DATE_RE.search(text)
    if match:
        year, month, day = (int(part) for part in match.groups())
        try:
            return date(year, month, day)
        except ValueError:
            return None
    try:
        numeric = float(text)
    except ValueError:
        return None
    if numeric > 10_000_000_000:  # milliseconds, per fireflies timestamp normalization
        numeric /= 1000
    try:
        return datetime.fromtimestamp(numeric, tz=timezone.utc).date()
    except (ValueError, OverflowError, OSError):
        return None


def anchor_due(label: str | None, base: date | None) -> str | None:
    """Resolve a normalized English due *label* against a base date into an ISO date.

    `label` is the output of analyzer._normalize_due (e.g. "Tomorrow", "Monday",
    "This week") or an ActionItem.dueDate. Returns an ISO date string, or None
    when there is no resolvable deadline (or no base date to anchor against).
    """
    if base is None or not label:
        return None
    value = re.sub(r"\s+", " ", str(label)).strip().lower()
    if not value or value in ("not specified", "none", "n/a", "na", "no deadline"):
        return None

    if value in ("today", "eod", "end of day"):
        return base.isoformat()
    if value == "tomorrow":
        return (base + timedelta(days=1)).isoformat()
    if value == "day after tomorrow":
        return (base + timedelta(days=2)).isoformat()
    if value in _WEEKDAYS:
        delta = (_WEEKDAYS[value] - base.weekday()) % 7
        if delta == 0:  # "Monday" said on a Monday means next Monday
            delta = 7
        return (base + timedelta(days=delta)).isoformat()
    if value == "this week":
        if base.weekday() <= 4:  # Mon-Fri -> that week's Friday
            return (base + timedelta(days=4 - base.weekday())).isoformat()
        return base.isoformat()  # already past Friday
    if value == "next week":
        next_monday = base + timedelta(days=7 - base.weekday())
        return (next_monday + timedelta(days=4)).isoformat()  # next week's Friday

    # The LLM may emit a literal date; accept ISO or an embedded YYYY-MM-DD.
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        pass
    match = _ISO_DATE_RE.search(value)
    if match:
        year, month, day = (int(part) for part in match.groups())
        try:
            return date(year, month, day).isoformat()
        except ValueError:
            return None
    return None
