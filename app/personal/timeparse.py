"""Deterministic parsing of human time expressions for reminders and to-dos.

Small local models are unreliable at computing absolute timestamps, so the
model passes the user's own phrase ("in 20 minutes", "tomorrow 9am") and the
application resolves it here against the real local clock.
"""

from __future__ import annotations

import datetime as dt
import re
from typing import Optional

_UNIT_SECONDS = {
    "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60,
    "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600,
    "d": 86400, "day": 86400, "days": 86400,
}

_WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]

_RELATIVE_RE = re.compile(r"^in\s+(\d{1,4})\s*([a-z]+)$")
_TIME_RE = re.compile(r"^(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm)?$")


class TimeParseError(ValueError):
    """Raised when a time expression cannot be resolved unambiguously."""


def _parse_clock(text: str) -> Optional[tuple[int, int]]:
    match = _TIME_RE.match(text)
    if not match:
        return None
    hour, minute, meridiem = int(match.group(1)), int(match.group(2) or 0), match.group(3)
    if meridiem:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if meridiem == "pm" else 0)
    if hour > 23 or minute > 59:
        return None
    return hour, minute


def parse_when(text: str, now: Optional[dt.datetime] = None) -> dt.datetime:
    """Resolve a time expression to a naive local datetime strictly in the future.

    Supported forms: "in 20 minutes", "in 2 hours", "in 3 days", "18:30", "9am",
    "today 6pm", "tomorrow", "tomorrow 9:30am", "tonight", "friday 10am",
    "2026-12-01", "2026-12-01 14:00".
    """
    now = (now or dt.datetime.now()).replace(microsecond=0)
    text = str(text or "").strip()
    raw = " ".join(text.lower().split())
    raw = raw.replace(" at ", " ").removeprefix("at ").strip()
    if not raw:
        raise TimeParseError("Time expression is empty.")

    rel = _RELATIVE_RE.match(raw)
    if rel:
        unit = _UNIT_SECONDS.get(rel.group(2))
        amount = int(rel.group(1))
        if unit is None or amount <= 0:
            raise TimeParseError(f"Unknown time unit in '{text}'. Use minutes, hours or days.")
        return now + dt.timedelta(seconds=amount * unit)

    try:
        absolute = dt.datetime.fromisoformat(raw.upper().replace(" ", "T")) if re.match(r"^\d{4}-\d{2}-\d{2}", raw) else None
    except ValueError:
        raise TimeParseError(f"Invalid date '{text}'. Use YYYY-MM-DD HH:MM.") from None
    if absolute is not None:
        if absolute.tzinfo is not None:
            absolute = absolute.astimezone().replace(tzinfo=None)
        if len(raw) == 10:
            absolute = absolute.replace(hour=9)
        if absolute <= now:
            raise TimeParseError(f"'{text}' is in the past.")
        return absolute

    day_word, _, rest = raw.partition(" ")
    if day_word not in {"today", "tonight", "tomorrow"} and day_word.rstrip("s") not in _WEEKDAYS:
        day_word, rest = "", raw

    clock = _parse_clock(rest) if rest else None
    if rest and clock is None:
        raise TimeParseError(
            f"Could not understand '{text}'. Try 'in 30 minutes', 'tomorrow 9am' or 'YYYY-MM-DD HH:MM'."
        )

    if day_word in {"", "today", "tonight"}:
        if clock is None:
            clock = (20, 0) if day_word == "tonight" else None
            if clock is None:
                raise TimeParseError(f"Please include a time in '{text}'.")
        candidate = now.replace(hour=clock[0], minute=clock[1], second=0)
        if candidate <= now:
            if day_word:
                raise TimeParseError(f"'{text}' is already in the past.")
            candidate += dt.timedelta(days=1)  # bare time like "7am" means its next occurrence
        return candidate

    hour, minute = clock or (9, 0)
    if day_word == "tomorrow":
        base = now + dt.timedelta(days=1)
    else:
        target = _WEEKDAYS.index(day_word.rstrip("s"))
        base = now + dt.timedelta(days=(target - now.weekday()) % 7)
    candidate = base.replace(hour=hour, minute=minute, second=0)
    if candidate <= now:  # e.g. "wednesday 9am" said on Wednesday afternoon means next week
        candidate += dt.timedelta(days=7)
    return candidate
