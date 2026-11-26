"""Research store (Phase 7 Step 3): every source KRIS used for an answer, kept in data/kris_research.db.

A research session is one chat turn in which a research tool returned results. Each source in it gets a stable
number ([1], [2] ...) that the answer cites, so the user can always check where a fact came from.
Same pattern as app/personal/store.py: one SQLite file, one lock, parameterised queries only.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import sqlite3
import threading
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlsplit, urlunsplit

from app.core.logging import get_logger
from app.memory.base import scrub_secrets

logger = get_logger("research.store")

MAX_QUESTION_LENGTH = 2000
MAX_TITLE_LENGTH = 300
MAX_URL_LENGTH = 2048
MAX_NOTE_LENGTH = 2000
MAX_SOURCES_PER_SESSION = 60
MAX_LIST_LIMIT = 100

_SCHEMA = """
CREATE TABLE IF NOT EXISTS research_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    question TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL DEFAULT 'running'
);
CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES research_sessions(id) ON DELETE CASCADE,
    number INTEGER NOT NULL,
    url TEXT NOT NULL,
    title TEXT NOT NULL,
    source_type TEXT NOT NULL DEFAULT '',
    published TEXT NOT NULL DEFAULT '',
    retrieved_at TEXT NOT NULL,
    content_hash TEXT NOT NULL DEFAULT '',
    reliability TEXT NOT NULL DEFAULT '',
    UNIQUE (session_id, number)
);
CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES research_sessions(id) ON DELETE CASCADE,
    source_id INTEGER REFERENCES sources(id) ON DELETE CASCADE,
    text TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sources_session ON sources(session_id);
CREATE INDEX IF NOT EXISTS idx_notes_session ON notes(session_id);
"""


def _now() -> str:
    return dt.datetime.now().replace(microsecond=0).isoformat()


def _short(text: object, limit: int) -> str:
    value = " ".join(str(text or "").split())
    return value[:limit]


def content_hash(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8", "replace")).hexdigest()


def normalize_url(url: str) -> str:
    """The key used to spot the same source twice in one turn (fragment and trailing slash ignored)."""
    try:
        parts = urlsplit(str(url or "").strip())
    except ValueError:
        return str(url or "").strip()
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, parts.query, ""))


@dataclass(frozen=True)
class Source:
    number: int
    url: str
    title: str
    source_type: str = ""
    published: str = ""
    retrieved_at: str = ""
    content_hash: str = ""
    id: Optional[int] = None
    session_id: Optional[int] = None


@dataclass(frozen=True)
class ResearchSession:
    id: int
    question: str
    started_at: str
    finished_at: Optional[str]
    status: str
    source_count: int = 0


@dataclass(frozen=True)
class Note:
    id: int
    session_id: int
    source_id: Optional[int]
    text: str
    created_at: str


class ResearchStore:
    """Thread-safe storage of research sessions, their numbered sources and notes."""

    def __init__(self, db_path: str) -> None:
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock, self._conn:
            self._conn.execute("PRAGMA foreign_keys = ON")
            self._conn.executescript(_SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def backup_to(self, dest_path: str) -> None:
        dest = sqlite3.connect(dest_path)
        try:
            with self._lock:
                self._conn.backup(dest)
        finally:
            dest.close()

    # ---- Sessions ----------------------------------------------------------
    def start_session(self, question: str) -> int:
        clean = _short(scrub_secrets(str(question or "")), MAX_QUESTION_LENGTH) or "(no question)"
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT INTO research_sessions (question, started_at, status) VALUES (?, ?, 'running')",
                (clean, _now()),
            )
            return int(cur.lastrowid)

    def finish_session(self, session_id: int, status: str = "done") -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE research_sessions SET finished_at = ?, status = ? WHERE id = ?",
                (_now(), _short(status, 30) or "done", int(session_id)),
            )

    def _session_from_row(self, row: sqlite3.Row) -> ResearchSession:
        return ResearchSession(id=row["id"], question=row["question"], started_at=row["started_at"],
                               finished_at=row["finished_at"], status=row["status"],
                               source_count=int(row["source_count"]))

    _SESSION_SELECT = (
        "SELECT s.*, (SELECT COUNT(*) FROM sources WHERE session_id = s.id) AS source_count "
        "FROM research_sessions s "
    )

    def get_session(self, session_id: int) -> Optional[ResearchSession]:
        with self._lock:
            row = self._conn.execute(self._SESSION_SELECT + "WHERE s.id = ?", (int(session_id),)).fetchone()
        return self._session_from_row(row) if row else None

    def last_session(self) -> Optional[ResearchSession]:
        """The most recent session that has at least one source."""
        with self._lock:
            row = self._conn.execute(
                self._SESSION_SELECT + "WHERE EXISTS (SELECT 1 FROM sources WHERE session_id = s.id) "
                "ORDER BY s.id DESC LIMIT 1"
            ).fetchone()
        return self._session_from_row(row) if row else None

    def recent_sessions(self, limit: int = 10) -> list[ResearchSession]:
        limit = max(1, min(int(limit), MAX_LIST_LIMIT))
        with self._lock:
            rows = self._conn.execute(self._SESSION_SELECT + "ORDER BY s.id DESC LIMIT ?", (limit,)).fetchall()
        return [self._session_from_row(r) for r in rows]

    # ---- Sources -----------------------------------------------------------
    def add_source(self, session_id: int, number: int, url: str, title: str, source_type: str = "",
                   published: str = "", retrieved_at: str = "", digest: str = "") -> Source:
        values = (
            int(session_id), int(number), _short(url, MAX_URL_LENGTH), _short(title, MAX_TITLE_LENGTH) or url,
            _short(source_type, 60), _short(published, 40), retrieved_at or _now(), _short(digest, 64),
        )
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT INTO sources (session_id, number, url, title, source_type, published, retrieved_at, "
                "content_hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                values,
            )
            source_id = int(cur.lastrowid)
        return Source(number=values[1], url=values[2], title=values[3], source_type=values[4],
                      published=values[5], retrieved_at=values[6], content_hash=values[7],
                      id=source_id, session_id=values[0])

    def sources(self, session_id: int) -> list[Source]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM sources WHERE session_id = ? ORDER BY number", (int(session_id),)
            ).fetchall()
        return [Source(number=r["number"], url=r["url"], title=r["title"], source_type=r["source_type"],
                       published=r["published"], retrieved_at=r["retrieved_at"], content_hash=r["content_hash"],
                       id=r["id"], session_id=r["session_id"]) for r in rows]

    # ---- Notes (filled by the research orchestrator in Step 4) ---------------
    def add_note(self, session_id: int, text: str, source_id: Optional[int] = None) -> Note:
        clean = str(text or "").strip()[:MAX_NOTE_LENGTH]
        if not clean:
            raise ValueError("Note text cannot be empty.")
        created = _now()
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT INTO notes (session_id, source_id, text, created_at) VALUES (?, ?, ?, ?)",
                (int(session_id), source_id, clean, created),
            )
        return Note(id=int(cur.lastrowid), session_id=int(session_id), source_id=source_id, text=clean,
                    created_at=created)

    def notes(self, session_id: int) -> list[Note]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM notes WHERE session_id = ? ORDER BY id", (int(session_id),)
            ).fetchall()
        return [Note(id=r["id"], session_id=r["session_id"], source_id=r["source_id"], text=r["text"],
                     created_at=r["created_at"]) for r in rows]


class SourceLedger:
    """Numbers the sources of the current chat turn and saves them.

    The agent calls begin_turn() at the start of every turn. A session row is created only when the first source
    arrives, so turns without research leave no trace. The same URL always gets the same number within a turn.
    Numbering keeps working in memory even if the database cannot be written.
    """

    def __init__(self, store: Optional[ResearchStore] = None) -> None:
        self.store = store
        self._question = ""
        self._session_id: Optional[int] = None
        self._sources: list[Source] = []
        self._by_url: dict[str, int] = {}
        self._texts: dict[int, str] = {}  # first text seen per source (search snippet), in memory only

    def begin_turn(self, question: str) -> None:
        self._question = str(question or "")
        self._session_id = None
        self._sources = []
        self._by_url = {}
        self._texts = {}

    def text_for(self, number: int) -> str:
        return self._texts.get(number, "")

    @property
    def session_id(self) -> Optional[int]:
        return self._session_id

    @property
    def sources(self) -> list[Source]:
        return list(self._sources)

    @property
    def has_sources(self) -> bool:
        return bool(self._sources)

    def record(self, url: str, title: str, source_type: str = "", published: str = "", text: str = "") -> int:
        """Return the turn-wide number for this source, saving it the first time it is seen."""
        key = normalize_url(url)
        if key in self._by_url:
            return self._by_url[key]
        number = len(self._sources) + 1
        if number > MAX_SOURCES_PER_SESSION:
            return 0
        digest = content_hash(text) if text else ""
        source = Source(number=number, url=_short(url, MAX_URL_LENGTH), title=_short(title, MAX_TITLE_LENGTH) or url,
                        source_type=_short(source_type, 60), published=_short(published, 40),
                        retrieved_at=_now(), content_hash=digest)
        if self.store is not None:
            try:
                if self._session_id is None:
                    self._session_id = self.store.start_session(self._question)
                source = self.store.add_source(self._session_id, number, source.url, source.title,
                                               source.source_type, source.published, source.retrieved_at, digest)
            except sqlite3.Error as exc:
                logger.error("Could not save research source: %s", exc)
        self._sources.append(source)
        self._by_url[key] = number
        if text:
            self._texts[number] = text[:2000]
        return number

    def finish(self, status: str = "done") -> None:
        if self.store is not None and self._session_id is not None:
            try:
                self.store.finish_session(self._session_id, status)
            except sqlite3.Error as exc:
                logger.error("Could not finish research session: %s", exc)
