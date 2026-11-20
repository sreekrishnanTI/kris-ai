"""Background reminder delivery.

A daemon thread polls the PersonalStore and hands each due reminder to a
callback exactly once. On Windows it also raises a native, always-on-top
message box through ctypes so the reminder is seen even when the terminal is
in the background. No shell commands or extra packages are used.
"""

from __future__ import annotations

import sys
import threading
from typing import Callable

from app.core.logging import get_logger
from app.personal.store import PersonalStore, Reminder

logger = get_logger("reminders")

_MB_ICONINFORMATION = 0x40
_MB_SETFOREGROUND = 0x10000
_MB_TOPMOST = 0x40000


def show_desktop_popup(title: str, message: str) -> None:
    """Show a non-blocking native popup on Windows; silently no-op elsewhere."""
    if sys.platform != "win32":
        return

    def _show() -> None:
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(
                None, message, title, _MB_ICONINFORMATION | _MB_SETFOREGROUND | _MB_TOPMOST
            )
        except Exception as exc:  # popup is best effort; terminal output still happens
            logger.warning("Desktop popup failed: %s", type(exc).__name__)

    threading.Thread(target=_show, name="kris-popup", daemon=True).start()


class ReminderNotifier:
    """Polls for due reminders and delivers each one once."""

    def __init__(
        self,
        store: PersonalStore,
        on_due: Callable[[Reminder], None],
        interval_seconds: float = 15.0,
    ) -> None:
        self._store = store
        self._on_due = on_due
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

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.check_now()
            except Exception as exc:
                logger.error("Reminder check failed: %s", type(exc).__name__)
            self._stop.wait(self._interval)
