"""Pending confirmation store for cloud requests.

Nothing is sent to a cloud provider until explicitly confirmed once using its
short-lived token ID.
"""

from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

from app.cloud.context import CloudPreview
from app.providers.base import Message

DEFAULT_PENDING_TTL_SECONDS = 300.0  # 5 minutes
DEFAULT_MAX_PENDING = 5


@dataclass(frozen=True)
class PendingCloudRequest:
    id: str
    question: str
    messages: list[Message]
    preview: Optional[CloudPreview]
    created_at: float


class PendingCloudRequests:
    """Thread-safe in-memory store for unconfirmed /deep requests."""

    def __init__(
        self,
        ttl_seconds: float = DEFAULT_PENDING_TTL_SECONDS,
        max_pending: int = DEFAULT_MAX_PENDING,
        clock: Optional[Callable[[], float]] = None,
    ) -> None:
        self._ttl = max(1.0, float(ttl_seconds))
        self._max_pending = max(1, int(max_pending))
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._items: dict[str, PendingCloudRequest] = {}

    def _prune_expired(self, now: float) -> None:
        expired = [
            req_id
            for req_id, req in self._items.items()
            if (now - req.created_at) >= self._ttl
        ]
        for req_id in expired:
            del self._items[req_id]

    def create(
        self,
        question: str,
        messages: list[Message],
        preview: Optional[CloudPreview] = None,
    ) -> str:
        """Create a pending request and return its URL-safe confirmation ID."""
        with self._lock:
            now = self._clock()
            self._prune_expired(now)
            while len(self._items) >= self._max_pending:
                oldest_id = next(iter(self._items))
                del self._items[oldest_id]

            req_id = secrets.token_urlsafe(16)
            self._items[req_id] = PendingCloudRequest(
                id=req_id,
                question=question,
                messages=list(messages),
                preview=preview,
                created_at=now,
            )
            return req_id

    def get(self, req_id: str) -> Optional[PendingCloudRequest]:
        """Peek at a pending request if it exists and has not expired."""
        if not req_id or not isinstance(req_id, str):
            return None
        with self._lock:
            self._prune_expired(self._clock())
            return self._items.get(req_id)

    def confirm(self, req_id: str) -> Optional[PendingCloudRequest]:
        """Consume a pending request once; returns None if missing, expired, or already used."""
        if not req_id or not isinstance(req_id, str):
            return None
        with self._lock:
            self._prune_expired(self._clock())
            return self._items.pop(req_id, None)

    def cancel(self, req_id: str) -> bool:
        """Cancel a pending request; returns True if it existed."""
        if not req_id or not isinstance(req_id, str):
            return False
        with self._lock:
            self._prune_expired(self._clock())
            return self._items.pop(req_id, None) is not None
