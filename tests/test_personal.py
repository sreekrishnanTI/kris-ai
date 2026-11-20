"""Tests for notes, to-dos, reminders, time parsing and the reminder notifier."""

from __future__ import annotations

import datetime as dt
import unittest

from app.interfaces.cli import CLI
from app.personal import (
    PERSONAL_TOOL_NAMES,
    PersonalStore,
    ReminderNotifier,
    TimeParseError,
    create_personal_tools,
    parse_when,
)
from app.security.permissions import PermissionScope
from app.tools.base import AutonomyLevel
from app.tools.registry import ToolRegistry

# Wednesday 2026-11-18 14:00
NOW = dt.datetime(2026, 11, 18, 14, 0, 0)


class TestParseWhen(unittest.TestCase):
    def test_relative(self):
        self.assertEqual(parse_when("in 20 minutes", NOW), NOW + dt.timedelta(minutes=20))
        self.assertEqual(parse_when("in 2 hours", NOW), NOW + dt.timedelta(hours=2))
        self.assertEqual(parse_when("In 3 days", NOW), NOW + dt.timedelta(days=3))

    def test_clock_times(self):
        self.assertEqual(parse_when("18:30", NOW), NOW.replace(hour=18, minute=30))
        self.assertEqual(parse_when("today 6pm", NOW), NOW.replace(hour=18))
        self.assertEqual(parse_when("at 7:15 pm", NOW), NOW.replace(hour=19, minute=15))
        # Bare time already past today rolls over to tomorrow
        self.assertEqual(parse_when("9am", NOW), dt.datetime(2026, 11, 19, 9, 0))
        self.assertEqual(parse_when("12am", NOW), dt.datetime(2026, 11, 19, 0, 0))

    def test_day_words(self):
        self.assertEqual(parse_when("tomorrow", NOW), dt.datetime(2026, 11, 19, 9, 0))
        self.assertEqual(parse_when("tomorrow at 9:30am", NOW), dt.datetime(2026, 11, 19, 9, 30))
        self.assertEqual(parse_when("tonight", NOW), NOW.replace(hour=20))
        self.assertEqual(parse_when("friday 10am", NOW), dt.datetime(2026, 11, 20, 10, 0))
        # Same weekday: later today if the time is still ahead, otherwise next week
        self.assertEqual(parse_when("wednesday 6pm", NOW), NOW.replace(hour=18))
        self.assertEqual(parse_when("wednesday", NOW), dt.datetime(2026, 11, 25, 9, 0))

    def test_absolute(self):
        self.assertEqual(parse_when("2026-12-01 14:00", NOW), dt.datetime(2026, 12, 1, 14, 0))
        self.assertEqual(parse_when("2026-12-01", NOW), dt.datetime(2026, 12, 1, 9, 0))

    def test_rejections(self):
        for bad in ["", "whenever", "in 5 fortnights", "today 9am", "2020-01-01 10:00", "25:00", "13pm", "in 0 minutes"]:
            with self.subTest(bad=bad), self.assertRaises(TimeParseError):
                parse_when(bad, NOW)


class TestPersonalStore(unittest.TestCase):
    def setUp(self):
        self.store = PersonalStore(":memory:")

    def tearDown(self):
        self.store.close()

    def test_notes_add_and_search(self):
        self.store.add_note("Wifi router is in the hall cupboard")
        self.store.add_note("Gym membership renews in March")
        self.assertEqual(len(self.store.search_notes()), 2)
        self.assertEqual([n.text for n in self.store.search_notes("gym")], ["Gym membership renews in March"])

    def test_like_wildcards_are_literal(self):
        self.store.add_note("plain note")
        self.assertEqual(self.store.search_notes("%"), [])
        self.assertEqual(self.store.search_notes("_"), [])

    def test_empty_and_oversized_rejected(self):
        with self.assertRaises(ValueError):
            self.store.add_note("   ")
        with self.assertRaises(ValueError):
            self.store.add_todo("x" * 301)

    def test_todos(self):
        a = self.store.add_todo("Pay rent", NOW + dt.timedelta(days=1))
        self.store.add_todo("Buy milk")
        self.assertEqual([t.text for t in self.store.list_todos()], ["Pay rent", "Buy milk"])
        self.assertTrue(self.store.complete_todo(a.id).done)
        self.assertEqual([t.text for t in self.store.list_todos()], ["Buy milk"])
        self.assertEqual(len(self.store.list_todos(include_done=True)), 2)
        self.assertIsNone(self.store.complete_todo(999))

    def test_repeated_adds_are_deduplicated(self):
        first = self.store.add_reminder("Drink water", NOW + dt.timedelta(minutes=30))
        again = self.store.add_reminder("drink water", NOW + dt.timedelta(minutes=31))
        other_time = self.store.add_reminder("Drink water", NOW + dt.timedelta(hours=3))
        self.assertEqual(first.id, again.id)
        self.assertNotEqual(first.id, other_time.id)
        self.assertEqual(self.store.add_todo("Buy milk").id, self.store.add_todo("buy milk").id)
        self.assertEqual(len(self.store.list_todos()), 1)

    def test_reminders_fire_once_and_cancel(self):
        due = self.store.add_reminder("Stand up", NOW - dt.timedelta(minutes=1))
        later = self.store.add_reminder("Later", NOW + dt.timedelta(hours=1))
        cancelled = self.store.add_reminder("Nope", NOW - dt.timedelta(minutes=2))
        self.assertTrue(self.store.cancel_reminder(cancelled.id))
        self.assertFalse(self.store.cancel_reminder(cancelled.id))

        fired = self.store.claim_due_reminders(NOW)
        self.assertEqual([r.id for r in fired], [due.id])
        self.assertEqual(self.store.claim_due_reminders(NOW), [])
        self.assertEqual([r.id for r in self.store.list_reminders()], [later.id])


class TestPersonalTools(unittest.TestCase):
    def setUp(self):
        self.store = PersonalStore(":memory:")
        self.registry = ToolRegistry()
        for tool in create_personal_tools(self.store):
            self.registry.register(tool)
        self.scope = PermissionScope(
            max_autonomy_level=AutonomyLevel.LEVEL_2,
            allowed_tools=PERSONAL_TOOL_NAMES,
        )

    def tearDown(self):
        self.store.close()

    def run_tool(self, name, **args):
        return self.registry.execute(name, args, scope=self.scope)

    def test_all_tools_exposed_to_model_and_none_delete(self):
        exposed = {t["name"] for t in self.registry.get_authorized_tools(scope=self.scope)}
        self.assertEqual(exposed, set(PERSONAL_TOOL_NAMES))
        self.assertFalse(any("delete" in name for name in exposed))
        for name in exposed:
            self.assertLessEqual(self.registry.get(name).autonomy_level, AutonomyLevel.LEVEL_1)

    def test_tools_denied_when_not_whitelisted(self):
        result = self.registry.execute("add_note", {"text": "x"}, scope=PermissionScope(allowed_tools=frozenset()))
        self.assertFalse(result.success)
        self.assertEqual(self.store.search_notes(), [])

    def test_reminder_round_trip(self):
        added = self.run_tool("add_reminder", text="Call mom", when="in 30 minutes")
        self.assertTrue(added.success, added.error)
        listed = self.run_tool("list_reminders")
        self.assertEqual(listed.data["reminders"][0]["text"], "Call mom")
        self.assertTrue(self.run_tool("cancel_reminder", id=added.data["id"]).success)
        self.assertEqual(self.run_tool("list_reminders").data["count"], 0)

    def test_bad_time_returns_helpful_error(self):
        result = self.run_tool("add_reminder", text="x", when="sometime")
        self.assertFalse(result.success)
        self.assertIn("Could not understand", result.error)
        self.assertEqual(self.store.list_reminders(), [])

    def test_todo_and_note_tools(self):
        self.assertTrue(self.run_tool("add_todo", text="Buy milk", due="tomorrow 9am").success)
        todo_id = self.run_tool("list_todos").data["todos"][0]["id"]
        self.assertTrue(self.run_tool("complete_todo", id=todo_id).success)
        self.assertFalse(self.run_tool("complete_todo", id=12345).success)
        self.assertFalse(self.run_tool("complete_todo", id=True).success)
        self.assertTrue(self.run_tool("add_note", text="Locker code is on the fridge").success)
        self.assertEqual(self.run_tool("search_notes", query="locker").data["count"], 1)


class TestNotifierAndCli(unittest.TestCase):
    def setUp(self):
        self.store = PersonalStore(":memory:")
        self.output: list[str] = []
        self.cli = CLI(agent=None, output_fn=self.output.append, use_color=False, personal_store=self.store)

    def tearDown(self):
        self.store.close()

    def test_notifier_delivers_due_reminders_once(self):
        delivered = []
        self.store.add_reminder("Drink water", dt.datetime.now() - dt.timedelta(seconds=1))
        notifier = ReminderNotifier(self.store, on_due=delivered.append)
        self.assertEqual(notifier.check_now(), 1)
        self.assertEqual(notifier.check_now(), 0)
        self.assertEqual([r.text for r in delivered], ["Drink water"])

    def test_cli_commands(self):
        self.cli.handle_command("/remind Call mom @ in 10 minutes")
        self.cli.handle_command("/todo Pay rent @ tomorrow 10am")
        self.cli.handle_command("/note Passport is in the drawer")
        self.cli.handle_command("/today")
        text = "\n".join(self.output)
        self.assertIn("Reminder [1] set", text)
        self.assertIn("Call mom", text)
        self.assertIn("Pay rent", text)

        self.cli.handle_command("/done 1")
        self.cli.handle_command("/cancel 1")
        self.assertEqual(self.store.list_todos(), [])
        self.assertEqual(self.store.list_reminders(), [])

    def test_cli_rejects_bad_input_without_saving(self):
        self.cli.handle_command("/remind no separator")
        self.cli.handle_command("/remind Thing @ someday")
        self.assertEqual(self.store.list_reminders(), [])
        self.assertIn("Could not understand", self.output[-1])


if __name__ == "__main__":
    unittest.main()
