"""v0.8 phone access: password and sessions, lockouts, certificate, and the HTTPS phone entrance."""

from __future__ import annotations

import http.client
import json
import ssl
import tempfile
import threading
import unittest
from pathlib import Path

from app.core.agent import Agent
from app.core.config import Settings
from app.personal import PersonalStore
from app.web.phone import (LOCK_SECONDS, MAX_FAILS_OVERALL, MAX_FAILS_PER_ADDRESS, PhoneAccess, PhoneAuth,
                           ensure_certificate, is_private_client)
from app.web.server import KrisWebApp, _phone_host_ok, create_phone_server

TOKEN = "phone-test-token"
PASSWORD = "correct horse battery"


class TestPhoneAuth(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "phone.json"
        self.auth = PhoneAuth(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_off_until_password_and_switch(self):
        self.assertFalse(self.auth.enabled)
        self.assertEqual(self.auth.login("192.168.1.9", "anything")[0], None)
        with self.assertRaises(ValueError):
            self.auth.set_enabled(True)
        with self.assertRaises(ValueError):
            self.auth.set_password("short")
        self.auth.set_password(PASSWORD)
        self.assertFalse(self.auth.enabled)
        self.auth.set_enabled(True)
        self.assertTrue(self.auth.enabled)
        self.assertNotIn(PASSWORD, self.path.read_text())  # only a salted hash is stored

    def test_login_sessions_and_logout(self):
        self.auth.set_password(PASSWORD)
        token, _ = self.auth.login("192.168.1.9", PASSWORD)
        self.assertTrue(self.auth.session_ok(token))
        self.assertNotIn(token, self.path.read_text())  # only hashes of session tokens are stored
        self.assertFalse(self.auth.session_ok("made-up"))
        self.auth.logout(token)
        self.assertFalse(self.auth.session_ok(token))
        token, _ = self.auth.login("192.168.1.9", PASSWORD)
        self.auth.set_password("a brand new password")  # changing the password signs every phone out
        self.assertFalse(self.auth.session_ok(token))

    def test_wrong_passwords_lock_out(self):
        self.auth.set_password(PASSWORD)
        now = 1_000_000.0
        for _ in range(MAX_FAILS_PER_ADDRESS):
            self.assertEqual(self.auth.login("192.168.1.66", "guess", now)[1], "Wrong password.")
        token, reason = self.auth.login("192.168.1.66", PASSWORD, now)
        self.assertIsNone(token)
        self.assertIn("Too many wrong passwords", reason)
        self.assertIsNotNone(self.auth.login("192.168.1.9", PASSWORD, now)[0])  # other devices still fine
        self.assertIsNotNone(self.auth.login("192.168.1.66", PASSWORD, now + LOCK_SECONDS + 1)[0])

    def test_many_addresses_guessing_locks_everyone(self):
        self.auth.set_password(PASSWORD)
        now = 2_000_000.0
        for i in range(MAX_FAILS_OVERALL):
            self.auth.login(f"192.168.1.{100 + i}", "guess", now)
        self.assertIsNone(self.auth.login("192.168.1.9", PASSWORD, now)[0])

    def test_password_set_from_terminal_is_picked_up(self):
        running = PhoneAuth(self.path)  # Kris already running
        PhoneAuth(self.path).set_password(PASSWORD)  # set-password command in a terminal
        self.assertTrue(running.has_password())
        self.assertIsNotNone(running.login("192.168.1.9", PASSWORD)[0])


class TestNetworkRules(unittest.TestCase):
    def test_private_clients_only(self):
        for ok in ["192.168.1.5", "10.0.0.7", "172.16.4.2", "127.0.0.1", "::ffff:192.168.0.3"]:
            self.assertTrue(is_private_client(ok), ok)
        for bad in ["8.8.8.8", "203.0.113.9", "::ffff:1.1.1.1", "0.0.0.0", "nonsense"]:
            self.assertFalse(is_private_client(bad), bad)

    def test_host_header(self):
        self.assertTrue(_phone_host_ok("192.168.1.5:9124", 9124))
        self.assertFalse(_phone_host_ok("192.168.1.5:9123", 9124))
        self.assertFalse(_phone_host_ok("evil.example:9124", 9124))  # DNS rebinding
        self.assertFalse(_phone_host_ok("8.8.8.8:9124", 9124))

    def test_certificate_is_reused_and_renewed_for_new_addresses(self):
        with tempfile.TemporaryDirectory() as tmp:
            cert, key = ensure_certificate(Path(tmp), ["192.168.1.5"])
            first = cert.read_bytes()
            ensure_certificate(Path(tmp), ["192.168.1.5"])
            self.assertEqual(cert.read_bytes(), first)
            ensure_certificate(Path(tmp), ["192.168.1.5", "10.0.0.8"])
            self.assertNotEqual(cert.read_bytes(), first)


class TestPhoneEntrance(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = PersonalStore(":memory:")
        self.app = KrisWebApp(agent=Agent(settings=Settings(), personal_store=self.store), store=self.store, token=TOKEN)
        self.auth = PhoneAuth(Path(self.tmp.name) / "phone.json")
        self.auth.set_password(PASSWORD)
        self.auth.set_enabled(True)
        self.cert, key = ensure_certificate(Path(self.tmp.name), ["127.0.0.1"])
        self.server = create_phone_server(self.app, 0, self.auth, self.cert, key, host="127.0.0.1")
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.tls = ssl.create_default_context(cafile=str(self.cert))

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.store.close()
        self.tmp.cleanup()

    def call(self, method, path, body=None, cookie=None, token=None, host=None, origin=None):
        conn = http.client.HTTPSConnection("127.0.0.1", self.port, timeout=10, context=self.tls)
        headers = {"Host": host or f"127.0.0.1:{self.port}"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        for name, value in (("Cookie", cookie), ("X-Kris-Token", token), ("Origin", origin)):
            if value:
                headers[name] = value
        conn.request(method, path, body=json.dumps(body).encode() if body is not None else None, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp, data

    def login(self, password=PASSWORD):
        resp, data = self.call("POST", "/login", {"password": password}, origin=f"https://127.0.0.1:{self.port}")
        return resp, json.loads(data)

    def test_login_flow(self):
        resp, _ = self.call("GET", "/")
        self.assertEqual((resp.status, resp.getheader("Location")), (303, "/login"))
        self.assertEqual(self.call("GET", "/login")[0].status, 200)
        self.assertEqual(self.call("GET", "/api/today", token=TOKEN)[0].status, 401)  # token alone is not enough

        resp, body = self.login("wrong password")
        self.assertEqual((resp.status, body["ok"]), (401, False))
        resp, body = self.login()
        self.assertTrue(body["ok"])
        set_cookie = resp.getheader("Set-Cookie")
        for flag in ("Secure", "HttpOnly", "SameSite=Strict"):
            self.assertIn(flag, set_cookie)
        cookie = set_cookie.split(";")[0]

        resp, page = self.call("GET", "/", cookie=cookie)
        self.assertEqual(resp.status, 200)
        self.assertIn(b'const PHONE = "1" === "1"', page)
        self.assertEqual(self.call("GET", "/api/today", cookie=cookie, token=TOKEN)[0].status, 200)
        self.assertEqual(self.call("GET", "/api/today", cookie=cookie)[0].status, 401)  # still needs the token
        self.assertEqual(self.call("GET", "/api/today", cookie=cookie, token=TOKEN,
                                   host=f"evil.example:{self.port}")[0].status, 403)
        self.assertEqual(self.call("POST", "/api/chat", {"message": "/note x"}, cookie=cookie, token=TOKEN,
                                   origin="https://evil.example")[0].status, 403)
        self.assertEqual(self.store.search_notes(), [])

        self.call("POST", "/logout", {}, cookie=cookie)
        self.assertEqual(self.call("GET", "/api/today", cookie=cookie, token=TOKEN)[0].status, 401)

    def test_switched_off_refuses_login(self):
        self.auth.set_enabled(False)
        resp, body = self.login()
        self.assertEqual(resp.status, 403)

    def test_plain_http_is_not_served(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        with self.assertRaises((ConnectionError, http.client.HTTPException, OSError)):
            conn.request("GET", "/")
            conn.getresponse().read()
        conn.close()


class TestPhoneCommand(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = PersonalStore(":memory:")
        self.app = KrisWebApp(agent=Agent(settings=Settings(), personal_store=self.store), store=self.store, token=TOKEN)

    def tearDown(self):
        if self.app.phone_access is not None:
            self.app.phone_access.stop()
        self.store.close()
        self.tmp.cleanup()

    def test_phone_command(self):
        self.assertIn("only available", self.app.chat("/phone")["reply"])
        auth = PhoneAuth(Path(self.tmp.name) / "phone.json")
        self.app.phone_access = PhoneAccess(self.app, auth, Path(self.tmp.name) / "tls", 0)
        self.assertIn("password first", self.app.chat("/phone on")["reply"])
        auth.set_password(PASSWORD)
        self.assertIn("Phone access is ON", self.app.chat("/phone on")["reply"])
        self.assertTrue(self.app.phone_access.running)
        self.assertIn("OFF", self.app.chat("/phone off")["reply"])
        self.assertFalse(self.app.phone_access.running)
        self.assertFalse(auth.enabled)


if __name__ == "__main__":
    unittest.main()
