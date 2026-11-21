"""Local SQLite storage for the user's notes, to-dos and reminders.

Everything stays in a single file on this machine. The store is shared between
the chat thread and the reminder background thread, so all access is guarded
by one lock.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
import threading
from dataclasses import dataclass
from typing import Optional

MAX_NOTE_LENGTH = 2000
MAX_ITEM_LENGTH = 300

_SCHEMA = """
CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    text TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS todos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    text TEXT NOT NULL,
    due_at TEXT,
    done INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    done_at TEXT
);
CREATE TABLE IF NOT EXISTS reminders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    text TEXT NOT NULL,
    due_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_reminders_due ON reminders(status, due_at);
CREATE TABLE IF NOT EXISTS allowed_folders (
    path TEXT PRIMARY KEY,
    added_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


@dataclass(frozen=True)
class Note:
    id: int
    text: str
    created_at: str


@dataclass(frozen=True)
class Todo:
    id: int
    text: str
    due_at: Optional[str]
    done: bool
    created_at: str


@dataclass(frozen=True)
class Reminder:
    id: int
    text: str
    due_at: str
    status: str
    repeat: Optional[str] = None  # see timeparse.parse_repeat for the rule format


def _now() -> str:
    return dt.datetime.now().replace(microsecond=0).isoformat()


def _clean(text: str, limit: int, label: str) -> str:
    value = " ".join(str(text or "").split()) if limit == MAX_ITEM_LENGTH else str(text or "").strip()
    if not value:
        raise ValueError(f"{label} text cannot be empty.")
    if len(value) > limit:
        raise ValueError(f"{label} text exceeds {limit} characters.")
    return value


class PersonalStore:
    """Thread-safe CRUD for notes, to-dos and reminders."""

    def __init__(self, db_path: str) -> None:
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock, self._conn:
            self._conn.executescript(_SCHEMA)
            columns = {r["name"] for r in self._conn.execute("PRAGMA table_info(reminders)")}
            if "repeat" not in columns:  # databases created before v0.5
                self._conn.execute("ALTER TABLE reminders ADD COLUMN repeat TEXT")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def backup_to(self, dest_path: str) -> None:
        """Write a consistent copy of the database to dest_path (safe while Kris is running)."""
        dest = sqlite3.connect(dest_path)
        try:
            with self._lock:
                self._conn.backup(dest)
        finally:
            dest.close()

    # ---- Notes -----------------------------------------------------------
    def add_note(self, text: str) -> Note:
        clean = _clean(text, MAX_NOTE_LENGTH, "Note")
        created = _now()
        with self._lock, self._conn:
            cur = self._conn.execute("INSERT INTO notes(text, created_at) VALUES (?, ?)", (clean, created))
        return Note(cur.lastrowid, clean, created)

    def search_notes(self, query: str = "", limit: int = 20) -> list[Note]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, text, created_at FROM notes WHERE text LIKE ? ESCAPE '\\' "
                "ORDER BY id DESC LIMIT ?",
                (f"%{_escape_like(query.strip())}%", limit),
            ).fetchall()
        return [Note(r["id"], r["text"], r["created_at"]) for r in rows]

    def delete_note(self, note_id: int) -> bool:
        with self._lock, self._conn:
            cur = self._conn.execute("DELETE FROM notes WHERE id = ?", (note_id,))
        return cur.rowcount == 1

    # ---- To-dos ----------------------------------------------------------
    def add_todo(self, text: str, due_at: Optional[dt.datetime] = None) -> Todo:
        clean = _clean(text, MAX_ITEM_LENGTH, "To-do")
        created = _now()
        due = due_at.isoformat() if due_at else None
        with self._lock, self._conn:
            existing = self._conn.execute(
                "SELECT id, due_at, created_at FROM todos WHERE done = 0 AND lower(text) = lower(?)",
                (clean,),
            ).fetchone()
            if existing:  # an identical open to-do already exists
                return Todo(existing["id"], clean, existing["due_at"], False, existing["created_at"])
            cur = self._conn.execute(
                "INSERT INTO todos(text, due_at, created_at) VALUES (?, ?, ?)", (clean, due, created)
            )
        return Todo(cur.lastrowid, clean, due, False, created)

    def list_todos(self, include_done: bool = False, limit: int = 50) -> list[Todo]:
        where = "" if include_done else "WHERE done = 0"
        with self._lock:
            rows = self._conn.execute(
                f"SELECT id, text, due_at, done, created_at FROM todos {where} "
                "ORDER BY done, due_at IS NULL, due_at, id LIMIT ?",
                (limit,),
            ).fetchall()
        return [Todo(r["id"], r["text"], r["due_at"], bool(r["done"]), r["created_at"]) for r in rows]

    def complete_todo(self, todo_id: int) -> Optional[Todo]:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE todos SET done = 1, done_at = ? WHERE id = ? AND done = 0", (_now(), todo_id)
            )
            row = self._conn.execute(
                "SELECT id, text, due_at, done, created_at FROM todos WHERE id = ?", (todo_id,)
            ).fetchone()
        return Todo(row["id"], row["text"], row["due_at"], bool(row["done"]), row["created_at"]) if row else None

    def update_todo(self, todo_id: int, text: Optional[str] = None,
                    due_at: Optional[dt.datetime] = None) -> Optional[Todo]:
        """Change an open to-do's text and/or due time; None if there is no such open to-do."""
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT id, text, due_at, created_at FROM todos WHERE id = ? AND done = 0", (todo_id,)
            ).fetchone()
            if not row:
                return None
            new_text = _clean(text, MAX_ITEM_LENGTH, "To-do") if text is not None else row["text"]
            new_due = due_at.replace(microsecond=0).isoformat() if due_at else row["due_at"]
            self._conn.execute("UPDATE todos SET text = ?, due_at = ? WHERE id = ?", (new_text, new_due, todo_id))
        return Todo(todo_id, new_text, new_due, False, row["created_at"])

    def delete_todo(self, todo_id: int) -> bool:
        with self._lock, self._conn:
            cur = self._conn.execute("DELETE FROM todos WHERE id = ?", (todo_id,))
        return cur.rowcount == 1

    # ---- Reminders -------------------------------------------------------
    def add_reminder(self, text: str, due_at: dt.datetime, repeat: Optional[str] = None) -> Reminder:
        clean = _clean(text, MAX_ITEM_LENGTH, "Reminder")
        due = due_at.replace(microsecond=0).isoformat()
        window = dt.timedelta(minutes=5)
        with self._lock, self._conn:
            # Models sometimes repeat a tool call; treat the same reminder within 5 minutes as one
            existing = self._conn.execute(
                "SELECT id, due_at FROM reminders WHERE status = 'pending' AND lower(text) = lower(?) "
                "AND due_at BETWEEN ? AND ?",
                (clean, (due_at - window).isoformat(), (due_at + window).isoformat()),
            ).fetchone()
            if existing:
                return self._reminder_by_id(existing["id"])
            cur = self._conn.execute(
                "INSERT INTO reminders(text, due_at, created_at, repeat) VALUES (?, ?, ?, ?)",
                (clean, due, _now(), repeat),
            )
        return Reminder(cur.lastrowid, clean, due, "pending", repeat)

    def _reminder_by_id(self, reminder_id: int) -> Optional[Reminder]:
        row = self._conn.execute(
            "SELECT id, text, due_at, status, repeat FROM reminders WHERE id = ?", (reminder_id,)
        ).fetchone()
        return Reminder(row["id"], row["text"], row["due_at"], row["status"], row["repeat"]) if row else None

    def get_reminder(self, reminder_id: int) -> Optional[Reminder]:
        with self._lock:
            return self._reminder_by_id(reminder_id)

    def update_reminder(self, reminder_id: int, text: Optional[str] = None,
                        due_at: Optional[dt.datetime] = None) -> Optional[Reminder]:
        """Change a pending reminder's text and/or next time; None if there is no such pending reminder."""
        with self._lock, self._conn:
            current = self._reminder_by_id(reminder_id)
            if current is None or current.status != "pending":
                return None
            new_text = _clean(text, MAX_ITEM_LENGTH, "Reminder") if text is not None else current.text
            new_due = due_at.replace(microsecond=0).isoformat() if due_at else current.due_at
            self._conn.execute(
                "UPDATE reminders SET text = ?, due_at = ? WHERE id = ?", (new_text, new_due, reminder_id)
            )
        return Reminder(reminder_id, new_text, new_due, "pending", current.repeat)

    def list_reminders(self, limit: int = 50) -> list[Reminder]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, text, due_at, status, repeat FROM reminders WHERE status = 'pending' "
                "ORDER BY due_at LIMIT ?",
                (limit,),
            ).fetchall()
        return [Reminder(r["id"], r["text"], r["due_at"], r["status"], r["repeat"]) for r in rows]

    def cancel_reminder(self, reminder_id: int) -> bool:
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE reminders SET status = 'cancelled' WHERE id = ? AND status = 'pending'",
                (reminder_id,),
            )
        return cur.rowcount == 1

    def claim_due_reminders(self, now: Optional[dt.datetime] = None) -> list[Reminder]:
        """Atomically deliver due reminders: one-off ones are marked fired, repeating ones move
        to their next occurrence (occurrences missed while the PC was off fire once)."""
        from app.personal.timeparse import next_occurrence

        now = (now or dt.datetime.now()).replace(microsecond=0)
        with self._lock, self._conn:
            rows = self._conn.execute(
                "SELECT id, text, due_at, repeat FROM reminders WHERE status = 'pending' AND due_at <= ? "
                "ORDER BY due_at",
                (now.isoformat(),),
            ).fetchall()
            for r in rows:
                if r["repeat"]:
                    upcoming = next_occurrence(r["repeat"], dt.datetime.fromisoformat(r["due_at"]), now)
                    self._conn.execute(
                        "UPDATE reminders SET due_at = ? WHERE id = ?", (upcoming.isoformat(), r["id"])
                    )
                else:
                    self._conn.execute("UPDATE reminders SET status = 'fired' WHERE id = ?", (r["id"],))
        return [Reminder(r["id"], r["text"], r["due_at"], "fired", r["repeat"]) for r in rows]

    def snooze_reminder(self, reminder_id: int, minutes: int = 10,
                        now: Optional[dt.datetime] = None) -> Optional[Reminder]:
        """Remind again about a delivered reminder after `minutes` (as a new one-off reminder)."""
        original = self.get_reminder(reminder_id)
        if original is None or not 1 <= minutes <= 24 * 60:
            return None
        start = (now or dt.datetime.now()).replace(microsecond=0)
        return self.add_reminder(original.text, start + dt.timedelta(minutes=minutes))

    # ---- Small key/value settings (e.g. the date the last briefing was shown) ----
    def get_meta(self, key: str) -> Optional[str]:
        with self._lock:
            row = self._conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self._lock, self._conn:
            self._conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, value))


    # ---- Document folders (changed only by the human, never by a tool) -----
    def add_folder(self, path: str) -> str:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR IGNORE INTO allowed_folders(path, added_at) VALUES (?, ?)", (path, _now())
            )
        return path

    def remove_folder(self, path: str) -> bool:
        with self._lock, self._conn:
            cur = self._conn.execute("DELETE FROM allowed_folders WHERE lower(path) = lower(?)", (path,))
        return cur.rowcount > 0

    def list_folders(self) -> list[str]:
        with self._lock:
            rows = self._conn.execute("SELECT path FROM allowed_folders ORDER BY added_at").fetchall()
        return [r["path"] for r in rows]


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
