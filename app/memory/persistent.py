"""SQLite persistent memory implementation for KRIS AI.

Uses Python's standard library sqlite3 to store partitioned records
(conversations, user preferences, tasks, system metadata) with strict bounds,
secret scrubbing, and zero external database dependencies.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from app.memory.base import (
    BasePersistentMemory,
    MemoryCategory,
    MemoryRecord,
    scrub_secrets,
)

MAX_RETRIEVAL_LIMIT = 200
MAX_CONTENT_LENGTH = 50_000


class PersistentMemoryError(Exception):
    """Base exception for persistent memory errors."""
    pass


class SQLitePersistentMemory(BasePersistentMemory):
    """SQLite-backed implementation of BasePersistentMemory.
    
    Security & Architecture Guarantees:
    - Zero third-party dependencies (uses Python standard library sqlite3).
    - Parameterized queries (? placeholder) everywhere to prevent SQL injection.
    - Automatic secret scrubbing on all stored content and metadata.
    - Enforces hard payload size and retrieval limit bounds.
    - Categorical partitioning (conversation, user_preference, task, system).
    """

    def __init__(
        self,
        db_path: Optional[str | Path] = None,
        custom_secrets: Optional[list[str]] = None,
    ) -> None:
        """Initialize SQLite persistent memory.
        
        Args:
            db_path: Filepath for the SQLite database, or ':memory:' for ephemeral in-memory storage.
            custom_secrets: Optional list of secret tokens to scrub before writing to disk.
        """
        self.db_path_str = str(db_path) if db_path is not None else ":memory:"
        self._custom_secrets = custom_secrets or []

        # If a real file path is provided, ensure its parent directory exists
        if self.db_path_str != ":memory:":
            target_path = Path(self.db_path_str).resolve()
            target_path.parent.mkdir(parents=True, exist_ok=True)
            self.db_path_str = str(target_path)

        self._conn = sqlite3.connect(self.db_path_str, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._initialize_schema()

    def _initialize_schema(self) -> None:
        """Create tables and performance indexes if they do not exist."""
        with self._conn:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS memory_records (
                    id TEXT PRIMARY KEY,
                    category TEXT NOT NULL,
                    key TEXT,
                    content TEXT NOT NULL,
                    metadata TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_records_category ON memory_records(category);"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_records_key ON memory_records(key);"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_records_created ON memory_records(created_at);"
            )

    def _row_to_record(self, row: sqlite3.Row) -> MemoryRecord:
        """Convert a SQLite row into an immutable MemoryRecord."""
        try:
            meta = json.loads(row["metadata"])
        except Exception:
            meta = {}

        return MemoryRecord(
            id=row["id"],
            category=row["category"],
            key=row["key"],
            content=row["content"],
            metadata=meta,
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def store_record(
        self,
        category: str | MemoryCategory,
        content: str,
        key: Optional[str] = None,
        metadata: Optional[dict[str, Any]] = None,
    ) -> MemoryRecord:
        """Store a record or update an existing keyed record with sanitized content."""
        if not content or not isinstance(content, str):
            raise PersistentMemoryError("Record content must be a non-empty string.")

        if len(content) > MAX_CONTENT_LENGTH:
            raise PersistentMemoryError(
                f"Record content exceeds maximum allowed length of {MAX_CONTENT_LENGTH} characters."
            )

        cat_str = category.value if isinstance(category, MemoryCategory) else str(category).strip().lower()
        now_iso = datetime.now(timezone.utc).isoformat()

        # Scrub secrets from content and string metadata
        clean_content = scrub_secrets(content, self._custom_secrets)
        clean_meta = metadata or {}
        serialized_meta = json.dumps(clean_meta, default=str)
        serialized_meta = scrub_secrets(serialized_meta, self._custom_secrets)

        with self._conn:
            # If key is provided in category, check if an existing record should be updated
            if key:
                cur = self._conn.execute(
                    "SELECT id, created_at FROM memory_records WHERE category = ? AND key = ? LIMIT 1",
                    (cat_str, key),
                )
                existing = cur.fetchone()
                if existing:
                    rec_id = existing["id"]
                    created_at = existing["created_at"]
                    self._conn.execute(
                        """
                        UPDATE memory_records
                        SET content = ?, metadata = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (clean_content, serialized_meta, now_iso, rec_id),
                    )
                    return MemoryRecord(
                        id=rec_id,
                        category=cat_str,
                        key=key,
                        content=clean_content,
                        metadata=json.loads(serialized_meta),
                        created_at=created_at,
                        updated_at=now_iso,
                    )

            rec_id = f"rec_{uuid.uuid4().hex[:12]}"
            self._conn.execute(
                """
                INSERT INTO memory_records (id, category, key, content, metadata, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (rec_id, cat_str, key, clean_content, serialized_meta, now_iso, now_iso),
            )

        return MemoryRecord(
            id=rec_id,
            category=cat_str,
            key=key,
            content=clean_content,
            metadata=json.loads(serialized_meta),
            created_at=now_iso,
            updated_at=now_iso,
        )

    def get_record(self, record_id: str) -> Optional[MemoryRecord]:
        """Retrieve a record by unique ID."""
        if not record_id or not isinstance(record_id, str):
            return None

        cur = self._conn.execute(
            "SELECT * FROM memory_records WHERE id = ? LIMIT 1",
            (record_id.strip(),),
        )
        row = cur.fetchone()
        return self._row_to_record(row) if row else None

    def find_records(
        self,
        category: Optional[str | MemoryCategory] = None,
        key: Optional[str] = None,
        query: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[MemoryRecord]:
        """Query records with bounded limits, offset, and optional substring filtering."""
        bounded_limit = max(1, min(limit, MAX_RETRIEVAL_LIMIT))
        bounded_offset = max(0, offset)

        clauses: list[str] = []
        params: list[Any] = []

        if category:
            cat_str = category.value if isinstance(category, MemoryCategory) else str(category).strip().lower()
            clauses.append("category = ?")
            params.append(cat_str)

        if key:
            clauses.append("key = ?")
            params.append(key.strip())

        if query:
            q_pat = f"%{query.strip()}%"
            clauses.append("(content LIKE ? OR key LIKE ?)")
            params.extend([q_pat, q_pat])

        where_stmt = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM memory_records {where_stmt} ORDER BY created_at DESC LIMIT ? OFFSET ?"
        params.extend([bounded_limit, bounded_offset])

        cur = self._conn.execute(sql, params)
        return [self._row_to_record(row) for row in cur.fetchall()]

    def delete_record(self, record_id: str) -> bool:
        """Delete a record by ID."""
        if not record_id:
            return False

        with self._conn:
            cur = self._conn.execute(
                "DELETE FROM memory_records WHERE id = ?",
                (record_id.strip(),),
            )
            return cur.rowcount > 0

    def delete_category(self, category: str | MemoryCategory) -> int:
        """Delete all records within a category."""
        cat_str = category.value if isinstance(category, MemoryCategory) else str(category).strip().lower()
        with self._conn:
            cur = self._conn.execute(
                "DELETE FROM memory_records WHERE category = ?",
                (cat_str,),
            )
            return cur.rowcount

    def restore_record(self, record: MemoryRecord) -> None:
        """Restore a previously saved MemoryRecord into the store (used for transaction rollback)."""
        if not isinstance(record, MemoryRecord):
            raise PersistentMemoryError("Expected MemoryRecord instance.")

        serialized_meta = json.dumps(record.metadata, default=str)
        with self._conn:
            # Check if record with this ID exists
            cur = self._conn.execute(
                "SELECT id FROM memory_records WHERE id = ? LIMIT 1",
                (record.id,),
            )
            if cur.fetchone():
                self._conn.execute(
                    """
                    UPDATE memory_records
                    SET category = ?, key = ?, content = ?, metadata = ?, created_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (record.category, record.key, record.content, serialized_meta, record.created_at, record.updated_at, record.id),
                )
            else:
                self._conn.execute(
                    """
                    INSERT INTO memory_records (id, category, key, content, metadata, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (record.id, record.category, record.key, record.content, serialized_meta, record.created_at, record.updated_at),
                )

    def get_preference(self, key: str, default: Optional[str] = None) -> Optional[str]:
        """Retrieve user preference string by key."""
        if not key:
            return default

        records = self.find_records(category=MemoryCategory.USER_PREFERENCE, key=key.strip(), limit=1)
        return records[0].content if records else default

    def set_preference(
        self, key: str, value: str, metadata: Optional[dict[str, Any]] = None
    ) -> MemoryRecord:
        """Store or update a user preference."""
        if not key or not key.strip():
            raise PersistentMemoryError("Preference key cannot be empty.")

        return self.store_record(
            category=MemoryCategory.USER_PREFERENCE,
            content=value,
            key=key.strip(),
            metadata=metadata,
        )

    def backup_to(self, dest_path: str | Path) -> None:
        """Write a consistent copy of the database to dest_path (safe while in use)."""
        dest = sqlite3.connect(str(dest_path))
        try:
            self._conn.backup(dest)
        finally:
            dest.close()

    def close(self) -> None:
        """Safely close SQLite connection."""
        if self._conn:
            self._conn.close()

    def get_status(self) -> dict[str, Any]:
        """Return safe, read-only status and storage metadata without mutating memory."""
        record_count = 0
        is_connected = False
        try:
            if self._conn:
                cur = self._conn.execute("SELECT COUNT(*) FROM memory_records")
                row = cur.fetchone()
                if row:
                    record_count = int(row[0])
                is_connected = True
        except Exception:
            is_connected = False

        display_path = self.db_path_str
        if display_path != ":memory:":
            try:
                p = Path(display_path)
                try:
                    display_path = str(p.relative_to(Path.cwd()))
                except ValueError:
                    display_path = p.name
            except Exception:
                display_path = "sqlite.db"
        else:
            display_path = ":memory: (ephemeral)"

        return {
            "backend": "sqlite",
            "connected": is_connected,
            "storage": display_path,
            "record_count": record_count,
        }

    def __enter__(self) -> SQLitePersistentMemory:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()
