"""Base abstractions and domain models for KRIS AI persistent memory.

Defines the contract for persistent storage, allowing seamless evolution from
SQLite to PostgreSQL or vector databases without coupling the Agent to storage engines.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional


class MemoryCategory(str, Enum):
    """Categorical partition for stored memory records."""
    CONVERSATION = "conversation"
    USER_PREFERENCE = "user_preference"
    TASK = "task"
    SYSTEM = "system"


# Common sensitive patterns to scrub before saving into persistent storage
SECRET_PATTERNS = [
    re.compile(r"AIzaSy[A-Za-z0-9_-]{20,}", re.IGNORECASE),  # Google API key
    re.compile(r"sk-[A-Za-z0-9]{20,}", re.IGNORECASE),       # OpenAI / generic secret
    re.compile(r"Bearer\s+[A-Za-z0-9\._-]{20,}", re.IGNORECASE), # Bearer tokens
]


def scrub_secrets(text: str, custom_secrets: Optional[list[str]] = None) -> str:
    """Detect and sanitize sensitive tokens before persistent storage.
    
    Security Guarantee:
        Prevents API keys, auth tokens, and explicit secrets from being
        persisted to disk or database logs.
    """
    if not text or not isinstance(text, str):
        return ""

    sanitized = text
    # Scrub known regex token signatures
    for pattern in SECRET_PATTERNS:
        sanitized = pattern.sub("[REDACTED_SECRET]", sanitized)

    # Scrub caller-supplied secret values
    if custom_secrets:
        for secret in custom_secrets:
            if secret and isinstance(secret, str) and len(secret) >= 6:
                sanitized = sanitized.replace(secret, "[REDACTED_SECRET]")

    return sanitized


@dataclass(frozen=True)
class MemoryRecord:
    """Immutable persistent memory record."""
    id: str
    category: str
    content: str
    key: Optional[str] = None
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    updated_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    def to_dict(self) -> dict[str, Any]:
        """Convert record to a safe serializable dictionary."""
        return {
            "id": self.id,
            "category": self.category,
            "key": self.key,
            "content": self.content,
            "metadata": dict(self.metadata),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


class BasePersistentMemory(ABC):
    """Abstract Base Class for persistent memory backends.
    
    Decouples the core agent from specific database implementations (SQLite, Postgres, Vector).
    """

    @abstractmethod
    def store_record(
        self,
        category: str | MemoryCategory,
        content: str,
        key: Optional[str] = None,
        metadata: Optional[dict[str, Any]] = None,
    ) -> MemoryRecord:
        """Store a new record or update an existing keyed record."""
        pass

    @abstractmethod
    def get_record(self, record_id: str) -> Optional[MemoryRecord]:
        """Retrieve a record by unique ID."""
        pass

    @abstractmethod
    def find_records(
        self,
        category: Optional[str | MemoryCategory] = None,
        key: Optional[str] = None,
        query: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[MemoryRecord]:
        """Retrieve records matching query parameters with bounded limits."""
        pass

    @abstractmethod
    def delete_record(self, record_id: str) -> bool:
        """Delete a record by ID. Returns True if deleted, False if not found."""
        pass

    @abstractmethod
    def delete_category(self, category: str | MemoryCategory) -> int:
        """Delete all records in a category. Returns count of deleted records."""
        pass

    @abstractmethod
    def restore_record(self, record: MemoryRecord) -> None:
        """Restore a previously saved MemoryRecord into the store (used for transaction rollback)."""
        pass

    @abstractmethod
    def get_preference(self, key: str, default: Optional[str] = None) -> Optional[str]:
        """Retrieve a user preference by key."""
        pass

    @abstractmethod
    def set_preference(
        self, key: str, value: str, metadata: Optional[dict[str, Any]] = None
    ) -> MemoryRecord:
        """Store or update a user preference."""
        pass

    @abstractmethod
    def close(self) -> None:
        """Safely close database connections and release resources."""
        pass

    def get_status(self) -> dict[str, Any]:
        """Return safe, read-only status and storage metadata."""
        return {
            "backend": "unknown",
            "connected": False,
            "storage": "unknown",
            "record_count": 0,
        }
