"""v0.6 lasting memory: history across restarts, searching past chats, /forget and /backup."""

from __future__ import annotations

import datetime as dt
import tempfile
import unittest
import zipfile
from pathlib import Path

from app.core.agent import Agent
from app.core.config import Settings
from app.memory.conversations import forget_conversations, recent_turns, restore_context, split_turn
from app.memory.persistent import SQLitePersistentMemory
from app.memory.short_term import ShortTermMemory
from app.memory.tools import RecallMemoryTool
from app.personal import PersonalStore
from app.personal.backup import BackupError, create_backup
from app.web.server import KrisWebApp


def save_turn(memory, user, assistant, when=None):
    record = memory.store_record(category="conversation", content=f"User: {user}\nAssistant: {assistant}")
    if when is not None:  # backdate the record
        memory._conn.execute("UPDATE memory_records SET created_at = ? WHERE id = ?", (when.isoformat(), record.id))
        memory._conn.commit()
    return record


class TestConversations(unittest.TestCase):
    def setUp(self):
        self.persistent = SQLitePersistentMemory(":memory:")
        self.memory = ShortTermMemory(settings=Settings(), max_messages=20)

    def tearDown(self):
        self.persistent.close()

    def test_split_turn(self):
        self.assertEqual(split_turn("User: hi\nAssistant: hello\nthere"), ("hi", "hello\nthere"))
        self.assertIsNone(split_turn("something else"))

    def test_only_recent_turns_come_back_as_context(self):
        now = dt.datetime.now(dt.timezone.utc)
        save_turn(self.persistent, "old question", "old answer", now - dt.timedelta(days=2))
        save_turn(self.persistent, "my car is a blue Swift", "Noted!", now - dt.timedelta(minutes=30))
        save_turn(self.persistent, "and it needs service in March", "Got it.", now - dt.timedelta(minutes=10))
        self.assertEqual(restore_context(self.memory, self.persistent), 2)
        contents = [m.content for m in self.memory.get_messages()]
        self.assertEqual(contents, ["my car is a blue Swift", "Noted!", "and it needs service in March", "Got it."])
        self.assertEqual([t.user for t in recent_turns(self.persistent)],
                         ["old question", "my car is a blue Swift", "and it needs service in March"])

    def test_forget_deletes_conversations_only(self):
        save_turn(self.persistent, "hi", "hello")
        self.persistent.set_preference("preferred_name", "Kris")
        self.memory.add_user_message("hi")
        self.assertEqual(forget_conversations(self.persistent, self.memory), 1)
        self.assertEqual(recent_turns(self.persistent), [])
        self.assertEqual(self.memory.count, 0)
        self.assertEqual(self.persistent.get_preference("preferred_name"), "Kris")


class TestRecallSearch(unittest.TestCase):
    def setUp(self):
        self.persistent = SQLitePersistentMemory(":memory:")
        self.tool = RecallMemoryTool(self.persistent)

    def tearDown(self):
        self.persistent.close()

    def test_words_in_any_order_are_found_and_ranked(self):
        save_turn(self.persistent, "The insurance for my car renews on 3 March", "Noted.")
        save_turn(self.persistent, "I bought a new car", "Nice!")
        save_turn(self.persistent, "Pay house insurance", "Okay.")
        result = self.tool.execute({"query": "what did I say about car insurance"})
        self.assertTrue(result.success, result.error)
        self.assertIn("renews on 3 March", result.data["records"][0]["content"])
        self.assertEqual(result.data["count"], 3)

    def test_long_records_are_shortened(self):
        save_turn(self.persistent, "summarise the report", "x" * 5000)
        content = self.tool.execute({"query": "report"}).data["records"][0]["content"]
        self.assertLess(len(content), 900)


class TestWebHistoryAndCommands(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.persistent = SQLitePersistentMemory(":memory:")
        self.store = PersonalStore(":memory:")
        self.agent = Agent(settings=Settings(), persistent_memory=self.persistent, personal_store=self.store)
        self.agent.uploads_dir = Path(self.tmp.name) / "uploads"
        self.app = KrisWebApp(agent=self.agent, store=self.store, token="t")

    def tearDown(self):
        self.agent.close()
        self.tmp.cleanup()

    def test_history_includes_earlier_sessions_with_day_labels(self):
        save_turn(self.persistent, "hello from yesterday", "hi!",
                  dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=1))
        save_turn(self.persistent, "read this\n\n[Attached file: 20261121-1_bill.pdf - read it with read_document]",
                  "It says 640.")
        history = self.app.history()
        self.assertEqual([h["day"] for h in history], ["Yesterday", "Yesterday", "Today", "Today"])
        self.assertEqual(history[2]["content"], "read this\n[attached: 20261121-1_bill.pdf]")

    def test_forget_needs_confirmation(self):
        save_turn(self.persistent, "secret plan", "ok")
        self.assertIn("/forget confirm", self.app.chat("/forget")["reply"])
        self.assertEqual(len(recent_turns(self.persistent)), 1)
        self.assertIn("Deleted 1", self.app.chat("/forget confirm")["reply"])
        self.assertEqual(self.app.history(), [])

    def test_backup_contains_everything(self):
        save_turn(self.persistent, "remember my locker code is in the notes", "ok")
        self.store.add_note("Locker code 4521")
        self.agent.uploads_dir.mkdir(parents=True)
        (self.agent.uploads_dir / "bill.txt").write_text("Amount 640", encoding="utf-8")
        dest = Path(self.tmp.name) / "backups"
        reply = self.app.chat(f"/backup {dest}")["reply"]
        self.assertIn("Backup saved", reply)
        [archive] = list(dest.glob("kris-backup-*.zip"))
        with zipfile.ZipFile(archive) as z:
            self.assertEqual(sorted(z.namelist()), ["kris_memory.db", "kris_personal.db", "uploads/bill.txt"])
            z.extract("kris_personal.db", self.tmp.name)
        restored = PersonalStore(str(Path(self.tmp.name) / "kris_personal.db"))
        try:
            self.assertEqual(restored.search_notes()[0].text, "Locker code 4521")
        finally:
            restored.close()

    def test_backup_needs_a_full_path(self):
        with self.assertRaises(BackupError):
            create_backup(Path("relative/folder"), self.store)


if __name__ == "__main__":
    unittest.main()
