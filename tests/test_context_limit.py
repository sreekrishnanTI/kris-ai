"""The request sent to the AI never exceeds the provider's message limit, even with full memory."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.core.agent import Agent
from app.core.config import Settings
from app.memory.persistent import SQLitePersistentMemory
from app.memory.short_term import ShortTermMemory
from app.providers.base import Message, MessageRole
from app.providers.mock_provider import MockProvider


class TestContextLimit(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = Settings(ai_provider="mock", ai_model="mock-v1")
        self.memory = ShortTermMemory(settings=self.settings)
        self.persistent = SQLitePersistentMemory(db_path=str(Path(self.tmp.name) / "m.db"))
        self.agent = Agent(provider=MockProvider(settings=self.settings), memory=self.memory,
                           settings=self.settings, persistent_memory=self.persistent)

    def tearDown(self):
        self.agent.close()
        self.tmp.cleanup()

    def _fill(self):
        limit = self.settings.max_short_term_messages
        for i in range(limit // 2):
            self.memory.add_message(Message(role=MessageRole.USER, content=f"question {i}"))
            self.memory.add_message(Message(role=MessageRole.ASSISTANT, content=f"answer {i}"))
        self.assertEqual(len(self.memory.get_messages()), limit)

    def test_full_memory_still_fits(self):
        self._fill()
        context = self.agent.build_context("next question")
        self.assertLessEqual(len(context), self.settings.max_short_term_messages)
        self.assertEqual(context[0].role, MessageRole.SYSTEM)
        self.assertEqual(context[1].role, MessageRole.USER)  # never starts with an orphaned reply
        self.assertEqual(context[-1].content, "answer 9")  # newest messages are kept

    def test_turn_with_full_memory_succeeds(self):
        self._fill()
        response = self.agent.process("hello again")
        self.assertTrue(response.success, response.error)


if __name__ == "__main__":
    unittest.main()
