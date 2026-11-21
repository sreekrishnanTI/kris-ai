"""Persistent memory tools for KRIS AI.

Integrates BasePersistentMemory with the BaseTool autonomy hierarchy:
- SetUserPreferenceTool: Level 1 (Safe Action - persists user preference)
- RecallMemoryTool: Level 0 (Observe - search past memories)
"""

from __future__ import annotations

import re
from typing import Any

from app.memory.base import BasePersistentMemory, MemoryCategory
from app.tools.base import AutonomyLevel, BaseTool, ToolValidationError

MAX_RECALL_CHARS = 800
_STOP_WORDS = {"the", "and", "for", "what", "did", "you", "about", "tell", "told", "said", "say", "with",
               "that", "this", "was", "are", "have", "has", "from", "your", "my", "me", "when", "where"}


class SetUserPreferenceTool(BaseTool):
    """Level 1 Tool: Saves or updates a user preference in durable persistent memory."""

    def __init__(self, persistent_memory: BasePersistentMemory) -> None:
        super().__init__(
            name="set_user_preference",
            description="Store or update a durable user preference (e.g. preferred name, editor, theme, language).",
            autonomy_level=AutonomyLevel.LEVEL_1,
            input_schema={
                "type": "object",
                "properties": {
                    "key": {"type": "string", "maxLength": 100},
                    "value": {"type": "string", "maxLength": 500},
                },
                "required": ["key", "value"],
                "additionalProperties": False,
            },
        )
        self.memory = persistent_memory

    def _run(self, arguments: dict[str, Any]) -> dict[str, Any]:
        key = str(arguments.get("key", "")).strip()
        value = str(arguments.get("value", "")).strip()

        if not key or not value:
            raise ToolValidationError("Both 'key' and 'value' must be non-empty strings.")

        record = self.memory.set_preference(key, value)
        return {
            "status": "stored",
            "key": record.key,
            "value": record.content,
            "updated_at": record.updated_at,
        }


class RecallMemoryTool(BaseTool):
    """Level 0 Tool: Searches persistent memory for past conversations, tasks, or preferences."""

    def __init__(self, persistent_memory: BasePersistentMemory) -> None:
        super().__init__(
            name="recall_memory",
            description=(
                "Search earlier conversations with the user and other saved memories by keyword. Use it when "
                "the user asks what they told you before (e.g. 'what did I say about my car?')."
            ),
            autonomy_level=AutonomyLevel.LEVEL_0,
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "maxLength": 200},
                    "category": {"type": "string", "maxLength": 50},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 50},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        )
        self.memory = persistent_memory

    def _run(self, arguments: dict[str, Any]) -> dict[str, Any]:
        query = str(arguments.get("query", "")).strip()
        cat_str = arguments.get("category")
        limit = int(arguments.get("limit", 10))
        category = cat_str if cat_str else None

        records = self.memory.find_records(category=category, query=query if query else None, limit=limit)
        words = [w for w in re.findall(r"\w+", query.lower()) if len(w) > 2 and w not in _STOP_WORDS]
        if not records and len(words) > 1:
            # No exact phrase match: rank records by how many of the query's words they contain
            hits: dict[str, tuple[int, Any]] = {}
            for word in words[:6]:
                for r in self.memory.find_records(category=category, query=word, limit=50):
                    hits[r.id] = (hits.get(r.id, (0, r))[0] + 1, r)
            ranked = sorted(hits.values(), key=lambda h: (h[0], h[1].created_at), reverse=True)
            records = [r for _, r in ranked[:limit]]

        return {
            "query": query,
            "count": len(records),
            "records": [
                {
                    "id": r.id,
                    "category": r.category,
                    "key": r.key,
                    # Long answers (e.g. document summaries) are shortened to keep the model's context small
                    "content": r.content if len(r.content) <= MAX_RECALL_CHARS else r.content[:MAX_RECALL_CHARS] + "...",
                    "created_at": r.created_at,
                }
                for r in records
            ],
        }
