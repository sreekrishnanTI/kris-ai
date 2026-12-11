"""SQLite storage for Live mode voice/text sessions (<KRIS_DATA_DIR>/kris_live.db).

Kept strictly separate from normal chat memory and personal notes/reminders.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

MAX_TITLE_CHARS = 60
MAX_LIST_LIMIT = 100
VALID_ROLES = frozenset({"user", "assistant"})
VALID_SOURCES = frozenset({"voice", "text"})

_SCHEMA = """
CREATE TABLE IF NOT EXISTS live_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL,
    ended_at TEXT,
    brain TEXT NOT NULL,
    model TEXT NOT NULL,
    turn_count INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS live_turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES live_sessions(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    text TEXT NOT NULL,
    source TEXT NOT NULL,
    created_at TEXT NOT NULL,
    latency_ms INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_live_turns_session ON live_turns(session_id, id);
"""


def _utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def _clean_title(text: str) -> str:
    return " ".join(str(text or "").split())[:MAX_TITLE_CHARS]


@dataclass(frozen=True)
class LiveTurn:
    id: int
    session_id: int
    role: str
    text: str
    source: str
    created_at: str
    latency_ms: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "session_id": self.session_id,
            "role": self.role,
            "text": self.text,
            "source": self.source,
            "created_at": self.created_at,
            "latency_ms": self.latency_ms,
        }


@dataclass(frozen=True)
class LiveSession:
    id: int
    title: str
    started_at: str
    ended_at: Optional[str]
    brain: str
    model: str
    turn_count: int
    turns: tuple[LiveTurn, ...] = field(default_factory=tuple)

    def to_dict(self, include_turns: bool = False) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "title": self.title,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "brain": self.brain,
            "model": self.model,
            "turn_count": self.turn_count,
        }
        if include_turns:
            data["turns"] = [t.to_dict() for t in self.turns]
        return data


class LiveStore:
    """Thread-safe SQLite CRUD for Live mode sessions and turns."""

    def __init__(self, db_path: Optional[str] = None) -> None:
        if db_path is None:
            from app.core.config import resolve_data_dir

            db_path = str(resolve_data_dir() / "kris_live.db")
        self.db_path = db_path
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock, self._conn:
            self._conn.execute("PRAGMA foreign_keys = ON")
            self._conn.executescript(_SCHEMA)

    @staticmethod
    def _row_to_session(row: sqlite3.Row, turns: tuple[LiveTurn, ...] = ()) -> LiveSession:
        return LiveSession(
            id=int(row["id"]),
            title=str(row["title"]),
            started_at=str(row["started_at"]),
            ended_at=row["ended_at"],
            brain=str(row["brain"]),
            model=str(row["model"]),
            turn_count=int(row["turn_count"]),
            turns=turns,
        )

    @staticmethod
    def _row_to_turn(row: sqlite3.Row) -> LiveTurn:
        return LiveTurn(
            id=int(row["id"]),
            session_id=int(row["session_id"]),
            role=str(row["role"]),
            text=str(row["text"]),
            source=str(row["source"]),
            created_at=str(row["created_at"]),
            latency_ms=int(row["latency_ms"]),
        )

    def start(self, brain: str, model: str, title: str = "") -> LiveSession:
        """Create a new live session row and return it."""
        now = _utc_now_iso()
        clean_title = _clean_title(title)
        with self._lock, self._conn:
            cur = self._conn.execute(
                """
                INSERT INTO live_sessions (title, started_at, ended_at, brain, model, turn_count)
                VALUES (?, ?, NULL, ?, ?, 0)
                """,
                (clean_title, now, str(brain), str(model)),
            )
            session_id = int(cur.lastrowid)
            row = self._conn.execute("SELECT * FROM live_sessions WHERE id = ?", (session_id,)).fetchone()
        return self._row_to_session(row)

    def add_turn(
        self,
        session_id: int,
        role: str,
        text: str,
        source: str = "text",
        latency_ms: int = 0,
    ) -> LiveTurn:
        """Append a turn to an existing live session; sets title from first user message."""
        if role not in VALID_ROLES:
            raise ValueError(f"Invalid role '{role}'. Must be 'user' or 'assistant'.")
        if source not in VALID_SOURCES:
            raise ValueError(f"Invalid source '{source}'. Must be 'voice' or 'text'.")
        cleaned_text = str(text or "").strip()
        if not cleaned_text:
            raise ValueError("Turn text cannot be empty.")

        now = _utc_now_iso()
        lat = max(0, int(latency_ms))
        with self._lock, self._conn:
            sess = self._conn.execute(
                "SELECT id, title FROM live_sessions WHERE id = ?",
                (int(session_id),),
            ).fetchone()
            if sess is None:
                raise LookupError(f"Live session {session_id} not found.")

            cur = self._conn.execute(
                """
                INSERT INTO live_turns (session_id, role, text, source, created_at, latency_ms)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (int(session_id), role, cleaned_text, source, now, lat),
            )
            turn_id = int(cur.lastrowid)

            if role == "user" and not sess["title"]:
                self._conn.execute(
                    "UPDATE live_sessions SET turn_count = turn_count + 1, title = ? WHERE id = ?",
                    (_clean_title(cleaned_text), int(session_id)),
                )
            else:
                self._conn.execute(
                    "UPDATE live_sessions SET turn_count = turn_count + 1 WHERE id = ?",
                    (int(session_id),),
                )

            row = self._conn.execute("SELECT * FROM live_turns WHERE id = ?", (turn_id,)).fetchone()
        return self._row_to_turn(row)

    def end(self, session_id: int) -> Optional[LiveSession]:
        """Mark a live session as ended and return it, or None if not found."""
        now = _utc_now_iso()
        with self._lock, self._conn:
            row = self._conn.execute("SELECT * FROM live_sessions WHERE id = ?", (int(session_id),)).fetchone()
            if row is None:
                return None
            if row["ended_at"] is None:
                self._conn.execute(
                    "UPDATE live_sessions SET ended_at = ? WHERE id = ?",
                    (now, int(session_id)),
                )
                row = self._conn.execute("SELECT * FROM live_sessions WHERE id = ?", (int(session_id),)).fetchone()
        return self._row_to_session(row)

    def list_sessions(self, limit: int = 25) -> list[LiveSession]:
        """List recent live sessions, newest first."""
        cap = max(1, min(MAX_LIST_LIMIT, int(limit)))
        with self._lock, self._conn:
            rows = self._conn.execute(
                "SELECT * FROM live_sessions ORDER BY id DESC LIMIT ?",
                (cap,),
            ).fetchall()
        return [self._row_to_session(r) for r in rows]

    def get_session(self, session_id: int) -> Optional[LiveSession]:
        """Fetch a live session with all its turns in chronological order."""
        with self._lock, self._conn:
            row = self._conn.execute("SELECT * FROM live_sessions WHERE id = ?", (int(session_id),)).fetchone()
            if row is None:
                return None
            turn_rows = self._conn.execute(
                "SELECT * FROM live_turns WHERE session_id = ? ORDER BY id ASC",
                (int(session_id),),
            ).fetchall()
        turns = tuple(self._row_to_turn(t) for t in turn_rows)
        return self._row_to_session(row, turns=turns)

    def rename(self, session_id: int, title: str) -> Optional[LiveSession]:
        """Rename a live session; returns updated session or None if not found."""
        clean = _clean_title(title)
        if not clean:
            raise ValueError("Title cannot be empty.")
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE live_sessions SET title = ? WHERE id = ?",
                (clean, int(session_id)),
            )
            if cur.rowcount == 0:
                return None
            row = self._conn.execute("SELECT * FROM live_sessions WHERE id = ?", (int(session_id),)).fetchone()
        return self._row_to_session(row)

    def delete(self, session_id: int) -> bool:
        """Delete a live session and all its turns; returns True if it existed."""
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM live_turns WHERE session_id = ?", (int(session_id),))
            cur = self._conn.execute("DELETE FROM live_sessions WHERE id = ?", (int(session_id),))
            return cur.rowcount > 0

    def close(self) -> None:
        with self._lock:
            self._conn.close()
