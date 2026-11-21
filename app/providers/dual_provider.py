"""Two-model routing: a tool-capable model for actions, a chat model for conversation.

Each user turn is first offered to the tool model together with the tool list.
- If it requests a tool (save a reminder, list to-dos, ...), the tool model also
  writes the follow-up reply after the tool result, so actions are always done
  by the model that can actually perform them.
- If it answers without a tool, that draft is discarded and the chat model
  writes the real reply. The chat model never receives tools and is told it
  cannot save anything, so it cannot claim it did.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Optional

from app.core.config import Settings
from app.providers.base import AIProvider, Message, MessageRole, ProviderResponse

CHAT_ROUTE_NOTICE = (
    "For this reply you have no tools: nothing can be saved, scheduled or looked up. "
    "Never claim you saved a note, to-do or reminder. If the user asked for one, say it was not saved "
    "and suggest the commands /remind <text> @ <when>, /todo <text>, /note <text>."
)


def _with_chat_notice(messages: list[Message]) -> list[Message]:
    """Merge the notice into the leading system message so the message count stays within limits."""
    if messages and messages[0].role == MessageRole.SYSTEM:
        first = replace(messages[0], content=f"{messages[0].content}\n\n{CHAT_ROUTE_NOTICE}")
        return [first, *messages[1:]]
    return [Message(role=MessageRole.SYSTEM, content=CHAT_ROUTE_NOTICE), *messages]


class DualModelProvider(AIProvider):
    """Routes each turn between a tool model and a chat model."""

    def __init__(
        self,
        tool_provider: AIProvider,
        chat_provider: AIProvider,
        settings: Optional[Settings] = None,
    ) -> None:
        super().__init__(
            model=f"{chat_provider.model} (chat) + {tool_provider.model} (tools)",
            settings=settings,
        )
        self.tool_provider = tool_provider
        self.chat_provider = chat_provider
        self.timeout = getattr(chat_provider, "timeout", None)
        self.last_model: Optional[str] = None
        self.on_token = None  # set by the web app; only the chat model's reply is streamed

    def generate_response(
        self,
        messages: list[Message],
        tools: Optional[list[dict[str, Any]]] = None,
    ) -> ProviderResponse:
        self.validate_messages(messages)

        continuing_tool_turn = messages[-1].role == MessageRole.TOOL
        if tools or continuing_tool_turn:
            response = self.tool_provider.generate_response(messages, tools=tools)
            if response.has_tool_calls or continuing_tool_turn:
                self.last_model = self.tool_provider.model
                return response

        self.last_model = self.chat_provider.model
        if hasattr(self.chat_provider, "on_token"):
            self.chat_provider.on_token = self.on_token
        return self.chat_provider.generate_response(_with_chat_notice(messages), tools=None)

    def check_status(self) -> dict[str, Any]:
        return self.chat_provider.check_status()
