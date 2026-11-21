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


# ---- Repeating reminders ---------------------------------------------------
# A rule is stored as text: "daily", "weekdays", "weekly", "monthly:<day>" or "interval:<seconds>".
MIN_INTERVAL_SECONDS = 15 * 60  # a shorter repeat would turn reminders into spam

_EVERY_N_RE = re.compile(r"^every\s+(\d{1,4})\s*([a-z]+)$")
_MONTHLY_RE = re.compile(r"^(?:every month|monthly)(?:\s+on)?(?:\s+the)?\s+(\d{1,2})(?:st|nd|rd|th)?(?:\s+(.+))?$")


def _next_clock(now: dt.datetime, clock: tuple[int, int], allowed_days: Optional[set[int]] = None) -> dt.datetime:
    candidate = now.replace(hour=clock[0], minute=clock[1], second=0)
    while candidate <= now or (allowed_days is not None and candidate.weekday() not in allowed_days):
        candidate += dt.timedelta(days=1)
    return candidate


def _month_day(year: int, month: int, day: int, clock: tuple[int, int]) -> dt.datetime:
    """The given day of a month, clamped to the month's last day (31st -> 30 Nov)."""
    next_month = dt.date(year + month // 12, month % 12 + 1, 1)
    last_day = (next_month - dt.timedelta(days=1)).day
    return dt.datetime(year, month, min(day, last_day), clock[0], clock[1])


def _clock_or_default(text: str, original: str) -> tuple[int, int]:
    if not text:
        return 9, 0
    clock = _parse_clock(text)
    if clock is None:
        raise TimeParseError(f"Could not understand the time in '{original}'. Try 'every day 8am'.")
    return clock


# "on the 5th of every month" is how people say it; the rules below read "every month on the 5th"
_DAY_OF_MONTH_RE = re.compile(r"\b(?:on\s+)?(?:the\s+)?(\d{1,2})(?:st|nd|rd|th)?\s+of\s+(?:every|each)\s+month\b")


def _month_first(text: str) -> str:
    return _DAY_OF_MONTH_RE.sub(lambda m: f"every month on the {m.group(1)}", text)


def parse_repeat(text: str, now: Optional[dt.datetime] = None) -> Optional[tuple[str, dt.datetime]]:
    """Parse a repeating phrase into (rule, first due time); None if the phrase is not a repeat.

    Supported: "every day 8am", "daily 21:00", "every weekday 9am", "every monday 10am",
    "every month on the 1st 9am", "monthly 15th", "every 2 hours", "every 30 minutes".
    Without a time, day-based repeats default to 09:00.
    """
    now = (now or dt.datetime.now()).replace(microsecond=0)
    raw = " ".join(str(text or "").lower().split())
    raw = _month_first(raw).replace(" at ", " ").strip()
    if not (raw.startswith("every") or raw.startswith("daily") or raw.startswith("monthly")
            or raw.startswith("weekdays")):
        return None

    every_n = _EVERY_N_RE.match(raw)
    if every_n:
        unit = _UNIT_SECONDS.get(every_n.group(2))
        seconds = int(every_n.group(1)) * (unit or 0)
        if not unit or seconds < MIN_INTERVAL_SECONDS:
            raise TimeParseError("Repeats must be at least 15 minutes apart, e.g. 'every 2 hours'.")
        return f"interval:{seconds}", now + dt.timedelta(seconds=seconds)

    monthly = _MONTHLY_RE.match(raw)
    if monthly:
        day = int(monthly.group(1))
        if not 1 <= day <= 31:
            raise TimeParseError(f"'{text}': day of the month must be 1-31.")
        clock = _clock_or_default(monthly.group(2) or "", text)
        first = _month_day(now.year, now.month, day, clock)
        if first <= now:
            first = _month_day(now.year + now.month // 12, now.month % 12 + 1, day, clock)
        return f"monthly:{day}", first

    for prefix, rule, days in (("every day", "daily", None), ("daily", "daily", None),
                               ("every weekday", "weekdays", {0, 1, 2, 3, 4}),
                               ("weekdays", "weekdays", {0, 1, 2, 3, 4})):
        if raw == prefix or raw.startswith(prefix + " "):
            rest = raw[len(prefix):].strip()
            if prefix == "every weekday" and rest.startswith("s"):  # "every weekdays"
                rest = rest[1:].strip()
            return rule, _next_clock(now, _clock_or_default(rest, text), days)

    day_word, _, rest = raw.removeprefix("every").strip().partition(" ")
    if day_word.rstrip("s") in _WEEKDAYS:
        clock = _clock_or_default(rest, text)
        return "weekly", parse_when(f"{day_word.rstrip('s')} {clock[0]:02d}:{clock[1]:02d}", now)

    raise TimeParseError(
        f"Could not understand the repeat '{text}'. Try 'every day 8am', 'every monday 9am', "
        "'every month on the 1st' or 'every 2 hours'."
    )


_DAY_NAMES = "|".join(_WEEKDAYS)
_REPEAT_IN_TEXT_RE = re.compile(
    r"\b(every\s+\d{1,4}\s*(?:minutes?|mins?|hours?|hrs?|days?)"
    r"|(?:every\s+month|monthly)(?:\s+on)?(?:\s+the)?\s+\d{1,2}(?:st|nd|rd|th)?"
    rf"|every\s+(?:day|weekdays?|(?:{_DAY_NAMES})s?)|daily|weekdays)\b"
)
_CLOCK_IN_TEXT_RE = re.compile(r"\b(\d{1,2}(?:[:.]\d{2})?\s*(?:am|pm)|\d{1,2}[:.]\d{2})\b")


def find_repeat_phrase(message: str) -> Optional[str]:
    """Pull a repeat phrase out of free text, e.g. 'remind me at 8am every day to ...' -> 'every day 8am'.

    Returns None unless the message contains exactly one repeat phrase.
    """
    text = _month_first(" ".join(str(message or "").lower().split()))
    found = _REPEAT_IN_TEXT_RE.findall(text)
    if len(found) != 1:
        return None
    phrase = found[0]
    if phrase.startswith("every") and phrase.split()[1][0].isdigit() and "month" not in phrase:
        return phrase  # "every 2 hours" needs no clock time
    clocks = _CLOCK_IN_TEXT_RE.findall(text)
    return f"{phrase} {clocks[0]}" if len(clocks) == 1 else phrase


_MERIDIEM_CLOCK_RE = re.compile(r"\b(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm)\b")
_TIME_WORDS_RE = re.compile(
    r"\b(?:at\s+|by\s+)?(?:\d{1,2}(?:[:.]\d{2})?\s*(?:am|pm)|\d{1,2}[:.]\d{2})\b"
    r"|\bin\s+\d{1,4}\s*(?:minutes?|mins?|hours?|hrs?|days?)\b"
    r"|\b(?:today|tomorrow|tonight)\b"
)
_REMIND_PREFIX_RE = re.compile(
    r"^(?:please\s+)?(?:can you\s+)?(?:set\s+a\s+)?remind(?:er)?(?:\s+me)?(?:\s+(?:to|about|that|for))?\s+",
    re.IGNORECASE,
)


def stated_clock(message: str) -> Optional[tuple[int, int]]:
    """The clock time the user said with am/pm (e.g. '5pm' -> (17, 0)), if they said exactly one."""
    found = _MERIDIEM_CLOCK_RE.findall(str(message or "").lower())
    if len(found) != 1:
        return None
    hour, minute, meridiem = int(found[0][0]), int(found[0][1] or 0), found[0][2]
    if not 1 <= hour <= 12 or minute > 59:
        return None
    return hour % 12 + (12 if meridiem == "pm" else 0), minute


def fix_meridiem(due: dt.datetime, message: str, now: Optional[dt.datetime] = None) -> dt.datetime:
    """Correct an am/pm mix-up: the user said '5pm' but the model passed '05:00'."""
    clock = stated_clock(message)
    if clock is None or due.minute != clock[1] or due.hour % 12 != clock[0] % 12 or due.hour == clock[0]:
        return due
    fixed = due.replace(hour=clock[0])
    return fixed if fixed > (now or dt.datetime.now()) else due


def strip_time_words(text: str) -> str:
    """Remove time and repeat phrases (and a leading 'remind me to') from reminder text."""
    value = " ".join(str(text or "").split())
    lowered = value.lower()
    # A bare "daily"/"weekdays" can be a real word in the text ("pay daily allowance"), so keep those
    spans = [m.span() for m in _REPEAT_IN_TEXT_RE.finditer(lowered) if m.group(0) not in {"daily", "weekdays"}]
    spans += [m.span() for m in _TIME_WORDS_RE.finditer(lowered)]
    spans += [m.span() for m in _DAY_OF_MONTH_RE.finditer(lowered)]
    for start, end in sorted(spans, reverse=True):
        value = value[:start] + " " + value[end:]
    value = " ".join(value.split())
    value = _REMIND_PREFIX_RE.sub("", value, count=1)
    value = re.sub(r"\s+(?:at|on|by|the)$", "", value.strip(" ,.;:-"), flags=re.IGNORECASE)
    return value.strip(" ,.;:-")


def next_occurrence(rule: str, previous: dt.datetime, now: Optional[dt.datetime] = None) -> dt.datetime:
    """The first occurrence of a repeat rule after both `previous` and now (missed ones are skipped)."""
    now = (now or dt.datetime.now()).replace(microsecond=0)
    kind, _, value = rule.partition(":")
    candidate = previous
    while candidate <= now or candidate == previous:
        if kind == "interval":
            candidate += dt.timedelta(seconds=int(value))
        elif kind == "daily":
            candidate += dt.timedelta(days=1)
        elif kind == "weekdays":
            candidate += dt.timedelta(days=1)
            while candidate.weekday() > 4:
                candidate += dt.timedelta(days=1)
        elif kind == "weekly":
            candidate += dt.timedelta(days=7)
        elif kind == "monthly":
            month = candidate.month % 12 + 1
            year = candidate.year + candidate.month // 12
            candidate = _month_day(year, month, int(value), (candidate.hour, candidate.minute))
        else:
            raise ValueError(f"Unknown repeat rule '{rule}'.")
    return candidate


def describe_repeat(rule: Optional[str], due_iso: str) -> str:
    """Human wording for a rule, e.g. 'every day at 08:00'."""
    if not rule:
        return ""
    due = dt.datetime.fromisoformat(due_iso)
    at = due.strftime("%H:%M")
    kind, _, value = rule.partition(":")
    if kind == "interval":
        minutes = int(value) // 60
        return f"every {minutes // 60} hours" if minutes % 60 == 0 else f"every {minutes} minutes"
    if kind == "daily":
        return f"every day at {at}"
    if kind == "weekdays":
        return f"every weekday at {at}"
    if kind == "weekly":
        return f"every {due.strftime('%A')} at {at}"
    day = int(value)
    suffix = "th" if 10 <= day % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
    return f"every month on the {day}{suffix} at {at}"
