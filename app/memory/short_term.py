"""Short-term conversation memory subsystem for KRIS AI.

Provides bounded, in-process FIFO history for conversation context,
ensuring strict encapsulation, DoS boundary enforcement, and zero secret leakage.
"""

from __future__ import annotations

from collections import deque
from typing import Any, Optional

from app.core.config import Settings, get_settings
from app.providers.base import (
    MAX_GENERATED_MESSAGE_LENGTH,
    InvalidRequestError,
    Message,
    MessageRole,
)


class ShortTermMemory:
    """Bounded, in-process First-In-First-Out (FIFO) conversation memory buffer.
    
    Thread-Safety Notice:
        This implementation is intentionally single-threaded for Phase 1 CLI execution.
        It does not employ concurrency locks. If multi-threaded background workers
        or asynchronous task runners are integrated in future phases, explicit
        synchronization (e.g. threading.Lock) will be required.

    Security Boundaries:
        - Bounded Capacity: Strictly capped at max_messages to prevent memory exhaustion (DoS).
        - Payload Validation: Rejects messages exceeding the configured max_input_length.
        - Encapsulation: Returns immutable snapshots (tuple) to prevent external state tampering.
        - Privacy Defense: Repr hides message contents to prevent log leaks.
    """

    def __init__(
        self,
        settings: Optional[Settings] = None,
        max_messages: Optional[int] = None,
    ) -> None:
        self._settings = settings or get_settings()
        
        # Determine capacity from parameter or configuration
        configured_max = (
            max_messages if max_messages is not None else self._settings.max_short_term_messages
        )
        if not isinstance(configured_max, int) or configured_max < 1:
            raise InvalidRequestError(
                f"max_messages must be an integer >= 1 (got {configured_max!r})."
            )
        
        self._max_messages: int = configured_max
        # collections.deque with maxlen provides O(1) bounded FIFO eviction
        self._buffer: deque[Message] = deque(maxlen=self._max_messages)

    @property
    def max_messages(self) -> int:
        """The maximum number of messages this buffer will retain before FIFO eviction."""
        return self._max_messages

    @property
    def count(self) -> int:
        """Current number of messages stored in the buffer."""
        return len(self._buffer)

    @property
    def is_empty(self) -> bool:
        """Check if memory buffer has zero messages."""
        return len(self._buffer) == 0

    @property
    def is_full(self) -> bool:
        """Check if memory buffer has reached maximum capacity."""
        return len(self._buffer) == self._max_messages

    def add_message(self, message: Message) -> None:
        """Add a validated Message to the memory buffer.
        
        If the buffer is at capacity, the oldest message is automatically evicted (FIFO).
        
        Raises:
            InvalidRequestError: If message is not a valid Message instance or exceeds limits.
        """
        if not isinstance(message, Message):
            raise InvalidRequestError(
                f"Expected Message instance, got {type(message).__name__}."
            )

        max_len = (
            self._settings.max_input_length
            if message.role == MessageRole.USER
            else MAX_GENERATED_MESSAGE_LENGTH
        )
        if len(message.content) > max_len:
            raise InvalidRequestError(
                f"Message content ({len(message.content)} chars) exceeds maximum allowed length ({max_len} chars)."
            )

        self._buffer.append(message)

    def add_user_message(self, content: str, name: Optional[str] = None) -> None:
        """Convenience method to construct, validate, and append a user message."""
        self.add_message(Message(role=MessageRole.USER, content=content, name=name))

    def add_assistant_message(self, content: str, name: Optional[str] = None) -> None:
        """Convenience method to construct, validate, and append an assistant message."""
        self.add_message(Message(role=MessageRole.ASSISTANT, content=content, name=name))

    def add_system_message(self, content: str, name: Optional[str] = None) -> None:
        """Convenience method to construct, validate, and append a system message."""
        self.add_message(Message(role=MessageRole.SYSTEM, content=content, name=name))

    def get_messages(self) -> tuple[Message, ...]:
        """Return an immutable snapshot of all current messages in chronological order.
        
        Returns:
            tuple[Message, ...]: Immutable tuple preventing external mutation of the buffer.
        """
        return tuple(self._buffer)

    def clear(self) -> None:
        """Erase all messages from the conversation buffer."""
        self._buffer.clear()

    def to_dicts(self) -> list[dict[str, Any]]:
        """Export conversation history as provider-compatible dictionaries.
        
        Returns a new list of newly constructed dictionaries to prevent reference leakage.
        """
        return [msg.to_dict() for msg in self._buffer]

    def restore(self, messages: tuple[Message, ...] | list[Message] | deque[Message]) -> None:
        """Restore the memory buffer to an exact previous snapshot of messages.

        Guarantees:
            - Validates entire snapshot before modifying the internal live buffer.
            - Rejects non-sequence types or items that are not Message instances.
            - Replaces buffer atomically with the validated snapshot.

        Raises:
            InvalidRequestError: If messages is not a sequence or contains non-Message elements.
        """
        if not isinstance(messages, (tuple, list, deque)):
            raise InvalidRequestError(
                f"Expected sequence of Message instances, got {type(messages).__name__}."
            )

        validated: list[Message] = []
        max_len = self._settings.max_input_length
        for idx, item in enumerate(messages):
            if not isinstance(item, Message):
                raise InvalidRequestError(
                    f"Item at index {idx} is not a Message instance (got {type(item).__name__})."
                )
            if len(item.content) > max_len:
                raise InvalidRequestError(
                    f"Item at index {idx} exceeds maximum allowed length ({len(item.content)} > {max_len})."
                )
            validated.append(item)

        # Atomically replace buffer contents only after complete validation
        self._buffer.clear()
        for item in validated:
            self._buffer.append(item)

    def __len__(self) -> int:
        return len(self._buffer)

    def __repr__(self) -> str:
        """Safe representation hiding conversation contents to prevent accidental log leakage."""
        return f"ShortTermMemory(count={len(self._buffer)}, max_messages={self._max_messages})"
