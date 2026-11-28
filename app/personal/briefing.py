"""The daily briefing: today's reminders and to-dos, built directly from the store.

No model is involved, so the briefing is instant and always matches the data.
"""

from __future__ import annotations

import datetime as dt
from typing import Any, Optional

from app.personal.store import PersonalStore
from app.personal.timeparse import describe_repeat


def build_briefing(
    store: PersonalStore,
    now: Optional[dt.datetime] = None,
    digest_service: Optional[Any] = None,
) -> str:
    now = now or dt.datetime.now()
    greeting = "Good morning" if now.hour < 12 else "Good afternoon" if now.hour < 17 else "Good evening"
    end_of_day = dt.datetime.combine(now.date(), dt.time.max).isoformat()
    today_iso = now.date().isoformat()

    reminders = [r for r in store.list_reminders() if r.due_at <= end_of_day]
    todos = store.list_todos()
    overdue = [t for t in todos if t.due_at and t.due_at[:10] < today_iso]
    due_today = [t for t in todos if t.due_at and t.due_at[:10] == today_iso]
    other = len(todos) - len(overdue) - len(due_today)

    lines = [f"{greeting}! It's {now.strftime('%A %d %B %Y')}."]
    if reminders:
        lines.append(f"\nReminders today ({len(reminders)}):")
        for r in reminders:
            repeat = f"  ({describe_repeat(r.repeat, r.due_at)})" if r.repeat else ""
            lines.append(f"  • {r.due_at[11:16]}  {r.text}{repeat}")
    if overdue:
        lines.append(f"\nOverdue to-dos ({len(overdue)}):")
        lines += [f"  • {t.text}  (was due {dt.date.fromisoformat(t.due_at[:10]).strftime('%a %d %b')})"
                  for t in overdue]
    if due_today:
        lines.append(f"\nTo-dos due today ({len(due_today)}):")
        lines += [f"  • {t.text}  ({t.due_at[11:16]})" for t in due_today]
    if other:
        lines.append(f"\nOther open to-dos: {other}.")
    if not (reminders or todos):
        lines.append("\nNothing scheduled today and your to-do list is empty.")

    if digest_service is not None and getattr(digest_service, "config", None) and digest_service.config.enabled:
        lines.append("\n" + "=" * 30 + "\n--- DAILY DIGEST ---")
        if digest_service.store.is_fresh(digest_service.config.cache_minutes):
            latest = digest_service.store.get_latest_digest()
            if latest:
                lines.append(latest.format_text(max_per_section=2))
            else:
                lines.append("Digest is being prepared - type /digest")
        else:
            lines.append("Digest is being prepared - type /digest")
            # Trigger non-blocking background fetch if orchestrator supports it
            if hasattr(digest_service, "trigger_background_preparation"):
                digest_service.trigger_background_preparation()

    return "\n".join(lines)
