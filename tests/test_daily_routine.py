"""v0.5 daily routine: repeating reminders, snooze, editing/deleting and the daily briefing."""

from __future__ import annotations

import datetime as dt
import os
import sqlite3
import tempfile
import unittest

from app.personal import PersonalStore, ReminderNotifier, build_briefing, create_personal_tools
from app.personal.timeparse import (TimeParseError, describe_repeat, find_repeat_phrase, next_occurrence,
                                    parse_repeat, strip_time_words)
from tests.test_web import WebTestBase

# Saturday 21 November 2026, 10:00
NOW = dt.datetime(2026, 11, 21, 10, 0)


class TestRepeatFromUserWords(unittest.TestCase):
    def test_find_repeat_phrase(self):
        cases = {
            "Remind me to take my medicine every day at 8am": "every day 8am",
            "remind me at 8am every day to take medicine": "every day 8am",
            "Remind me to pay the credit card bill every month on the 5th": "every month on the 5th",
            "drink water every 2 hours": "every 2 hours",
            "Remind me to pay rent on the 5th of every month at 10am": "every month on the 5 10am",
            "remind me on the 31st of each month to pay the card bill": "every month on the 31",
            "remind me every monday at 9:30 to call mom": "every monday 9:30",
            "remind me tomorrow at 5pm": None,
            "every day and every monday": None,  # ambiguous: leave it to the model
        }
        for message, expected in cases.items():
            with self.subTest(message=message):
                self.assertEqual(find_repeat_phrase(message), expected)

    def test_tool_keeps_repeat_the_model_dropped(self):
        store = PersonalStore(":memory:")
        try:
            tool = {t.name: t for t in create_personal_tools(store)}["add_reminder"]
            tool.user_message = lambda: "Remind me to pay the credit card bill every month on the 5th"
            result = tool.execute({"text": "pay the credit card bill", "when": "tomorrow 5pm"})
            self.assertTrue(result.success, result.error)
            self.assertEqual(store.list_reminders()[0].repeat, "monthly:5")
            tool.user_message = lambda: "remind me to call mom tomorrow at 5pm"
            tool.execute({"text": "call mom", "when": "tomorrow 5pm"})
            self.assertIsNone([r for r in store.list_reminders() if r.text == "call mom"][0].repeat)
        finally:
            store.close()

    def test_model_slips_are_corrected_from_user_words(self):
        store = PersonalStore(":memory:")
        try:
            tools = {t.name: t for t in create_personal_tools(store)}
            add = tools["add_reminder"]
            add.user_message = lambda: "Remind me to take my medicine every day at 8am"
            # time words in the text are removed; text that is only time words falls back to the user's words
            first = add.execute({"text": "take my medicine every day at 8am", "when": "every day 8am"})
            self.assertEqual(first.data["text"], "take my medicine")
            # a second identical request while handling the same message is not created twice
            again = add.execute({"text": "every day at 08:00", "when": "every day 8am"})
            self.assertEqual((again.data["status"], again.data["id"]), ("already scheduled", first.data["id"]))
            self.assertEqual(len(store.list_reminders()), 1)

            add.user_message = lambda: "remind me about the meeting tomorrow at 5pm"
            meeting = add.execute({"text": "tomorrow 5pm", "when": "tomorrow 05:00"})  # am/pm mixed up
            self.assertEqual(meeting.data["text"], "the meeting")
            self.assertTrue(store.get_reminder(meeting.data["id"]).due_at.endswith("T17:00:00"))

            update = tools["update_reminder"]
            update.user_message = lambda: "move the meeting to tomorrow 6pm"
            moved = update.execute({"find": "meeting", "when": "tomorrow 06:00"})
            self.assertTrue(store.get_reminder(moved.data["id"]).due_at.endswith("T18:00:00"))
        finally:
            store.close()

    def test_strip_time_words_keeps_real_words(self):
        self.assertEqual(strip_time_words("Pay daily allowance"), "Pay daily allowance")
        self.assertEqual(strip_time_words("Remind me to call mom tomorrow at 5pm"), "call mom")
        self.assertEqual(strip_time_words("drink water every 2 hours"), "drink water")
        self.assertEqual(strip_time_words("pay rent on the 5th of every month"), "pay rent")


class TestParseRepeat(unittest.TestCase):
    def test_supported_phrases(self):
        cases = {
            "every day 8am": ("daily", dt.datetime(2026, 11, 22, 8, 0)),
            "daily at 21:00": ("daily", dt.datetime(2026, 11, 21, 21, 0)),
            "every day": ("daily", dt.datetime(2026, 11, 22, 9, 0)),
            "every weekday 9am": ("weekdays", dt.datetime(2026, 11, 23, 9, 0)),  # Saturday -> Monday
            "every monday 10am": ("weekly", dt.datetime(2026, 11, 23, 10, 0)),
            "every saturday 6pm": ("weekly", dt.datetime(2026, 11, 21, 18, 0)),
            "every month on the 1st 9am": ("monthly:1", dt.datetime(2026, 12, 1, 9, 0)),
            "monthly 25th": ("monthly:25", dt.datetime(2026, 11, 25, 9, 0)),
            "on the 5th of every month at 10am": ("monthly:5", dt.datetime(2026, 12, 5, 10, 0)),
            "every 2 hours": ("interval:7200", dt.datetime(2026, 11, 21, 12, 0)),
            "every 30 minutes": ("interval:1800", dt.datetime(2026, 11, 21, 10, 30)),
        }
        for phrase, expected in cases.items():
            with self.subTest(phrase=phrase):
                self.assertEqual(parse_repeat(phrase, NOW), expected)

    def test_non_repeats_and_errors(self):
        self.assertIsNone(parse_repeat("tomorrow 9am", NOW))
        self.assertIsNone(parse_repeat("in 20 minutes", NOW))
        for bad in ["every 5 minutes", "every month on the 40th", "every day at noonish", "every fortnight"]:
            with self.subTest(bad=bad), self.assertRaises(TimeParseError):
                parse_repeat(bad, NOW)

    def test_next_occurrence(self):
        nine = dt.datetime(2026, 11, 20, 9, 0)  # Friday
        self.assertEqual(next_occurrence("daily", nine, NOW), dt.datetime(2026, 11, 22, 9, 0))  # missed ones skipped
        self.assertEqual(next_occurrence("weekdays", nine, NOW), dt.datetime(2026, 11, 23, 9, 0))
        self.assertEqual(next_occurrence("weekly", nine, NOW), dt.datetime(2026, 11, 27, 9, 0))
        self.assertEqual(next_occurrence("interval:3600", dt.datetime(2026, 11, 21, 9, 30), NOW),
                         dt.datetime(2026, 11, 21, 10, 30))
        # the 31st is clamped in short months but returns to the 31st afterwards
        jan31 = dt.datetime(2027, 1, 31, 9, 0)
        feb = next_occurrence("monthly:31", jan31, jan31)
        self.assertEqual(feb, dt.datetime(2027, 2, 28, 9, 0))
        self.assertEqual(next_occurrence("monthly:31", feb, feb), dt.datetime(2027, 3, 31, 9, 0))
        self.assertEqual(next_occurrence("monthly:5", dt.datetime(2026, 12, 5, 9, 0), dt.datetime(2026, 12, 5, 9, 0)),
                         dt.datetime(2027, 1, 5, 9, 0))

    def test_describe_repeat(self):
        self.assertEqual(describe_repeat("daily", "2026-11-22T08:00:00"), "every day at 08:00")
        self.assertEqual(describe_repeat("weekly", "2026-11-23T10:00:00"), "every Monday at 10:00")
        self.assertEqual(describe_repeat("monthly:22", "2026-12-22T09:00:00"), "every month on the 22nd at 09:00")
        self.assertEqual(describe_repeat("interval:7200", "2026-11-21T12:00:00"), "every 2 hours")
        self.assertEqual(describe_repeat(None, "2026-11-21T12:00:00"), "")


class TestStore(unittest.TestCase):
    def setUp(self):
        self.store = PersonalStore(":memory:")

    def tearDown(self):
        self.store.close()

    def test_repeating_reminder_reschedules_instead_of_finishing(self):
        r = self.store.add_reminder("Take medicine", dt.datetime(2026, 11, 21, 8, 0), repeat="daily")
        fired = self.store.claim_due_reminders(NOW)
        self.assertEqual([f.id for f in fired], [r.id])
        pending = self.store.list_reminders()
        self.assertEqual(pending[0].due_at, "2026-11-22T08:00:00")
        self.assertEqual(pending[0].repeat, "daily")
        self.assertEqual(self.store.claim_due_reminders(NOW), [])  # not fired twice
        self.assertTrue(self.store.cancel_reminder(r.id))  # cancelling stops the repeat
        self.assertEqual(self.store.list_reminders(), [])

    def test_one_off_reminder_still_fires_once(self):
        self.store.add_reminder("Call mom", dt.datetime(2026, 11, 21, 9, 0))
        self.assertEqual(len(self.store.claim_due_reminders(NOW)), 1)
        self.assertEqual(self.store.list_reminders(), [])

    def test_snooze(self):
        r = self.store.add_reminder("Call mom", dt.datetime(2026, 11, 21, 9, 0))
        self.store.claim_due_reminders(NOW)
        snoozed = self.store.snooze_reminder(r.id, 10, now=NOW)
        self.assertEqual((snoozed.text, snoozed.due_at), ("Call mom", "2026-11-21T10:10:00"))
        self.assertIsNone(self.store.snooze_reminder(999, 10))
        self.assertIsNone(self.store.snooze_reminder(r.id, 0))

    def test_update_and_delete(self):
        r = self.store.add_reminder("Dentist", dt.datetime(2030, 1, 1, 9, 0))
        updated = self.store.update_reminder(r.id, text="Dentist appointment", due_at=dt.datetime(2030, 1, 1, 17, 0))
        self.assertEqual((updated.text, updated.due_at), ("Dentist appointment", "2030-01-01T17:00:00"))
        self.assertTrue(self.store.cancel_reminder(r.id))
        self.assertIsNone(self.store.update_reminder(r.id, text="x"))  # cancelled ones can't be edited

        todo = self.store.add_todo("Pay rent")
        self.assertEqual(self.store.update_todo(todo.id, due_at=dt.datetime(2030, 1, 2, 10, 0)).due_at,
                         "2030-01-02T10:00:00")
        self.assertTrue(self.store.delete_todo(todo.id))
        self.assertFalse(self.store.delete_todo(todo.id))

        note = self.store.add_note("wifi password is on the router")
        self.assertTrue(self.store.delete_note(note.id))
        self.assertEqual(self.store.search_notes(), [])

    def test_old_database_is_upgraded(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "old.db")
            conn = sqlite3.connect(path)
            conn.execute("CREATE TABLE reminders (id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT NOT NULL, "
                         "due_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', created_at TEXT NOT NULL)")
            conn.execute("INSERT INTO reminders(text, due_at, created_at) VALUES ('old one', '2030-01-01T09:00:00', 'x')")
            conn.commit()
            conn.close()
            store = PersonalStore(path)
            try:
                self.assertEqual(store.list_reminders()[0].repeat, None)
                store.add_reminder("new one", dt.datetime(2030, 1, 1, 9, 0), repeat="daily")
                self.assertEqual(len(store.list_reminders()), 2)
            finally:
                store.close()


class TestTools(unittest.TestCase):
    def setUp(self):
        self.store = PersonalStore(":memory:")
        self.tools = {t.name: t for t in create_personal_tools(self.store)}

    def tearDown(self):
        self.store.close()

    def test_add_repeating_reminder_via_tool(self):
        result = self.tools["add_reminder"].execute({"text": "Take medicine", "when": "every day 8am"})
        self.assertTrue(result.success, result.error)
        self.assertEqual(result.data["repeats"], "every day at 08:00")
        self.assertEqual(self.store.list_reminders()[0].repeat, "daily")
        listed = self.tools["list_reminders"].execute({}).data["reminders"][0]
        self.assertEqual(listed["repeats"], "every day at 08:00")

    def test_bad_repeat_is_reported_to_the_model(self):
        result = self.tools["add_reminder"].execute({"text": "x", "when": "every 2 minutes"})
        self.assertFalse(result.success)
        self.assertIn("15 minutes", result.error)

    def test_update_tools_find_items_by_words(self):
        later = dt.datetime.now() + dt.timedelta(days=2)
        self.store.add_reminder("Take medicine", later, repeat="daily")
        dentist = self.store.add_reminder("Dentist appointment", later)
        result = self.tools["update_reminder"].execute({"find": "dentist", "when": "in 3 hours"})
        self.assertTrue(result.success, result.error)
        self.assertEqual((result.data["id"], result.data["from_now"]), (dentist.id, "in 3 hours"))
        self.assertEqual(result.data["repeats"], "no (one-time)")
        self.assertEqual(self.store.get_reminder(dentist.id).text, "Dentist appointment")  # not renamed
        self.assertEqual(self.tools["update_reminder"].execute({"find": str(dentist.id), "new_text": "Dentist"})
                         .data["text"], "Dentist")

        self.assertFalse(self.tools["update_reminder"].execute({"find": "dentist"}).success)
        missing = self.tools["update_reminder"].execute({"find": "gym", "when": "in 1 hour"})
        self.assertIn("Take medicine", missing.error)
        self.store.add_reminder("Dentist bill", later)
        ambiguous = self.tools["update_reminder"].execute({"find": "dentist", "when": "in 1 hour"})
        self.assertIn("Ask the user which one", ambiguous.error)

        self.store.add_todo("Pay rent")
        result = self.tools["update_todo"].execute({"find": "rent", "new_text": "Pay rent and water bill"})
        self.assertTrue(result.success, result.error)
        self.assertEqual(self.store.list_todos()[0].text, "Pay rent and water bill")

    def test_no_tool_can_delete(self):
        self.assertFalse([name for name in self.tools if "delete" in name])


class TestBriefing(unittest.TestCase):
    def setUp(self):
        self.store = PersonalStore(":memory:")

    def tearDown(self):
        self.store.close()

    def test_briefing_content(self):
        self.store.add_reminder("Take medicine", dt.datetime(2026, 11, 21, 20, 0), repeat="daily")
        self.store.add_reminder("Next week thing", dt.datetime(2026, 11, 28, 9, 0))
        self.store.add_todo("Pay electricity bill", dt.datetime(2026, 11, 19, 10, 0))
        self.store.add_todo("Buy milk", dt.datetime(2026, 11, 21, 18, 0))
        self.store.add_todo("Read a book")
        text = build_briefing(self.store, NOW)
        self.assertIn("Good morning! It's Saturday 21 November 2026.", text)
        self.assertIn("20:00  Take medicine  (every day at 20:00)", text)
        self.assertNotIn("Next week thing", text)
        self.assertIn("Pay electricity bill  (was due Thu 19 Nov)", text)
        self.assertIn("Buy milk  (18:00)", text)
        self.assertIn("Other open to-dos: 1.", text)

    def test_empty_day(self):
        self.assertIn("Nothing scheduled today", build_briefing(self.store, NOW.replace(hour=19)))
        self.assertIn("Good evening", build_briefing(self.store, NOW.replace(hour=19)))

    def test_notifier_sends_briefing_once_per_day_after_its_time(self):
        sent = []
        notifier = ReminderNotifier(self.store, on_due=lambda r: None, on_briefing=lambda: sent.append(1),
                                    briefing_time=dt.time(8, 0))
        self.assertFalse(notifier.check_briefing(NOW.replace(hour=7)))
        self.assertTrue(notifier.check_briefing(NOW))
        self.assertFalse(notifier.check_briefing(NOW.replace(hour=15)))
        self.assertTrue(notifier.check_briefing(NOW + dt.timedelta(days=1)))
        self.assertEqual(len(sent), 2)
        off = ReminderNotifier(self.store, on_due=lambda r: None, on_briefing=lambda: sent.append(1))
        self.assertFalse(off.check_briefing(NOW + dt.timedelta(days=5)))


class TestWebDailyRoutine(WebTestBase):
    def test_snooze_endpoint_and_notification_kinds(self):
        r = self.store.add_reminder("Stretch", dt.datetime.now() - dt.timedelta(minutes=1))
        for fired in self.store.claim_due_reminders():
            self.app.push_notification(fired)
        self.app.push_briefing("Good morning!")
        items = self.request("GET", "/api/notifications?after=0")[1]["items"]
        self.assertEqual([(i["kind"], i.get("id")) for i in items], [("reminder", r.id), ("briefing", None)])

        status, body, _ = self.request("POST", f"/api/reminders/{r.id}/snooze", {})
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(self.store.list_reminders()[0].text, "Stretch")
        self.assertFalse(self.request("POST", "/api/reminders/999/snooze", {})[1]["ok"])

    def test_briefing_and_repeat_in_today_panel(self):
        self.store.add_reminder("Take medicine", dt.datetime.now() + dt.timedelta(hours=1), repeat="daily")
        self.assertIn("It's", self.request("GET", "/api/briefing")[1]["text"])
        reminder = self.request("GET", "/api/today")[1]["reminders"][0]
        self.assertTrue(reminder["repeat"].startswith("every day at"))

    def test_commands(self):
        self.assertIn("every day at 08:00", self.app.chat("/remind Take medicine @ every day 8am")["reply"])
        note = self.store.add_note("temp")
        self.assertIn("Deleted note", self.app.chat(f"/delnote {note.id}")["reply"])
        r = self.store.add_reminder("Call mom", dt.datetime.now() + dt.timedelta(hours=2))
        self.assertIn("remind you again", self.app.chat(f"/snooze {r.id} 15")["reply"])


if __name__ == "__main__":
    unittest.main()
