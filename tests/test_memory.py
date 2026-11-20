"""Unit and security tests for ShortTermMemory subsystem."""

import unittest

from app.core.config import Settings
from app.memory.short_term import ShortTermMemory
from app.providers.base import (
    InvalidRequestError,
    Message,
    MessageRole,
)


class TestShortTermMemory(unittest.TestCase):
    """Test suite covering ShortTermMemory FIFO behavior, boundaries, encapsulation, and security."""

    def setUp(self) -> None:
        """Create fresh isolated settings and memory instance with low capacity for testing."""
        self.settings = Settings(
            max_short_term_messages=3,
            max_input_length=50,
        )
        self.memory = ShortTermMemory(settings=self.settings)

    # 1. Empty memory
    def test_empty_memory_state(self) -> None:
        """Verify initial state of an empty memory buffer."""
        self.assertEqual(len(self.memory), 0)
        self.assertEqual(self.memory.count, 0)
        self.assertTrue(self.memory.is_empty)
        self.assertFalse(self.memory.is_full)
        self.assertEqual(self.memory.get_messages(), ())
        self.assertEqual(self.memory.to_dicts(), [])

    # 2. Add one message
    def test_add_one_message(self) -> None:
        """Verify adding a single message updates state and is retrievable."""
        msg = Message(role=MessageRole.USER, content="Hello KRIS")
        self.memory.add_message(msg)

        self.assertEqual(len(self.memory), 1)
        self.assertEqual(self.memory.count, 1)
        self.assertFalse(self.memory.is_empty)
        self.assertFalse(self.memory.is_full)
        messages = self.memory.get_messages()
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0], msg)

    # 3. Add multiple messages
    def test_add_multiple_messages_in_order(self) -> None:
        """Verify multiple messages are stored in chronological sequence."""
        self.memory.add_system_message("System initialize")
        self.memory.add_user_message("Query 1")
        self.memory.add_assistant_message("Reply 1")

        self.assertEqual(self.memory.count, 3)
        self.assertTrue(self.memory.is_full)

        messages = self.memory.get_messages()
        self.assertEqual(messages[0].role, MessageRole.SYSTEM)
        self.assertEqual(messages[0].content, "System initialize")
        self.assertEqual(messages[1].role, MessageRole.USER)
        self.assertEqual(messages[1].content, "Query 1")
        self.assertEqual(messages[2].role, MessageRole.ASSISTANT)
        self.assertEqual(messages[2].content, "Reply 1")

    # 4. FIFO eviction & 5. Maximum message limit
    def test_fifo_eviction_when_capacity_exceeded(self) -> None:
        """Verify oldest message is evicted when adding beyond capacity (FIFO)."""
        # Capacity is 3
        self.memory.add_user_message("Msg 1")
        self.memory.add_user_message("Msg 2")
        self.memory.add_user_message("Msg 3")
        self.assertEqual(self.memory.count, 3)

        # Adding 4th message should evict Msg 1
        self.memory.add_user_message("Msg 4")
        self.assertEqual(self.memory.count, 3)
        self.assertTrue(self.memory.is_full)

        messages = self.memory.get_messages()
        contents = [m.content for m in messages]
        self.assertEqual(contents, ["Msg 2", "Msg 3", "Msg 4"])

        # Adding 5th message should evict Msg 2
        self.memory.add_user_message("Msg 5")
        messages2 = self.memory.get_messages()
        contents2 = [m.content for m in messages2]
        self.assertEqual(contents2, ["Msg 3", "Msg 4", "Msg 5"])

    # 6. Clear memory
    def test_clear_memory(self) -> None:
        """Verify clear() wipes all messages and resets state."""
        self.memory.add_user_message("Transient message 1")
        self.memory.add_user_message("Transient message 2")
        self.assertEqual(self.memory.count, 2)

        self.memory.clear()
        self.assertEqual(self.memory.count, 0)
        self.assertTrue(self.memory.is_empty)
        self.assertEqual(self.memory.get_messages(), ())

    # 7. Correct message count
    def test_message_count_and_len(self) -> None:
        """Verify consistency between count property and len()."""
        self.assertEqual(len(self.memory), self.memory.count)
        self.memory.add_user_message("Count check")
        self.assertEqual(len(self.memory), 1)
        self.assertEqual(self.memory.count, 1)

    # 8. Immutable/safe retrieval
    def test_immutable_safe_retrieval(self) -> None:
        """Verify caller cannot mutate internal buffer through get_messages()."""
        self.memory.add_user_message("Protected content")
        messages = self.memory.get_messages()

        self.assertIsInstance(messages, tuple)
        with self.assertRaises(AttributeError):
            messages.append(Message(role=MessageRole.USER, content="Injected"))  # type: ignore

        # Ensure internal buffer was unaffected
        self.assertEqual(self.memory.count, 1)

    # 9. Serialization
    def test_serialization_to_dicts(self) -> None:
        """Verify to_dicts() produces correct detached dictionaries."""
        self.memory.add_user_message("Hello")
        self.memory.add_assistant_message("Hi there")

        dicts = self.memory.to_dicts()
        self.assertEqual(
            dicts,
            [
                {"role": "user", "content": "Hello"},
                {"role": "assistant", "content": "Hi there"},
            ],
        )

        # Mutating the exported list does not alter memory
        dicts.append({"role": "user", "content": "Rogue dict"})
        self.assertEqual(self.memory.count, 2)

    # 10. Invalid message rejection
    def test_invalid_message_type_rejection(self) -> None:
        """Verify non-Message types are strictly rejected."""
        with self.assertRaises(InvalidRequestError) as ctx:
            self.memory.add_message("Not a message object")  # type: ignore
        self.assertIn("Expected Message instance", str(ctx.exception))

        with self.assertRaises(InvalidRequestError):
            self.memory.add_message(None)  # type: ignore

    # 11. Oversized message rejection
    def test_oversized_message_rejection(self) -> None:
        """Verify message exceeding max_input_length is rejected before entering memory."""
        # max_input_length is 50 in our setUp settings
        oversized_str = "A" * 51
        msg = Message(role=MessageRole.USER, content=oversized_str)

        with self.assertRaises(InvalidRequestError) as ctx:
            self.memory.add_message(msg)
        self.assertIn("exceeds maximum allowed length", str(ctx.exception))
        self.assertEqual(self.memory.count, 0)

    # 12. Memory does not exceed configured maximum
    def test_memory_strictly_capped_at_custom_max(self) -> None:
        """Verify custom max_messages strictly caps buffer size."""
        custom_mem = ShortTermMemory(max_messages=2)
        self.assertEqual(custom_mem.max_messages, 2)

        for i in range(10):
            custom_mem.add_user_message(f"Message {i}")

        self.assertEqual(len(custom_mem), 2)
        self.assertEqual(
            [m.content for m in custom_mem.get_messages()],
            ["Message 8", "Message 9"],
        )

    # 13. Invalid capacity bounds
    def test_invalid_capacity_rejected_at_initialization(self) -> None:
        """Verify initializing with 0, negative, or invalid capacity raises error."""
        with self.assertRaises(InvalidRequestError):
            ShortTermMemory(max_messages=0)

        with self.assertRaises(InvalidRequestError):
            ShortTermMemory(max_messages=-5)

        with self.assertRaises(InvalidRequestError):
            ShortTermMemory(max_messages="three")  # type: ignore

    # 14. Data leakage / safe repr
    def test_safe_repr_does_not_leak_conversations(self) -> None:
        """Security test: Verify repr() does not expose conversation texts in logs."""
        sensitive_secret = "TopSecretPersonalPassword123"
        self.memory.add_user_message(f"My secret is {sensitive_secret}")

        mem_repr = repr(self.memory)
        self.assertNotIn(sensitive_secret, mem_repr)
        self.assertIn("count=1", mem_repr)
        self.assertIn("max_messages=3", mem_repr)

    # 15. Transactional restore replaces buffer
    def test_restore_replaces_buffer(self) -> None:
        """Verify restore() replaces live buffer with exact snapshot."""
        self.memory.add_user_message("Message 1")
        self.memory.add_assistant_message("Reply 1")
        snapshot = self.memory.get_messages()

        self.memory.add_user_message("Message 2 that should be discarded")
        self.assertEqual(len(self.memory), 3)

        self.memory.restore(snapshot)
        self.assertEqual(len(self.memory), 2)
        self.assertEqual(self.memory.get_messages(), snapshot)

    # 16. Defensive restore validation does not modify live buffer
    def test_restore_invalid_snapshot_rejected_without_modifying_buffer(self) -> None:
        """Verify invalid snapshot types or elements raise error and leave buffer intact."""
        self.memory.add_user_message("Pre-existing message")
        original_snapshot = self.memory.get_messages()

        # Non-sequence rejected
        with self.assertRaises(InvalidRequestError):
            self.memory.restore("not-a-sequence")  # type: ignore
        self.assertEqual(self.memory.get_messages(), original_snapshot)

        # Invalid element inside sequence rejected without clearing buffer
        with self.assertRaises(InvalidRequestError):
            self.memory.restore([Message(role=MessageRole.USER, content="Valid"), "not-a-message"])  # type: ignore
        self.assertEqual(self.memory.get_messages(), original_snapshot)

        # Oversized message rejected without clearing buffer
        oversized = Message(role=MessageRole.USER, content="X" * 51)
        with self.assertRaises(InvalidRequestError):
            self.memory.restore([oversized])
        self.assertEqual(self.memory.get_messages(), original_snapshot)


if __name__ == "__main__":
    unittest.main()
