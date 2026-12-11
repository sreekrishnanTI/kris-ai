"""Background reminder delivery.

A daemon thread polls the PersonalStore and hands each due reminder to a
callback exactly once. On Windows it also raises a native, always-on-top
message box through ctypes so the reminder is seen even when the terminal is
in the background. No shell commands or extra packages are used.
"""

from __future__ import annotations

import datetime as dt
import os
import sys
import threading
from typing import Callable, Optional

from app.core.logging import get_logger
from app.personal.store import PersonalStore, Reminder

logger = get_logger("reminders")

_MB_YESNO = 0x4
_IDYES = 6
_MB_ICONINFORMATION = 0x40
_MB_SETFOREGROUND = 0x10000
_MB_TOPMOST = 0x40000


def show_desktop_popup(title: str, message: str, on_yes: Optional[Callable[[], None]] = None) -> None:
    """Show a non-blocking native popup on Windows; log and rely on web notifications elsewhere.

    With `on_yes` the popup has Yes/No buttons and `on_yes` runs when Yes is clicked.
    """
    if sys.platform != "win32":
        logger.info("Desktop popup (%s) skipped on %s; using web/terminal notifications.", title, sys.platform)
        return

    def _show() -> None:
        try:
            import ctypes

            flags = _MB_ICONINFORMATION | _MB_SETFOREGROUND | _MB_TOPMOST | (_MB_YESNO if on_yes else 0)
            if ctypes.windll.user32.MessageBoxW(None, message, title, flags) == _IDYES and on_yes:
                on_yes()
        except Exception as exc:  # popup is best effort; terminal output still happens
            logger.warning("Desktop popup failed: %s", type(exc).__name__)

    threading.Thread(target=_show, name="kris-popup", daemon=True).start()


SNOOZE_MINUTES = 10
BRIEFING_META_KEY = "last_briefing_date"


def show_reminder_popup(store: PersonalStore, reminder: Reminder) -> None:
    """Desktop popup for a due reminder, offering to snooze it."""
    show_desktop_popup(
        "KRIS reminder",
        f"{reminder.text}\n\nRemind me again in {SNOOZE_MINUTES} minutes?",
        on_yes=lambda: store.snooze_reminder(reminder.id, SNOOZE_MINUTES),
    )


def briefing_time_from_env() -> Optional[dt.time]:
    """KRIS_BRIEFING_TIME as HH:MM (default 08:00); 'off' disables the daily briefing."""
    raw = os.getenv("KRIS_BRIEFING_TIME", "08:00").strip().lower()
    if raw in {"off", "none", "no", ""}:
        return None
    try:
        return dt.time.fromisoformat(raw)
    except ValueError:
        logger.warning("Ignoring invalid KRIS_BRIEFING_TIME %r; using 08:00.", raw)
        return dt.time(8, 0)


class ReminderNotifier:
    """Polls for due reminders and delivers each one once; also triggers the daily briefing."""

    def __init__(
        self,
        store: PersonalStore,
        on_due: Callable[[Reminder], None],
        interval_seconds: float = 15.0,
        on_briefing: Optional[Callable[[], None]] = None,
        briefing_time: Optional[dt.time] = None,
    ) -> None:
        self._store = store
        self._on_due = on_due
        self._on_briefing = on_briefing
        self._briefing_time = briefing_time
        self._interval = interval_seconds
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="kris-reminders", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=5)

    def check_now(self) -> int:
        """Deliver all currently due reminders; returns how many fired."""
        due = self._store.claim_due_reminders()
        for reminder in due:
            try:
                self._on_due(reminder)
            except Exception as exc:
                logger.error("Reminder delivery failed for id %s: %s", reminder.id, type(exc).__name__)
        return len(due)

    def check_briefing(self, now: Optional[dt.datetime] = None) -> bool:
        """Deliver the briefing once per day, at the briefing time or when Kris first runs after it."""
        if self._on_briefing is None or self._briefing_time is None:
            return False
        now = now or dt.datetime.now()
        today = now.date().isoformat()
        if now.time() < self._briefing_time or self._store.get_meta(BRIEFING_META_KEY) == today:
            return False
        self._store.set_meta(BRIEFING_META_KEY, today)
        self._on_briefing()
        return True

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.check_now()
                self.check_briefing()
            except Exception as exc:
                logger.error("Reminder check failed: %s", type(exc).__name__)
            self._stop.wait(self._interval)
