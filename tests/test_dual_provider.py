"""Tests for two-model routing (tool model for actions, chat model for conversation)."""

from __future__ import annotations

import unittest
from typing import Any, Optional

from app.core.config import Settings
from app.providers.base import AIProvider, Message, MessageRole, ProviderResponse, ToolCallRequest
from app.providers.dual_provider import CHAT_ROUTE_NOTICE, DualModelProvider
from app.providers.ollama_provider import OllamaProvider
from app.providers.router import ProviderRouter

SETTINGS = Settings()
TOOLS = [{"name": "add_reminder", "description": "x", "input_schema": {"type": "object"}}]


class FakeProvider(AIProvider):
    def __init__(self, model: str, reply: ProviderResponse) -> None:
        super().__init__(model=model, settings=SETTINGS)
        self.reply = reply
        self.calls: list[tuple[list[Message], Optional[list[dict[str, Any]]]]] = []

    def generate_response(self, messages, tools=None):
        self.calls.append((messages, tools))
        return self.reply


def tool_call_reply() -> ProviderResponse:
    return ProviderResponse(
        content="",
        model="m",
        tool_calls=[ToolCallRequest(id="1", name="add_reminder", arguments={"text": "x", "when": "in 5 minutes"})],
    )


class TestDualModelProvider(unittest.TestCase):
    def setUp(self):
        self.system = Message(role=MessageRole.SYSTEM, content="base instructions")
        self.user = Message(role=MessageRole.USER, content="hello")

    def make(self, tool_reply: ProviderResponse):
        tool = FakeProvider("qwen", tool_reply)
        chat = FakeProvider("dolphin", ProviderResponse(content="chat answer", model="m"))
        return DualModelProvider(tool_provider=tool, chat_provider=chat, settings=SETTINGS), tool, chat

    def test_plain_chat_goes_to_chat_model_without_tools(self):
        dual, tool, chat = self.make(ProviderResponse(content="filtered draft", model="m"))
        result = dual.generate_response([self.system, self.user], tools=TOOLS)
        self.assertEqual(result.content, "chat answer")
        self.assertEqual(dual.last_model, "dolphin")
        sent_messages, sent_tools = chat.calls[0]
        self.assertIsNone(sent_tools)
        self.assertEqual(len(sent_messages), 2)  # notice merged, message count unchanged
        self.assertIn(CHAT_ROUTE_NOTICE, sent_messages[0].content)
        self.assertIn("base instructions", sent_messages[0].content)

    def test_tool_request_stays_with_tool_model(self):
        dual, tool, chat = self.make(tool_call_reply())
        result = dual.generate_response([self.system, self.user], tools=TOOLS)
        self.assertTrue(result.has_tool_calls)
        self.assertEqual(dual.last_model, "qwen")
        self.assertEqual(chat.calls, [])

    def test_reply_after_tool_result_comes_from_tool_model(self):
        dual, tool, chat = self.make(ProviderResponse(content="Reminder set for 18:20.", model="m"))
        tool_msg = Message(role=MessageRole.TOOL, content='{"success": true}', name="add_reminder")
        result = dual.generate_response([self.system, self.user, tool_msg], tools=TOOLS)
        self.assertEqual(result.content, "Reminder set for 18:20.")
        self.assertEqual(chat.calls, [])

    def test_no_tools_available_skips_tool_model(self):
        dual, tool, chat = self.make(tool_call_reply())
        dual.generate_response([self.user], tools=None)
        self.assertEqual(tool.calls, [])
        self.assertIn(CHAT_ROUTE_NOTICE, chat.calls[0][0][0].content)


class TestRouterWiring(unittest.TestCase):
    def test_single_model_when_tool_model_unset_or_same(self):
        for tool_model in (None, "dolphin-llama3:8b"):
            s = Settings(ai_provider="ollama", ai_model="dolphin-llama3:8b", ai_tool_model=tool_model)
            self.assertIsInstance(ProviderRouter.create_provider(settings=s), OllamaProvider)

    def test_dual_model_when_tool_model_set(self):
        s = Settings(ai_provider="ollama", ai_model="dolphin-llama3:8b", ai_tool_model="qwen3.5:2b-q4_K_M")
        provider = ProviderRouter.create_provider(settings=s)
        self.assertIsInstance(provider, DualModelProvider)
        self.assertEqual(provider.chat_provider.model, "dolphin-llama3:8b")
        self.assertEqual(provider.tool_provider.model, "qwen3.5:2b-q4_K_M")


if __name__ == "__main__":
    unittest.main()
