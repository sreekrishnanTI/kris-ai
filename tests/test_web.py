"""Tests for the local web interface: security checks, chat, commands and the Today panel."""

from __future__ import annotations

import datetime as dt
import http.client
import json
import threading
import unittest

from app.core.agent import Agent
from app.core.config import Settings
from app.personal import PersonalStore
from app.web.server import MAX_BODY_BYTES, KrisWebApp, create_server

TOKEN = "test-token-123"


class WebTestBase(unittest.TestCase):
    def setUp(self):
        self.store = PersonalStore(":memory:")
        self.agent = Agent(settings=Settings(), personal_store=self.store)
        self.app = KrisWebApp(agent=self.agent, store=self.store, token=TOKEN)
        self.server = create_server(self.app, 0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.store.close()

    def request(self, method, path, body=None, token=TOKEN, host=None, origin=None, content_type="application/json"):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"Host": host or f"127.0.0.1:{self.port}"}
        if token:
            headers["X-Kris-Token"] = token
        if origin:
            headers["Origin"] = origin
        payload = None
        if body is not None:
            payload = body if isinstance(body, bytes) else json.dumps(body).encode()
            headers["Content-Type"] = content_type
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        try:
            data = json.loads(raw)
        except ValueError:
            data = raw.decode("utf-8", "replace")
        return resp.status, data, resp


class TestWebSecurity(WebTestBase):
    def oversized_post_status(self, path):
        """Declare a body over MAX_BODY_BYTES without sending megabytes; the server must refuse it unread."""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.putrequest("POST", path, skip_host=True)
        conn.putheader("Host", f"127.0.0.1:{self.port}")
        conn.putheader("X-Kris-Token", TOKEN)
        conn.putheader("Content-Type", "application/json")
        conn.putheader("Content-Length", str(MAX_BODY_BYTES + 1))
        conn.endheaders()
        status = conn.getresponse().status
        conn.close()
        return status

    def test_binds_to_loopback_only(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")

    def test_api_requires_token(self):
        self.assertEqual(self.request("GET", "/api/today", token=None)[0], 401)
        self.assertEqual(self.request("GET", "/api/today", token="wrong")[0], 401)
        self.assertEqual(self.request("POST", "/api/chat", {"message": "/note x"}, token=None)[0], 401)
        self.assertEqual(self.store.search_notes(), [])

    def test_foreign_host_rejected_even_with_token(self):  # DNS rebinding defence
        self.assertEqual(self.request("GET", "/", host="evil.example:80")[0], 403)
        self.assertEqual(self.request("GET", "/api/today", host=f"evil.example:{self.port}")[0], 403)

    def test_foreign_origin_rejected(self):
        status, _, _ = self.request("POST", "/api/chat", {"message": "/note x"}, origin="https://evil.example")
        self.assertEqual(status, 403)
        self.assertEqual(self.store.search_notes(), [])

    def test_post_requires_json_and_size_limit(self):
        self.assertEqual(self.request("POST", "/api/chat", b"message=hi", content_type="text/plain")[0], 415)
        self.assertEqual(self.oversized_post_status("/api/chat"), 413)
        self.assertEqual(self.request("POST", "/api/chat", b"[1,2]")[0], 400)
        self.assertEqual(self.request("POST", "/api/chat", {"message": 5})[0], 400)

    def test_page_embeds_token_and_sets_security_headers(self):
        status, body, resp = self.request("GET", "/", token=None)
        self.assertEqual(status, 200)
        self.assertIn(TOKEN, body)
        self.assertNotIn("__KRIS_TOKEN__", body)
        self.assertIn("frame-ancestors 'none'", resp.getheader("Content-Security-Policy"))
        self.assertEqual(resp.getheader("X-Frame-Options"), "DENY")
        self.assertEqual(resp.getheader("Cache-Control"), "no-store")

    def test_healthz_and_unknown_paths(self):
        self.assertEqual(self.request("GET", "/healthz", token=None)[1], {"app": "kris"})
        self.assertEqual(self.request("GET", "/../.env", token=None)[0], 404)
        self.assertEqual(self.request("GET", "/api/nope")[0], 404)


class TestWebFeatures(WebTestBase):
    def test_chat_goes_to_agent_and_history(self):
        status, data, _ = self.request("POST", "/api/chat", {"message": "hello"})
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertTrue(data["reply"])
        history = self.request("GET", "/api/history")[1]["messages"]
        self.assertEqual([m["role"] for m in history], ["user", "assistant"])

    def test_commands_work_through_web(self):
        data = self.request("POST", "/api/chat", {"message": "/remind Stretch @ in 10 minutes"})[1]
        self.assertTrue(data["ok"])
        self.assertEqual(data["model"], "command")
        self.assertIn("Reminder [1] set", data["reply"])
        self.request("POST", "/api/chat", {"message": "/todo Pay rent"})

        today = self.request("GET", "/api/today")[1]
        self.assertEqual([r["text"] for r in today["reminders"]], ["Stretch"])
        self.assertEqual([t["text"] for t in today["todos"]], ["Pay rent"])

    def test_today_panel_actions(self):
        todo = self.store.add_todo("Buy milk")
        reminder = self.store.add_reminder("Call mom", dt.datetime.now() + dt.timedelta(hours=1))
        self.assertTrue(self.request("POST", f"/api/todos/{todo.id}/done", {})[1]["ok"])
        self.assertTrue(self.request("POST", f"/api/reminders/{reminder.id}/cancel", {})[1]["ok"])
        self.assertFalse(self.request("POST", f"/api/reminders/{reminder.id}/cancel", {})[1]["ok"])
        today = self.request("GET", "/api/today")[1]
        self.assertEqual((today["todos"], today["reminders"]), ([], []))

    def test_notifications_feed(self):
        self.assertEqual(self.request("GET", "/api/notifications?after=0")[1], {"latest": 0, "items": []})
        reminder = self.store.add_reminder("Drink water", dt.datetime.now() + dt.timedelta(minutes=1))
        self.app.push_notification(reminder)
        feed = self.request("GET", "/api/notifications?after=0")[1]
        self.assertEqual(feed["latest"], 1)
        self.assertEqual(feed["items"][0]["text"], "Drink water")
        self.assertEqual(self.request("GET", "/api/notifications?after=1")[1]["items"], [])


if __name__ == "__main__":
    unittest.main()
