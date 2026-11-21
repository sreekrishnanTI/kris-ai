"""Integration tests verifying persistent memory wiring into the normal application runtime."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest

from app.core.agent import Agent
from app.core.config import Settings
from app.main import create_agent
from app.memory.base import MemoryCategory
from app.memory.persistent import SQLitePersistentMemory
from app.providers.base import MessageRole
from app.providers.mock_provider import MockProvider


class TestRuntimePersistentMemoryWiring(unittest.TestCase):
    """Test suite proving persistent memory is wired into bootstrap, Agent, and survives restarts."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp_dir.name) / "test_runtime_memory.db")
        self.settings = Settings(
            ai_provider="mock",
            ai_model="mock-v1",
            memory_backend="sqlite",
            memory_db_path=self.db_path,
        )

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    # 1. Bootstrap Wiring Verification
    def test_create_agent_wires_persistent_memory(self) -> None:
        """Verify create_agent() instantiates and injects SQLitePersistentMemory."""
        agent = create_agent(settings=self.settings)
        try:
            self.assertIsNotNone(agent.persistent_memory)
            self.assertIsInstance(agent.persistent_memory, SQLitePersistentMemory)
            self.assertTrue(Path(self.db_path).exists())

            # Verify memory tools are registered in the agent's tool registry
            self.assertTrue(agent.tool_registry.has("set_user_preference"))
            self.assertTrue(agent.tool_registry.has("recall_memory"))
        finally:
            agent.close()

    # 2. End-to-End Session Persistence & Restart Test (Session 1 -> Exit -> Session 2)
    def test_conversation_and_preference_persist_across_restarts(self) -> None:
        """Verify durable information survives process/agent restart and is retrieved via context."""
        # =====================================================================
        # SESSION 1: User introduces name and finishes session
        # =====================================================================
        agent_session_1 = create_agent(settings=self.settings)
        try:
            response_1 = agent_session_1.process("My preferred name is KRISGON.")
            self.assertTrue(response_1.success)

            # Check persistent memory contains user preference
            stored_pref = agent_session_1.persistent_memory.get_preference("preferred_name")
            self.assertEqual(stored_pref, "KRISGON")

            # Check conversation turn is persisted
            records = agent_session_1.persistent_memory.find_records(category=MemoryCategory.CONVERSATION)
            self.assertTrue(len(records) >= 1)
            self.assertIn("KRISGON", records[0].content)
        finally:
            # Cleanly close session 1 (simulating process exit)
            agent_session_1.close()

        # =====================================================================
        # SESSION 2: New Agent instance starts with fresh short-term memory
        # =====================================================================
        agent_session_2 = create_agent(settings=self.settings)
        try:
            # The recent turn from session 1 is restored as context (v0.6), nothing more
            restored = agent_session_2.memory.get_messages()
            self.assertEqual([m.role for m in restored], [MessageRole.USER, MessageRole.ASSISTANT])
            self.assertEqual(restored[0].content, "My preferred name is KRISGON.")

            # Verify persistent store still holds the durable record from session 1
            retrieved_pref = agent_session_2.persistent_memory.get_preference("preferred_name")
            self.assertEqual(retrieved_pref, "KRISGON")

            # Verify context construction builds context from persistent memory
            built_context = agent_session_2.build_context("Who am I?")
            self.assertTrue(any(msg.role == MessageRole.SYSTEM for msg in built_context))

            system_msg = next(msg for msg in built_context if msg.role == MessageRole.SYSTEM)
            self.assertIn("USER PREFERENCES:", system_msg.content)
            self.assertIn("preferred_name: KRISGON", system_msg.content)

            # Query the agent about the user's name
            response_2 = agent_session_2.process("Who am I? What is my preferred name?")
            self.assertTrue(response_2.success)
            self.assertIn("KRISGON", response_2.content)
        finally:
            agent_session_2.close()

    # 3. Tool-driven Memory Storage & Recall
    def test_tool_driven_preference_and_recall(self) -> None:
        """Verify memory tools allow setting and recalling information through ToolRegistry."""
        agent = create_agent(settings=self.settings)
        try:
            # Set preference via tool
            res_set = agent.tool_registry.execute(
                "set_user_preference",
                arguments={"key": "theme", "value": "dark"},
                scope=agent.scope,
            )
            self.assertTrue(res_set.success)
            self.assertEqual(agent.persistent_memory.get_preference("theme"), "dark")

            # Recall via tool
            res_recall = agent.tool_registry.execute(
                "recall_memory",
                arguments={"query": "theme"},
                scope=agent.scope,
            )
            self.assertTrue(res_recall.success)
            self.assertTrue(len(res_recall.data.get("records", [])) >= 1)
            self.assertEqual(res_recall.data["records"][0]["key"], "theme")
        finally:
            agent.close()

    # 4. Safe Default Fallback
    def test_default_database_location_fallback(self) -> None:
        """Verify agent creation works safely without explicit memory_db_path."""
        default_settings = Settings(
            ai_provider="mock",
            ai_model="mock-v1",
            memory_backend="sqlite",
            memory_db_path=None,
        )
        agent = create_agent(settings=default_settings)
        try:
            self.assertIsNotNone(agent.persistent_memory)
            self.assertIsInstance(agent.persistent_memory, SQLitePersistentMemory)
        finally:
            agent.close()


if __name__ == "__main__":
    unittest.main()
