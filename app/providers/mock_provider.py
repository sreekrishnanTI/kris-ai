"""Deterministic, offline mock AI provider for KRIS AI.

Used for baseline testing, architectural validation, and offline development
without external network calls, API keys, or cloud dependencies.
"""

from __future__ import annotations

from typing import Any, Optional
import re

from app.core.config import Settings
from app.providers.base import (
    AIProvider,
    Message,
    MessageRole,
    ProviderResponse,
)


class MockProvider(AIProvider):
    """Deterministic, offline mock AI provider.
    
    Security & Design Guarantees:
    - Never executes OS commands or subprocesses.
    - Never accesses filesystem or network sockets.
    - Requires zero API keys or external secrets.
    - Returns clearly designated mock responses without pretending to be a real LLM.
    """

    def __init__(
        self,
        model: str = "mock-v1",
        settings: Optional[Settings] = None,
        custom_prefix: str = "[MOCK]",
    ) -> None:
        super().__init__(model=model, settings=settings)
        self.custom_prefix = custom_prefix
        self.call_count: int = 0
        self.last_messages: Optional[list[Message]] = None

    def generate_response(
        self,
        messages: list[Message],
        tools: Optional[list[dict[str, Any]]] = None,
    ) -> ProviderResponse:
        """Generate a deterministic mock response from the message sequence.
        
        Validates messages against DoS limits and echoes the last user message.
        """
        # Validate input against boundaries and schema
        self.validate_messages(messages)

        self.call_count += 1
        self.last_messages = list(messages)

        # Locate the most recent user message
        last_user_message: Optional[Message] = None
        for msg in reversed(messages):
            if msg.role == MessageRole.USER:
                last_user_message = msg
                break

        # Check if there is a system message with persistent memory context
        pref_name = None
        for msg in messages:
            if msg.role == MessageRole.SYSTEM and "preferred_name:" in msg.content:
                match = re.search(r"preferred_name:\s*([^\n\r]+)", msg.content)
                if match:
                    pref_name = match.group(1).strip()
                    break

        if last_user_message:
            if pref_name and re.search(r"\b(my\s+(?:preferred\s+)?name|who\s+am\s+i)\b", last_user_message.content, re.IGNORECASE):
                reply_text = f"{self.custom_prefix} Your preferred name is {pref_name}."
            else:
                reply_text = f"{self.custom_prefix} I received your message: {last_user_message.content}"
        else:
            # Fallback if sequence only contained system/assistant messages
            reply_text = f"{self.custom_prefix} System context received ({len(messages)} messages)."

        return ProviderResponse(
            content=reply_text,
            model=self.model,
            finish_reason="stop",
            usage={
                "prompt_tokens": len(messages),
                "completion_tokens": len(reply_text.split()),
            },
        )

    def check_status(self) -> dict[str, Any]:
        """Return mock provider configuration and reachability status."""
        return {
            "configured": True,
            "configuration_status": "configured (in-memory mock)",
            "reachability_status": "ready (offline test double)",
        }

