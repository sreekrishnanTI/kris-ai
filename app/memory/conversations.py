"""Past conversations, as saved by the Agent in persistent memory (category "conversation").

Each completed turn is stored as one record: "User: <message>\\nAssistant: <reply>".
This module reads them back for the chat window and to give the model recent context
after Kris restarts.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any, Optional

from app.providers.base import MAX_GENERATED_MESSAGE_LENGTH, InvalidRequestError, Message, MessageRole

CONVERSATION_CATEGORY = "conversation"
# After a restart the model gets the last few turns back, but only if they are recent:
# older context mostly confuses a small model and slows every answer.
RESTORE_TURNS = 3
RESTORE_MAX_AGE = dt.timedelta(hours=6)


@dataclass(frozen=True)
class Turn:
    created_at: str
    user: str
    assistant: str


def split_turn(content: str) -> Optional[tuple[str, str]]:
    user_part, sep, assistant = content.partition("\nAssistant: ")
    if not sep or not user_part.startswith("User: "):
        return None
    return user_part[len("User: "):], assistant


def recent_turns(persistent_memory: Any, limit: int = 25) -> list[Turn]:
    """The latest saved turns, oldest first."""
    if persistent_memory is None:
        return []
    records = persistent_memory.find_records(category=CONVERSATION_CATEGORY, limit=limit)
    turns = []
    for record in reversed(records):
        parts = split_turn(record.content)
        if parts:
            turns.append(Turn(str(record.created_at), *parts))
    return turns


def parse_time(value: Any) -> Optional[dt.datetime]:
    """A saved timestamp as an aware datetime (naive values are taken as this PC's local time)."""
    try:
        moment = dt.datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo is not None else moment.astimezone()


def restore_context(memory: Any, persistent_memory: Any, now: Optional[dt.datetime] = None,
                    since: Optional[dt.datetime] = None) -> int:
    """Put the last few recent turns back into the model's short-term memory; returns how many.

    Turns from before `since` (the last "New chat") are never brought back.
    """
    now = now or dt.datetime.now(dt.timezone.utc)
    restored = 0
    for turn in recent_turns(persistent_memory, limit=RESTORE_TURNS):
        created = parse_time(turn.created_at)
        if created is None:
            continue
        if now - created > RESTORE_MAX_AGE or (since is not None and created < since):
            continue
        try:
            user = Message(role=MessageRole.USER, content=turn.user)
            reply = Message(role=MessageRole.ASSISTANT, content=turn.assistant[:MAX_GENERATED_MESSAGE_LENGTH])
            memory.add_message(user)
            memory.add_message(reply)
        except InvalidRequestError:  # e.g. saved under an older, larger length limit
            continue
        restored += 1
    return restored


def forget_conversations(persistent_memory: Any, memory: Any) -> int:
    """Delete every saved conversation and clear the model's current context."""
    memory.clear()
    if persistent_memory is None:
        return 0
    return persistent_memory.delete_category(CONVERSATION_CATEGORY)
