"""Tests for Phase 10 Step 1: Cross-platform portability, KRIS_DATA_DIR, Tailscale remote access, and Linux scripts."""

from __future__ import annotations

import builtins
import http.client
import importlib
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from app.core.agent import Agent
from app.core.config import Settings, load_settings, resolve_data_dir
from app.core.logging import reset_logging, setup_logging
from app.interfaces.cli import CLI
from app.main import create_agent
from app.personal.store import PersonalStore
from app.web.phone import MAX_FAILS_PER_ADDRESS, PhoneAuth, default_auth_path
from app.web.server import KrisWebApp, create_server, parse_allowed_hosts


class TestCrossPlatformCode(unittest.TestCase):
    def test_pc_imports_cleanly_on_linux_without_ctypes_or_startfile(self) -> None:
        import subprocess

        code = (
            "import builtins, os, sys\n"
            "sys.platform = 'linux'\n"
            "if hasattr(os, 'startfile'):\n"
            "    delattr(os, 'startfile')\n"
            "orig = builtins.__import__\n"
            "def g(n, *a, **k):\n"
            "    if n == 'ctypes' or n.startswith('ctypes.'):\n"
            "        raise AssertionError('ctypes imported')\n"
            "    return orig(n, *a, **k)\n"
            "builtins.__import__ = g\n"
            "import app.personal.pc as pc\n"
            "assert hasattr(pc, 'find_files') and hasattr(pc, 'user_folders')\n"
        )
        res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, msg=res.stderr)

        import app.personal.pc as pc_mod

        with patch("sys.platform", "linux"):
            with self.assertRaises(pc_mod.PCHelperError):
                pc_mod.pc_status()
            with patch.object(os, "startfile", None, create=True):
                launcher = pc_mod.AppLauncher(read_apps=lambda: [{"name": "Calc", "id": "calc"}])
                with self.assertRaises(pc_mod.PCHelperError):
                    launcher.open("calc", "open calc")

    def test_notifier_does_not_import_ctypes_off_windows(self) -> None:
        from app.personal.notifier import show_desktop_popup

        real_import = builtins.__import__

        def guard_import(name, globals=None, locals=None, fromlist=(), level=0):
            if name == "ctypes" or name.startswith("ctypes."):
                raise AssertionError("notifier must not import ctypes on non-Windows")
            return real_import(name, globals, locals, fromlist, level)

        with patch("sys.platform", "linux"), patch("builtins.__import__", side_effect=guard_import):
            with self.assertLogs("kris.reminders", level="INFO") as logs:
                show_desktop_popup("KRIS reminder", "Pay rent")
        self.assertTrue(any("skipped on linux" in line for line in logs.output))

    def test_cli_pc_command_on_linux(self) -> None:
        mock_agent = MagicMock()
        outputs: list[str] = []
        pstore = PersonalStore(":memory:")
        try:
            with patch("sys.platform", "linux"):
                cli = CLI(agent=mock_agent, output_fn=outputs.append, use_color=False, personal_store=pstore)
                self.assertTrue(cli.handle_command("/pc"))
            self.assertTrue(any("Windows only" in out for out in outputs))
        finally:
            pstore.close()

    def test_headless_and_no_display_never_open_browser(self) -> None:
        from app.web.__main__ import should_open_browser

        with patch.dict(os.environ, {"KRIS_HEADLESS": "true"}, clear=False):
            with patch("sys.platform", "win32"):
                self.assertFalse(should_open_browser(False))

        with patch.dict(os.environ, {"KRIS_HEADLESS": "false"}, clear=False):
            os.environ.pop("DISPLAY", None)
            os.environ.pop("WAYLAND_DISPLAY", None)
            with patch("sys.platform", "linux"):
                self.assertFalse(should_open_browser(False))

            with patch.dict(os.environ, {"DISPLAY": ":0"}), patch("sys.platform", "linux"):
                self.assertTrue(should_open_browser(False))
                self.assertFalse(should_open_browser(True))

            with patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-0"}), patch("sys.platform", "linux"):
                self.assertTrue(should_open_browser(False))

        # Verify main() does not call webbrowser.open when KRIS_HEADLESS=true
        with patch.dict(os.environ, {"KRIS_HEADLESS": "true"}), \
             patch("app.web.__main__._already_running", return_value=True), \
             patch("app.web.__main__.webbrowser.open") as mock_open, \
             patch("sys.argv", ["app.web"]):
            from app.web.__main__ import main as web_main
            web_main()
            mock_open.assert_not_called()


class TestOneDataFolder(unittest.TestCase):
    def setUp(self) -> None:
        reset_logging()

    def tearDown(self) -> None:
        reset_logging()
        setup_logging(force_reconfigure=True)

    def test_kris_data_dir_moves_every_location(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_root = Path(tmp) / "portable_data"
            env = {
                "KRIS_DATA_DIR": str(data_root),
                "KRIS_RESEARCH_ENABLED": "true",
                "KRIS_DIGEST_ENABLED": "true",
                "KRIS_CLOUD_ENABLED": "true",
                "KRIS_CLOUD_BASE_URL": "http://localhost:20128/v1",
                "KRIS_CLOUD_MODEL": "claude-sonnet-4",
                "KRIS_CLOUD_API_KEY": "test-key-1234",
            }
            with patch.dict(os.environ, env, clear=False):
                os.environ.pop("MEMORY_DB_PATH", None)
                os.environ.pop("KRIS_MEMORY_DB_PATH", None)
                settings = Settings(
                    ai_provider="mock",
                    ai_model="mock-v1",
                    memory_backend="sqlite",
                    data_dir=str(data_root),
                )
                agent = create_agent(settings=settings)
                try:
                    self.assertEqual(agent.data_dir, data_root.resolve())
                    self.assertTrue((data_root / "kris_memory.db").is_file())
                    self.assertTrue((data_root / "kris_personal.db").is_file())
                    self.assertTrue((data_root / "kris_research.db").is_file())
                    self.assertTrue((data_root / "kris_digest.db").is_file())
                    self.assertEqual(agent.uploads_dir, data_root.resolve() / "uploads")
                    self.assertEqual(
                        Path(agent.digest.store.db_path).resolve(),
                        (data_root / "kris_digest.db").resolve(),
                    )
                    self.assertEqual(
                        agent.cloud.log.path.resolve(),
                        (data_root / "logs" / "cloud_sends.jsonl").resolve(),
                    )
                    self.assertEqual(
                        default_auth_path().resolve(),
                        (data_root / "phone.json").resolve(),
                    )
                    import logging
                    kris_logger = logging.getLogger("kris")
                    file_handlers = [
                        h for h in kris_logger.handlers if hasattr(h, "baseFilename")
                    ]
                    self.assertTrue(file_handlers)
                    self.assertEqual(
                        Path(file_handlers[0].baseFilename).resolve(),
                        (data_root / "logs" / "kris.log").resolve(),
                    )
                finally:
                    agent.close()
                    reset_logging()

    def test_memory_db_path_still_wins_for_memory_db_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_root = Path(tmp) / "all_data"
            custom_mem = Path(tmp) / "legacy" / "only_mem.db"
            with patch.dict(os.environ, {"KRIS_DATA_DIR": str(data_root)}, clear=False):
                settings = Settings(
                    ai_provider="mock",
                    ai_model="mock-v1",
                    memory_backend="sqlite",
                    memory_db_path=str(custom_mem),
                    data_dir=str(data_root),
                )
                agent = create_agent(settings=settings)
                try:
                    self.assertTrue(custom_mem.is_file())
                    self.assertFalse((data_root / "kris_memory.db").exists())
                    self.assertTrue((data_root / "kris_personal.db").is_file())
                finally:
                    agent.close()
                    reset_logging()

    def test_load_settings_parses_kris_data_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text('KRIS_DATA_DIR="~/my_kris_data"\n', encoding="utf-8")
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("KRIS_DATA_DIR", None)
                s = load_settings(env_file)
                self.assertEqual(s.data_dir, "~/my_kris_data")
                self.assertEqual(resolve_data_dir(s.data_dir), (Path.home() / "my_kris_data").resolve())


class TestTailscaleRemoteAccess(unittest.TestCase):
    TOKEN = "tailscale-test-token"
    PASSWORD = "correct horse battery"

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = PersonalStore(":memory:")
        self.app = KrisWebApp(agent=Agent(settings=Settings(), personal_store=self.store), store=self.store, token=self.TOKEN)
        self.auth = PhoneAuth(Path(self.tmp.name) / "phone.json")
        self.server = create_server(
            self.app,
            0,
            allowed_hosts=["kris-server.tail1234.ts.net"],
            remote_auth=self.auth,
        )
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.store.close()
        self.tmp.cleanup()

    def call(self, method, path, body=None, *, host=None, origin=None, cookie=None, token=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"Host": host or f"127.0.0.1:{self.port}"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        for k, v in (("Origin", origin), ("Cookie", cookie), ("X-Kris-Token", token)):
            if v is not None:
                headers[k] = v
        conn.request(method, path, body=json.dumps(body).encode() if body is not None else None, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp, data

    def test_parse_allowed_hosts(self) -> None:
        parsed = parse_allowed_hosts("Kris-Server.tail1234.ts.net, https://other.ts.net:443/, localhost, 127.0.0.1")
        self.assertEqual(parsed, frozenset({"kris-server.tail1234.ts.net", "other.ts.net"}))

    def test_no_password_set_refuses_remote_requests_clearly(self) -> None:
        for path in ("/", "/login", "/api/today"):
            resp, data = self.call("GET", path, host="kris-server.tail1234.ts.net")
            self.assertEqual(resp.status, 403)
            self.assertIn(b"set_password.sh", data)
            self.assertIn(b"Set Kris phone password.bat", data)

    def test_loopback_unchanged_and_unknown_host_forbidden(self) -> None:
        # Loopback works with token only (no password/cookie needed)
        resp, page = self.call("GET", "/")
        self.assertEqual(resp.status, 200)
        self.assertIn(b'const PHONE = "0" === "1"', page)
        self.assertEqual(self.call("GET", "/api/today", token=self.TOKEN)[0].status, 200)

        # Unknown host -> 403
        self.assertEqual(self.call("GET", "/", host="evil.example")[0].status, 403)
        self.assertEqual(self.call("GET", "/api/today", host="evil.example:443", token=self.TOKEN)[0].status, 403)

    def test_allowed_host_login_cookie_origin_and_lockout(self) -> None:
        # Password set, even while LAN /phone switch (auth.enabled) is False
        self.auth.set_password(self.PASSWORD)
        self.assertFalse(self.auth.enabled)

        remote_host = "kris-server.tail1234.ts.net"
        remote_origin = f"https://{remote_host}"

        # Unauthenticated remote requests -> 303 redirect on '/', 401 on /api/*
        r_root, _ = self.call("GET", "/", host=remote_host)
        self.assertEqual((r_root.status, r_root.getheader("Location")), (303, "/login"))
        r_root_443, _ = self.call("GET", "/", host=f"{remote_host}:443")
        self.assertEqual((r_root_443.status, r_root_443.getheader("Location")), (303, "/login"))
        self.assertEqual(self.call("GET", "/api/today", host=remote_host, token=self.TOKEN)[0].status, 401)
        self.assertEqual(self.call("GET", "/login", host=remote_host)[0].status, 200)

        # Wrong origin refused (http:// or foreign https://)
        self.assertEqual(
            self.call("POST", "/login", {"password": self.PASSWORD}, host=remote_host, origin=f"http://{remote_host}")[0].status,
            403,
        )
        self.assertEqual(
            self.call("POST", "/login", {"password": self.PASSWORD}, host=remote_host, origin="https://evil.example")[0].status,
            403,
        )

        # Valid login sets Secure+HttpOnly+SameSite=Strict cookie
        resp, body = self.call("POST", "/login", {"password": self.PASSWORD}, host=remote_host, origin=remote_origin)
        self.assertEqual(resp.status, 200)
        self.assertTrue(json.loads(body)["ok"])
        set_cookie = resp.getheader("Set-Cookie")
        for flag in ("Secure", "HttpOnly", "SameSite=Strict"):
            self.assertIn(flag, set_cookie)
        cookie = set_cookie.split(";")[0]

        # Authenticated remote requests work with cookie + token (and page enables PHONE mode)
        r_page, page_bytes = self.call("GET", "/", host=remote_host, cookie=cookie)
        self.assertEqual(r_page.status, 200)
        self.assertIn(b'const PHONE = "1" === "1"', page_bytes)
        self.assertEqual(self.call("GET", "/api/today", host=remote_host, cookie=cookie)[0].status, 401)
        self.assertEqual(self.call("GET", "/api/today", host=remote_host, cookie=cookie, token=self.TOKEN)[0].status, 200)
        self.assertEqual(
            self.call("POST", "/api/chat", {"message": "/note hi"}, host=remote_host, origin=remote_origin, cookie=cookie, token=self.TOKEN)[0].status,
            200,
        )
        # Logout invalidates cookie
        self.call("POST", "/logout", {}, host=remote_host, origin=remote_origin, cookie=cookie)
        self.assertEqual(self.call("GET", "/api/today", host=remote_host, cookie=cookie, token=self.TOKEN)[0].status, 401)

        # Lockout after MAX_FAILS_PER_ADDRESS wrong attempts
        for _ in range(MAX_FAILS_PER_ADDRESS):
            r_bad, _ = self.call("POST", "/login", {"password": "wrong-guess"}, host=remote_host, origin=remote_origin)
            self.assertEqual(r_bad.status, 401)
        r_locked, lock_body = self.call("POST", "/login", {"password": self.PASSWORD}, host=remote_host, origin=remote_origin)
        self.assertEqual(r_locked.status, 401)
        self.assertIn(b"Too many wrong passwords", lock_body)


class TestLinuxScriptsAndService(unittest.TestCase):
    def test_scripts_exist_have_lf_endings_and_expected_contents(self) -> None:
        root = Path(__file__).resolve().parent.parent
        scripts_dir = root / "scripts" / "linux"
        expected_files = ("install.sh", "kris.service", "start.sh", "stop.sh", "set_password.sh")
        for name in expected_files:
            path = scripts_dir / name
            self.assertTrue(path.is_file(), f"Missing {path}")
            raw = path.read_bytes()
            self.assertNotIn(b"\r\n", raw, f"{name} must use LF, not CRLF")

        install_text = (scripts_dir / "install.sh").read_text(encoding="utf-8")
        # Ensure no sudo command is executed inside install.sh
        non_comment_lines = [line for line in install_text.splitlines() if not line.strip().startswith("#")]
        self.assertFalse(any("sudo" in line.split() for line in non_comment_lines))
        self.assertIn("3.11", install_text)
        self.assertIn("requirements.txt", install_text)

        service_text = (scripts_dir / "kris.service").read_text(encoding="utf-8")
        for expected in (
            "User=ubuntu",
            "WorkingDirectory=/home/ubuntu/kris",
            "ExecStart=/home/ubuntu/kris/venv/bin/python -m app.web --no-browser",
            "Environment=KRIS_HEADLESS=true",
            "Restart=on-failure",
            "RestartSec=5",
        ):
            self.assertIn(expected, service_text)

        set_pw_text = (scripts_dir / "set_password.sh").read_text(encoding="utf-8")
        self.assertIn("app.web.phone set-password", set_pw_text)


if __name__ == "__main__":
    unittest.main()
