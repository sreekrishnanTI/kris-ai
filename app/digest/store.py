"""SQLite storage and snapshot cache for Daily Digest in data/kris_digest.db."""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
import threading
from pathlib import Path
from typing import Optional

from app.digest.models import DigestItem, DigestReport, MarketIndex

SCHEMA = """
CREATE TABLE IF NOT EXISTS digest_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    generated_at TEXT NOT NULL,
    market_note TEXT NOT NULL,
    market_disclaimer TEXT NOT NULL,
    indices_json TEXT NOT NULL,
    error_notes_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS digest_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    snapshot_id INTEGER NOT NULL REFERENCES digest_snapshots(id) ON DELETE CASCADE,
    number INTEGER NOT NULL,
    section TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    source_name TEXT NOT NULL,
    url TEXT NOT NULL,
    published TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_digest_items_snap_num ON digest_items(snapshot_id, number);
"""


class DigestStore:
    """Manages SQLite caching of digest snapshots and item lookups."""

    def __init__(self, db_path: Optional[str] = None) -> None:
        if db_path is None:
            from app.core.config import resolve_data_dir

            db_path = str(resolve_data_dir() / "kris_digest.db")
        self.db_path = db_path
        self._lock = threading.Lock()
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock, self._conn:
            self._conn.executescript(SCHEMA)

    def save_digest(self, report: DigestReport) -> int:
        """Persist a new digest report snapshot and all its numbered items."""
        indices_data = [
            {
                "symbol": idx.symbol,
                "name": idx.name,
                "price": idx.price,
                "change": idx.change,
                "change_percent": idx.change_percent,
                "market_time": idx.market_time,
                "is_market_open": idx.is_market_open,
            }
            for idx in report.market_indices
        ]

        with self._lock, self._conn:
            cur = self._conn.execute(
                """
                INSERT INTO digest_snapshots (generated_at, market_note, market_disclaimer, indices_json, error_notes_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    report.generated_at,
                    report.market_note,
                    report.market_disclaimer,
                    json.dumps(indices_data),
                    json.dumps(report.error_notes),
                ),
            )
            snapshot_id = int(cur.lastrowid)

            for section, items in report.sections.items():
                for it in items:
                    self._conn.execute(
                        """
                        INSERT INTO digest_items (snapshot_id, number, section, title, summary, source_name, url, published)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            snapshot_id,
                            it.number,
                            section,
                            it.title,
                            it.summary,
                            it.source_name,
                            it.url,
                            it.published,
                        ),
                    )

        return snapshot_id

    def get_latest_digest(self) -> Optional[DigestReport]:
        """Retrieve the most recent cached digest report."""
        with self._lock, self._conn:
            cur = self._conn.execute("SELECT * FROM digest_snapshots ORDER BY id DESC LIMIT 1")
            row = cur.fetchone()
            if not row:
                return None

            snapshot_id = row["id"]
            indices_raw = json.loads(row["indices_json"])
            indices = [MarketIndex(**item) for item in indices_raw]
            error_notes = json.loads(row["error_notes_json"])

            item_cur = self._conn.execute(
                "SELECT * FROM digest_items WHERE snapshot_id = ? ORDER BY number ASC",
                (snapshot_id,),
            )
            sections: dict[str, list[DigestItem]] = {}
            for i_row in item_cur.fetchall():
                sec = i_row["section"]
                item = DigestItem(
                    number=i_row["number"],
                    section=sec,
                    title=i_row["title"],
                    summary=i_row["summary"],
                    source_name=i_row["source_name"],
                    url=i_row["url"],
                    published=i_row["published"],
                )
                sections.setdefault(sec, []).append(item)

            return DigestReport(
                generated_at=row["generated_at"],
                sections=sections,
                market_indices=indices,
                market_disclaimer=row["market_disclaimer"],
                market_note=row["market_note"],
                error_notes=error_notes,
            )

    def get_item_by_number(self, number: int) -> Optional[DigestItem]:
        """Look up an item by its digest number from the latest snapshot."""
        with self._lock, self._conn:
            snap_cur = self._conn.execute("SELECT id FROM digest_snapshots ORDER BY id DESC LIMIT 1")
            snap_row = snap_cur.fetchone()
            if not snap_row:
                return None

            snapshot_id = snap_row["id"]
            cur = self._conn.execute(
                "SELECT * FROM digest_items WHERE snapshot_id = ? AND number = ? LIMIT 1",
                (snapshot_id, number),
            )
            row = cur.fetchone()
            if not row:
                return None

            return DigestItem(
                number=row["number"],
                section=row["section"],
                title=row["title"],
                summary=row["summary"],
                source_name=row["source_name"],
                url=row["url"],
                published=row["published"],
            )

    def is_fresh(self, max_age_minutes: int) -> bool:
        """Check if the latest cached snapshot is younger than max_age_minutes."""
        with self._lock, self._conn:
            cur = self._conn.execute("SELECT generated_at FROM digest_snapshots ORDER BY id DESC LIMIT 1")
            row = cur.fetchone()
            if not row:
                return False

            try:
                gen_time = dt.datetime.fromisoformat(row["generated_at"])
                age = (dt.datetime.now(dt.timezone.utc) - gen_time).total_seconds() / 60.0
                return age < max_age_minutes
            except (ValueError, TypeError):
                return False

    def close(self) -> None:
        with self._lock:
            self._conn.close()
