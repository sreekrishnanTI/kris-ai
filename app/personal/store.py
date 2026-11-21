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

    def close(self) -> None:
        with self._lock:
            self._conn.close()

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

    # ---- Reminders -------------------------------------------------------
    def add_reminder(self, text: str, due_at: dt.datetime) -> Reminder:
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
                return Reminder(existing["id"], clean, existing["due_at"], "pending")
            cur = self._conn.execute(
                "INSERT INTO reminders(text, due_at, created_at) VALUES (?, ?, ?)", (clean, due, _now())
            )
        return Reminder(cur.lastrowid, clean, due, "pending")

    def list_reminders(self, limit: int = 50) -> list[Reminder]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, text, due_at, status FROM reminders WHERE status = 'pending' "
                "ORDER BY due_at LIMIT ?",
                (limit,),
            ).fetchall()
        return [Reminder(r["id"], r["text"], r["due_at"], r["status"]) for r in rows]

    def cancel_reminder(self, reminder_id: int) -> bool:
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE reminders SET status = 'cancelled' WHERE id = ? AND status = 'pending'",
                (reminder_id,),
            )
        return cur.rowcount == 1

    def claim_due_reminders(self, now: Optional[dt.datetime] = None) -> list[Reminder]:
        """Atomically mark due reminders as fired and return them (each fires once)."""
        cutoff = (now or dt.datetime.now()).replace(microsecond=0).isoformat()
        with self._lock, self._conn:
            rows = self._conn.execute(
                "SELECT id, text, due_at FROM reminders WHERE status = 'pending' AND due_at <= ? "
                "ORDER BY due_at",
                (cutoff,),
            ).fetchall()
            self._conn.executemany(
                "UPDATE reminders SET status = 'fired' WHERE id = ?", [(r["id"],) for r in rows]
            )
        return [Reminder(r["id"], r["text"], r["due_at"], "fired") for r in rows]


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
