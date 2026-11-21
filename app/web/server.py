"""Local web interface for KRIS AI.

Serves a single chat page plus a small JSON API on 127.0.0.1 only.

Security model (the page is reachable by any program on this PC, and any
website open in the user's browser can try to send requests to it):
- Binds to the loopback interface only; nothing is reachable from the network.
- Host header must be this server's own loopback address (blocks DNS rebinding).
- Every /api call needs a random per-run token. The token is only embedded in
  the page HTML, which other websites cannot read (same-origin policy).
- POST bodies must be JSON and are size-limited; a mismatched Origin is refused.
- Strict Content-Security-Policy, no framing, no caching of responses.
"""

from __future__ import annotations

import datetime as dt
import hmac
import json
import re
import secrets
import sys
import threading
from collections import deque
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, urlsplit

from app.core.logging import get_logger
from app.providers.base import MessageRole

logger = get_logger("web")

MAX_BODY_BYTES = 16 * 1024
PAGE_PATH = Path(__file__).with_name("page.html")
TOKEN_PLACEHOLDER = "__KRIS_TOKEN__"

_SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
        "connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; "
        "frame-ancestors 'none'"
    ),
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}

_ROUTE_TODO_DONE = re.compile(r"^/api/todos/(\d{1,9})/done$")
_ROUTE_REMINDER_CANCEL = re.compile(r"^/api/reminders/(\d{1,9})/cancel$")


class KrisWebApp:
    """Application logic behind the HTTP layer (kept separate so it is easy to test)."""

    def __init__(self, agent: Any, store: Any, token: Optional[str] = None) -> None:
        self.agent = agent
        self.store = store
        self.token = token or secrets.token_urlsafe(32)
        self._agent_lock = threading.Lock()  # the Agent is not thread-safe; one turn at a time
        self._notify_lock = threading.Lock()
        self._notifications: deque[dict[str, Any]] = deque(maxlen=50)
        self._notify_seq = 0

    # ---- Reminders delivered by the background notifier --------------------
    def push_notification(self, reminder: Any) -> None:
        from app.personal import format_due

        with self._notify_lock:
            self._notify_seq += 1
            self._notifications.append(
                {"seq": self._notify_seq, "text": reminder.text, "due": format_due(reminder.due_at)}
            )

    def notifications_after(self, seq: int) -> dict[str, Any]:
        with self._notify_lock:
            items = [n for n in self._notifications if n["seq"] > seq]
            return {"latest": self._notify_seq, "items": items}

    # ---- Chat ---------------------------------------------------------------
    def chat(self, message: str) -> dict[str, Any]:
        text = message.strip()
        if not text:
            return {"ok": False, "error": "Message is empty."}

        if text.startswith("/") or text.lower() == "help":
            return {"ok": True, "reply": self._run_command(text), "model": "command"}

        with self._agent_lock:
            response = self.agent.process(text)
            model = getattr(self.agent.provider, "last_model", None) or getattr(self.agent.provider, "model", "")
        if response.success:
            return {"ok": True, "reply": response.content, "model": model}
        return {"ok": False, "error": response.error or "Unknown error."}

    def _run_command(self, text: str) -> str:
        """Reuse the CLI's command handling so /today, /remind, /status ... work identically."""
        from app.interfaces.cli import CLI

        output: list[str] = []
        cli = CLI(agent=self.agent, output_fn=output.append, use_color=False, personal_store=self.store)
        with self._agent_lock:
            handled = cli.handle_command(text)
        if not handled:
            return "Unknown command. Type /help for the list."
        return "\n".join(part.strip("\n") for part in output).strip()

    def history(self) -> list[dict[str, str]]:
        """User and assistant turns from the current session (tool payloads are not shown)."""
        with self._agent_lock:
            messages = self.agent.memory.get_messages()
        return [
            {"role": m.role.value, "content": m.content}
            for m in messages
            if m.role in (MessageRole.USER, MessageRole.ASSISTANT) and m.content
        ]

    # ---- Today panel ----------------------------------------------------------
    def today(self) -> dict[str, Any]:
        from app.personal import format_due

        reminders = self.store.list_reminders()
        todos = self.store.list_todos()
        return {
            "date": dt.date.today().strftime("%A %d %B %Y"),
            "model": getattr(self.agent.provider, "model", ""),
            "reminders": [{"id": r.id, "text": r.text, "when": format_due(r.due_at)} for r in reminders],
            "todos": [{"id": t.id, "text": t.text, "due": format_due(t.due_at)} for t in todos],
        }

    def complete_todo(self, todo_id: int) -> dict[str, Any]:
        todo = self.store.complete_todo(todo_id)
        return {"ok": bool(todo and todo.done)}

    def cancel_reminder(self, reminder_id: int) -> dict[str, Any]:
        return {"ok": self.store.cancel_reminder(reminder_id)}

    def render_page(self) -> bytes:
        return PAGE_PATH.read_text(encoding="utf-8").replace(TOKEN_PLACEHOLDER, self.token).encode("utf-8")


def make_handler(app: KrisWebApp, port: int) -> type[BaseHTTPRequestHandler]:
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    allowed_origins = {f"http://{h}" for h in allowed_hosts}

    class Handler(BaseHTTPRequestHandler):
        server_version = "KRIS"
        sys_version = ""

        def log_message(self, fmt: str, *args: Any) -> None:  # route access logs to KRIS logger
            logger.debug("web %s", fmt % args)

        # ---- helpers ----------------------------------------------------------
        def _send(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            for key, value in _SECURITY_HEADERS.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, payload: Any) -> None:
            self._send(status, json.dumps(payload).encode("utf-8"), "application/json; charset=utf-8")

        def _host_ok(self) -> bool:
            return self.headers.get("Host", "") in allowed_hosts

        def _token_ok(self) -> bool:
            supplied = self.headers.get("X-Kris-Token", "")
            return hmac.compare_digest(supplied.encode(), app.token.encode())

        def _guard(self, require_token: bool) -> bool:
            if not self._host_ok():
                self._json(HTTPStatus.FORBIDDEN, {"error": "Forbidden host."})
                return False
            origin = self.headers.get("Origin")
            if origin is not None and origin not in allowed_origins:
                self._json(HTTPStatus.FORBIDDEN, {"error": "Forbidden origin."})
                return False
            if require_token and not self._token_ok():
                self._json(HTTPStatus.UNAUTHORIZED, {"error": "Missing or invalid token."})
                return False
            return True

        def _read_json(self) -> Optional[dict[str, Any]]:
            if not self.headers.get("Content-Type", "").startswith("application/json"):
                self._json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": "JSON body required."})
                return None
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = -1
            if not 0 <= length <= MAX_BODY_BYTES:
                self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "Body too large."})
                return None
            try:
                data = json.loads(self.rfile.read(length) or b"{}")
            except (ValueError, UnicodeDecodeError):
                data = None
            if not isinstance(data, dict):
                self._json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON object."})
                return None
            return data

        # ---- routes -------------------------------------------------------------
        def do_GET(self) -> None:  # noqa: N802 (stdlib naming)
            url = urlsplit(self.path)
            if url.path == "/healthz":
                if self._guard(require_token=False):
                    self._json(HTTPStatus.OK, {"app": "kris"})
                return
            if url.path == "/":
                if self._guard(require_token=False):
                    self._send(HTTPStatus.OK, app.render_page(), "text/html; charset=utf-8")
                return
            if not url.path.startswith("/api/"):
                self._json(HTTPStatus.NOT_FOUND, {"error": "Not found."})
                return
            if not self._guard(require_token=True):
                return
            try:
                if url.path == "/api/today":
                    self._json(HTTPStatus.OK, app.today())
                elif url.path == "/api/history":
                    self._json(HTTPStatus.OK, {"messages": app.history()})
                elif url.path == "/api/notifications":
                    after = parse_qs(url.query).get("after", ["0"])[0]
                    self._json(HTTPStatus.OK, app.notifications_after(int(after) if after.isdigit() else 0))
                else:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "Not found."})
            except Exception as exc:
                logger.exception("GET %s failed: %s", url.path, type(exc).__name__)
                self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Internal error."})

        def do_POST(self) -> None:  # noqa: N802
            path = urlsplit(self.path).path
            if not self._guard(require_token=True):
                return
            data = self._read_json()
            if data is None:
                return
            try:
                if path == "/api/chat":
                    message = data.get("message")
                    if not isinstance(message, str):
                        self._json(HTTPStatus.BAD_REQUEST, {"error": "'message' must be a string."})
                        return
                    self._json(HTTPStatus.OK, app.chat(message))
                elif match := _ROUTE_TODO_DONE.match(path):
                    self._json(HTTPStatus.OK, app.complete_todo(int(match.group(1))))
                elif match := _ROUTE_REMINDER_CANCEL.match(path):
                    self._json(HTTPStatus.OK, app.cancel_reminder(int(match.group(1))))
                else:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "Not found."})
            except Exception as exc:
                logger.exception("POST %s failed: %s", path, type(exc).__name__)
                self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Internal error."})

    return Handler


class _LoopbackServer(ThreadingHTTPServer):
    # On Windows SO_REUSEADDR lets a second process bind the same port; refuse that instead.
    allow_reuse_address = sys.platform != "win32"


def create_server(app: KrisWebApp, port: int) -> ThreadingHTTPServer:
    """Create (but do not start) the HTTP server bound to loopback only."""
    server = _LoopbackServer(("127.0.0.1", port), make_handler(app, port))
    if port == 0:  # tests: rebuild handler with the real assigned port
        actual = server.server_address[1]
        server.RequestHandlerClass = make_handler(app, actual)
    server.daemon_threads = True
    return server
