"""New chat, Restart and Turn off (web page power menu)."""

from __future__ import annotations

import datetime as dt
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from app.core.agent import Agent
from app.core.config import Settings
from app.memory.conversations import restore_context
from app.memory.persistent import SQLitePersistentMemory
from app.memory.short_term import ShortTermMemory
from app.personal import PersonalStore
from app.providers.base import Message, MessageRole
from app.web import __main__ as web_main
from app.web.server import NEW_CHAT_KEY, PAGE_PATH, KrisWebApp
from tests.test_web import WebTestBase


def save_turn(pm, user, reply):
    return pm.store_record(category="conversation", content=f"User: {user}\nAssistant: {reply}", metadata={"role": "assistant"})


class TestNewChat(unittest.TestCase):
    def setUp(self):
        self.store = PersonalStore(":memory:")
        self.pm = SQLitePersistentMemory(db_path=":memory:")
        self.agent = Agent(settings=Settings(), personal_store=self.store, persistent_memory=self.pm)
        self.app = KrisWebApp(agent=self.agent, store=self.store, token="t")

    def tearDown(self):
        self.store.close()
        self.pm.close()

    def test_clears_context_and_hides_older_history(self):
        save_turn(self.pm, "old question", "old answer")
        self.agent.memory.add_message(Message(role=MessageRole.USER, content="old question"))
        self.assertEqual(len(self.app.history()), 2)
        with patch("app.web.server.dt") as fake_dt:  # stamp the reset one hour in the future of the saved turn
            fake_dt.datetime.now.return_value = dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=1)
            fake_dt.timezone = dt.timezone
            self.assertEqual(self.app.new_chat(), {"ok": True})
        self.assertEqual(list(self.agent.memory.get_messages()), [])
        self.assertTrue(self.store.get_meta(NEW_CHAT_KEY))
        self.assertEqual(self.app.history(), [])
        self.assertEqual(self.pm.find_records(category="conversation", limit=10)[0].content.split("\n")[0],
                         "User: old question")  # still saved, just not shown

    def test_restore_context_respects_since(self):
        save_turn(self.pm, "before reset", "x")
        memory = ShortTermMemory(settings=Settings())
        future = dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=5)
        self.assertEqual(restore_context(memory, self.pm, since=future), 0)
        self.assertEqual(restore_context(memory, self.pm, since=None), 1)


class TestPower(unittest.TestCase):
    def setUp(self):
        self.store = PersonalStore(":memory:")
        self.app = KrisWebApp(agent=Agent(settings=Settings()), store=self.store, token="t")
        self.calls = []
        self.app.on_power = self.calls.append

    def tearDown(self):
        self.store.close()

    def test_restart_and_off_locally(self):
        self.assertTrue(self.app.power("restart", local=True)["ok"])
        self.assertTrue(self.app.power("off", local=True)["ok"])
        self.assertEqual(self.calls, ["restart", "off"])

    def test_off_refused_remotely_restart_allowed(self):
        self.assertFalse(self.app.power("off", local=False)["ok"])
        self.assertTrue(self.app.power("restart", local=False)["ok"])
        self.assertEqual(self.calls, ["restart"])

    def test_unknown_action_and_not_wired(self):
        self.assertFalse(self.app.power("format", local=True)["ok"])
        self.app.on_power = None
        self.assertFalse(self.app.power("restart", local=True)["ok"])


class TestPowerRoutes(WebTestBase):
    def test_routes(self):
        calls = []
        self.app.on_power = calls.append
        status, data, _ = self.request("POST", "/api/power", {"action": "restart"})
        self.assertEqual((status, data["ok"]), (200, True))
        status, data, _ = self.request("POST", "/api/power", {"action": 5})
        self.assertEqual(status, 400)
        status, _, _ = self.request("POST", "/api/power", {"action": "off"}, token=None)
        self.assertEqual(status, 401)
        self.assertEqual(calls, ["restart"])
        status, data, _ = self.request("POST", "/api/new_chat", {})
        self.assertEqual((status, data), (200, {"ok": True}))


class TestRelaunch(unittest.TestCase):
    def test_systemd_exits_for_restart(self):
        with patch.dict("os.environ", {"INVOCATION_ID": "abc"}):
            with self.assertRaises(SystemExit) as ctx:
                web_main.relaunch(9123)
        self.assertEqual(ctx.exception.code, web_main.RESTART_EXIT_CODE)

    def test_starts_new_process_otherwise(self):
        with patch.dict("os.environ", {}, clear=False) as env, patch("subprocess.Popen") as popen:
            env.pop("INVOCATION_ID", None)
            web_main.relaunch(9123)
        args, kwargs = popen.call_args
        self.assertEqual(args[0][:3], [sys.executable, "-m", "app.web"])
        self.assertIn("--no-browser", args[0])
        self.assertEqual(kwargs["cwd"], str(web_main.PROJECT_ROOT))


class TestPage(unittest.TestCase):
    page = Path(PAGE_PATH).read_text(encoding="utf-8")

    def test_menu_present(self):
        for ident in ('id="pwNew"', 'id="pwRestart"', 'id="pwOff"', '"/api/power"', '"/api/new_chat"'):
            self.assertIn(ident, self.page)
        self.assertIn('if (PHONE) $("pwOff").hidden = true;', self.page)


if __name__ == "__main__":
    unittest.main()
