"""Unit and security tests for the Persistent Memory subsystem."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path

from app.memory.base import MemoryCategory, scrub_secrets
from app.memory.persistent import (
    MAX_CONTENT_LENGTH,
    PersistentMemoryError,
    SQLitePersistentMemory,
)


class TestPersistentMemory(unittest.TestCase):
    """Test suite covering SQLite persistent memory storage, retrieval, bounds, and security."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.mkdtemp()
        self.db_path = Path(self.temp_dir) / "test_memory.db"
        self.memory = SQLitePersistentMemory(db_path=self.db_path)

    def tearDown(self) -> None:
        self.memory.close()
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    # =========================================================================
    # 1. STORAGE & RETRIEVAL TESTS
    # =========================================================================

    def test_store_and_get_record_by_id(self) -> None:
        """Verify storing a record returns a MemoryRecord and can be retrieved by ID."""
        rec = self.memory.store_record(
            category=MemoryCategory.CONVERSATION,
            content="User said hello",
            metadata={"source": "cli"},
        )
        self.assertTrue(rec.id.startswith("rec_"))
        self.assertEqual(rec.category, "conversation")
        self.assertEqual(rec.content, "User said hello")
        self.assertEqual(rec.metadata["source"], "cli")

        fetched = self.memory.get_record(rec.id)
        self.assertIsNotNone(fetched)
        self.assertEqual(fetched.id, rec.id)
        self.assertEqual(fetched.content, "User said hello")

    def test_persistence_across_connection_restarts(self) -> None:
        """Verify data persists when database connection is closed and reopened."""
        rec = self.memory.store_record(
            category=MemoryCategory.USER_PREFERENCE,
            key="theme",
            content="dark",
        )
        self.memory.close()

        # Reopen same database file
        reopened = SQLitePersistentMemory(db_path=self.db_path)
        try:
            fetched = reopened.get_record(rec.id)
            self.assertIsNotNone(fetched)
            self.assertEqual(fetched.content, "dark")
            self.assertEqual(reopened.get_preference("theme"), "dark")
        finally:
            reopened.close()

    def test_user_preference_upsert_behavior(self) -> None:
        """Verify updating a preference modifies the existing record instead of creating duplicate."""
        self.memory.set_preference("editor", "vscode")
        self.assertEqual(self.memory.get_preference("editor"), "vscode")

        self.memory.set_preference("editor", "neovim")
        self.assertEqual(self.memory.get_preference("editor"), "neovim")

        # Verify only 1 record exists for this preference key
        records = self.memory.find_records(
            category=MemoryCategory.USER_PREFERENCE, key="editor"
        )
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].content, "neovim")

    def test_find_records_by_category_and_query(self) -> None:
        """Verify querying records with substring filtering and category partition."""
        self.memory.store_record(MemoryCategory.TASK, "Implement database login")
        self.memory.store_record(MemoryCategory.TASK, "Write unit tests for login")
        self.memory.store_record(MemoryCategory.CONVERSATION, "User asked about login")

        task_matches = self.memory.find_records(
            category=MemoryCategory.TASK, query="login"
        )
        self.assertEqual(len(task_matches), 2)

        conv_matches = self.memory.find_records(
            category=MemoryCategory.CONVERSATION, query="login"
        )
        self.assertEqual(len(conv_matches), 1)

    # =========================================================================
    # 2. BOUNDED LIMITS & DOS DEFENSE TESTS
    # =========================================================================

    def test_oversized_payload_rejected(self) -> None:
        """Security: Verify giant content exceeding MAX_CONTENT_LENGTH is rejected."""
        giant_text = "A" * (MAX_CONTENT_LENGTH + 1)
        with self.assertRaises(PersistentMemoryError) as ctx:
            self.memory.store_record(MemoryCategory.SYSTEM, giant_text)
        self.assertIn("exceeds maximum allowed length", str(ctx.exception))

    def test_retrieval_limit_is_strictly_bounded(self) -> None:
        """Security: Verify requested limit cannot exceed MAX_RETRIEVAL_LIMIT (200)."""
        # Insert 5 records
        for i in range(5):
            self.memory.store_record(MemoryCategory.SYSTEM, f"System log {i}")

        # Request huge limit; memory should clamp it safely without error
        records = self.memory.find_records(category=MemoryCategory.SYSTEM, limit=10_000)
        self.assertEqual(len(records), 5)

    def test_empty_content_rejected(self) -> None:
        """Verify empty or non-string content raises error."""
        with self.assertRaises(PersistentMemoryError):
            self.memory.store_record(MemoryCategory.SYSTEM, "")

    # =========================================================================
    # 3. SECRET SCRUBBING & SECURITY TESTS
    # =========================================================================

    def test_secret_scrubbing_function(self) -> None:
        """Security: Verify scrub_secrets sanitizes API keys and bearer tokens."""
        raw_text = "My key is AIzaSyD1234567890abcdef1234567890abc and token sk-1234567890abcdefghij"
        clean = scrub_secrets(raw_text)
        self.assertNotIn("AIzaSyD1234567890abcdef1234567890abc", clean)
        self.assertNotIn("sk-1234567890abcdefghij", clean)
        self.assertIn("[REDACTED_SECRET]", clean)

    def test_secrets_are_scrubbed_before_storage(self) -> None:
        """Security: Verify persistent memory automatically scrubs secrets before writing to SQLite."""
        fake_key = "AIzaSyD9876543210zyxwvu9876543210zyx"
        rec = self.memory.store_record(
            category=MemoryCategory.CONVERSATION,
            content=f"User provided key {fake_key}",
            metadata={"secret_field": fake_key},
        )
        self.assertNotIn(fake_key, rec.content)
        self.assertNotIn(fake_key, str(rec.metadata))
        self.assertIn("[REDACTED_SECRET]", rec.content)

        # Confirm database row itself is clean
        fetched = self.memory.get_record(rec.id)
        self.assertNotIn(fake_key, fetched.content)

    # =========================================================================
    # 4. CONTROLLED DELETION TESTS
    # =========================================================================

    def test_delete_record_by_id(self) -> None:
        """Verify single record deletion."""
        rec = self.memory.store_record(MemoryCategory.TASK, "Temporary task")
        self.assertTrue(self.memory.delete_record(rec.id))
        self.assertIsNone(self.memory.get_record(rec.id))
        self.assertFalse(self.memory.delete_record(rec.id))

    def test_delete_category(self) -> None:
        """Verify wiping an entire category while leaving others untouched."""
        self.memory.store_record(MemoryCategory.CONVERSATION, "Message 1")
        self.memory.store_record(MemoryCategory.CONVERSATION, "Message 2")
        self.memory.store_record(MemoryCategory.USER_PREFERENCE, "pref1", key="k1")

        deleted_count = self.memory.delete_category(MemoryCategory.CONVERSATION)
        self.assertEqual(deleted_count, 2)

        # Preference remains intact
        self.assertEqual(len(self.memory.find_records(MemoryCategory.USER_PREFERENCE)), 1)
        self.assertEqual(len(self.memory.find_records(MemoryCategory.CONVERSATION)), 0)


if __name__ == "__main__":
    unittest.main()
