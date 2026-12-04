"""Tests for Phase 9 Step 1: Optional Cloud Brain (OpenAI-compatible endpoint).

Uses a local ThreadingHTTPServer fake on 127.0.0.1; zero real internet access.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from app.cloud import (
    CloudConfig,
    CloudLog,
    CloudService,
    PendingCloudRequests,
    build_cloud_messages,
    create_cloud_service,
)
from app.core.config import Settings
from app.interfaces.cli import CLI
from app.main import create_agent
from app.memory.persistent import SQLitePersistentMemory
from app.memory.short_term import ShortTermMemory
from app.personal.store import PersonalStore
from app.providers.base import (
    InvalidRequestError,
    Message,
    MessageRole,
    ProviderAuthenticationError,
    ProviderRateLimitError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)
from app.providers.openai_compat_provider import (
    OpenAICompatibleProvider,
    validate_cloud_base_url,
    validate_cloud_model,
)
from app.web.server import KrisWebApp, create_server


class _FakeCloudState:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.mode: str = "ok"  # ok | sse | slow_sse | 401 | 403 | 429 | 500_then_ok | 500 | timeout | leak_key
        self.sse_chunks: list[str] = ["Hello ", "from ", "cloud."]
        self.chunk_delay: float = 0.0
        self.stream_first_sent = threading.Event()
        self.stream_continue = threading.Event()
        self.stream_continue.set()
        self._calls = 0

    def reset(self) -> None:
        self.requests.clear()
        self.mode = "ok"
        self.sse_chunks = ["Hello ", "from ", "cloud."]
        self.chunk_delay = 0.0
        self.stream_first_sent.clear()
        self.stream_continue.set()
        self._calls = 0


def _start_fake_cloud_server() -> tuple[ThreadingHTTPServer, str, _FakeCloudState]:
    state = _FakeCloudState()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            pass

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            body = json.loads(raw.decode("utf-8"))
            state._calls += 1
            state.requests.append({
                "path": self.path,
                "auth": self.headers.get("Authorization", ""),
                "body": body,
            })

            mode = state.mode
            if mode == "401":
                self._err(401, '{"error": "unauthorized"}')
                return
            if mode == "403":
                self._err(403, '{"error": "forbidden"}')
                return
            if mode == "429":
                self.send_response(429)
                self.send_header("Retry-After", "12")
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"error": "rate limit"}')
                return
            if mode == "500":
                self._err(500, '{"error": "server exploded"}')
                return
            if mode == "500_then_ok" and state._calls == 1:
                self._err(500, '{"error": "transient error"}')
                return
            if mode == "leak_key":
                auth = self.headers.get("Authorization", "")
                self._err(400, json.dumps({"error": f"bad auth {auth}"}))
                return
            if mode == "timeout":
                time.sleep(1.5)
                try:
                    self._err(504, '{"error": "late"}')
                except OSError:
                    pass
                return

            if body.get("stream") or mode in {"sse", "slow_sse"}:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for idx, piece in enumerate(state.sse_chunks):
                    if mode == "slow_sse" and idx > 0:
                        state.stream_continue.wait(timeout=3.0)
                    chunk = {"choices": [{"delta": {"content": piece}, "finish_reason": None}]}
                    try:
                        self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode("utf-8"))
                        self.wfile.flush()
                    except OSError:
                        return
                    if idx == 0:
                        state.stream_first_sent.set()
                    if state.chunk_delay:
                        time.sleep(state.chunk_delay)
                done_chunk = {
                    "choices": [{"delta": {}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                }
                try:
                    self.wfile.write(f"data: {json.dumps(done_chunk)}\n\n".encode("utf-8"))
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
                except OSError:
                    pass
                return

            resp_body = json.dumps({
                "id": "chatcmpl-test",
                "choices": [{"message": {"role": "assistant", "content": "Non-stream cloud answer."}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 8, "completion_tokens": 4, "total_tokens": 12},
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp_body)))
            self.end_headers()
            self.wfile.write(resp_body)

        def _err(self, code: int, msg: str) -> None:
            data = msg.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    class QuietServer(ThreadingHTTPServer):
        def handle_error(self, request: Any, client_address: Any) -> None:
            pass

    server = QuietServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_address[1]}/v1"
    return server, base_url, state


class TestOpenAICompatibleProvider(unittest.TestCase):
    server: ThreadingHTTPServer
    base_url: str
    state: _FakeCloudState

    @classmethod
    def setUpClass(cls) -> None:
        cls.server, cls.base_url, cls.state = _start_fake_cloud_server()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self) -> None:
        self.state.reset()
        self.settings = Settings(ai_provider="mock", ai_model="mock-v1", memory_backend="in_memory")
        self.secret_key = "cloud-secret-token-998877"
        self.provider = OpenAICompatibleProvider(
            model="claude-sonnet-4",
            base_url=self.base_url,
            api_key=self.secret_key,
            settings=self.settings,
            timeout=5.0,
        )

    def test_base_url_validation_rules(self) -> None:
        self.assertEqual(validate_cloud_base_url("https://api.example.com/v1/"), "https://api.example.com/v1")
        self.assertEqual(validate_cloud_base_url("http://localhost:20128/v1"), "http://localhost:20128/v1")
        self.assertEqual(validate_cloud_base_url("http://127.0.0.1:20128/v1"), "http://127.0.0.1:20128/v1")
        self.assertEqual(validate_cloud_base_url("http://[::1]:20128/v1"), "http://[::1]:20128/v1")

        for bad in (
            "",
            "http://example.com/v1",
            "http://192.168.1.10:20128/v1",
            "ftp://localhost/v1",
            "https://user:pass@api.example.com/v1",
        ):
            with self.assertRaises(InvalidRequestError, msg=f"Should reject {bad!r}"):
                validate_cloud_base_url(bad)

    def test_model_validation_refuses_empty_and_auto(self) -> None:
        for bad in ("", "   ", "auto", "AUTO"):
            with self.assertRaises(InvalidRequestError):
                validate_cloud_model(bad)
        self.assertEqual(validate_cloud_model("claude-sonnet-4"), "claude-sonnet-4")

    def test_request_format_auth_header_and_no_tools(self) -> None:
        msgs = [
            Message(role=MessageRole.SYSTEM, content="Be concise."),
            Message(role=MessageRole.USER, content="Explain SQLite WAL."),
        ]
        resp = self.provider.generate_response(msgs, tools=[{"name": "secret_tool"}])
        self.assertEqual(resp.content, "Non-stream cloud answer.")
        self.assertEqual(len(self.state.requests), 1)
        req = self.state.requests[0]
        self.assertEqual(req["path"], "/v1/chat/completions")
        self.assertEqual(req["auth"], f"Bearer {self.secret_key}")
        self.assertEqual(req["body"]["model"], "claude-sonnet-4")
        self.assertIs(req["body"]["stream"], False)
        self.assertNotIn("tools", req["body"])
        self.assertEqual(
            req["body"]["messages"],
            [
                {"role": "system", "content": "Be concise."},
                {"role": "user", "content": "Explain SQLite WAL."},
            ],
        )

    def test_rejects_tool_role_messages(self) -> None:
        with self.assertRaises(InvalidRequestError):
            self.provider.generate_response([Message(role=MessageRole.TOOL, content='{"ok": true}')])

    def test_sse_streaming_and_stops_stream(self) -> None:
        seen: list[str] = []
        self.provider.on_token = seen.append
        resp = self.provider.generate_response([Message(role=MessageRole.USER, content="Stream please")])
        self.assertEqual(resp.content, "Hello from cloud.")
        self.assertEqual(seen, ["Hello ", "from ", "cloud."])
        self.assertIs(self.state.requests[0]["body"]["stream"], True)
        self.assertEqual(resp.usage["total_tokens"], 15)

        class StopNow(Exception):
            stops_stream = True

        seen.clear()

        def stop_on_second(piece: str) -> None:
            seen.append(piece)
            if len(seen) >= 2:
                raise StopNow("stopped")

        self.provider.on_token = stop_on_second
        with self.assertRaises(StopNow):
            self.provider.generate_response([Message(role=MessageRole.USER, content="Stop mid-stream")])
        self.assertEqual(len(seen), 2)

    def test_error_mappings_and_5xx_retry(self) -> None:
        msgs = [Message(role=MessageRole.USER, content="Test")]

        self.state.mode = "401"
        with self.assertRaises(ProviderAuthenticationError):
            self.provider.generate_response(msgs)

        self.state.mode = "403"
        with self.assertRaises(ProviderAuthenticationError):
            self.provider.generate_response(msgs)

        self.state.mode = "429"
        with self.assertRaises(ProviderRateLimitError) as ctx_429:
            self.provider.generate_response(msgs)
        self.assertEqual(ctx_429.exception.retry_after, 12.0)

        self.state.reset()
        self.state.mode = "500_then_ok"
        with patch("time.sleep"):
            resp = self.provider.generate_response(msgs)
        self.assertEqual(resp.content, "Non-stream cloud answer.")
        self.assertEqual(len(self.state.requests), 2)

        self.state.reset()
        self.state.mode = "500"
        with patch("time.sleep"):
            with self.assertRaises(ProviderUnavailableError):
                self.provider.generate_response(msgs)
        self.assertEqual(len(self.state.requests), 2)

        fast_provider = OpenAICompatibleProvider(
            model="claude-sonnet-4",
            base_url=self.base_url,
            api_key=self.secret_key,
            settings=self.settings,
            timeout=1.0,
        )
        self.state.reset()
        self.state.mode = "timeout"
        with self.assertRaises(ProviderTimeoutError):
            fast_provider.generate_response(msgs)

    def test_key_never_appears_in_repr_exceptions_or_logs(self) -> None:
        self.assertNotIn(self.secret_key, repr(self.provider))
        self.state.mode = "leak_key"
        with self.assertRaises(InvalidRequestError) as ctx:
            self.provider.generate_response([Message(role=MessageRole.USER, content="Hi")])
        self.assertNotIn(self.secret_key, str(ctx.exception))

        self.state.reset()
        self.state.mode = "500_then_ok"
        with patch("time.sleep"), self.assertLogs("kris.provider.openai_compat", level="WARNING") as logs:
            self.provider.generate_response([Message(role=MessageRole.USER, content="Hi")])
        self.assertNotIn(self.secret_key, "\n".join(logs.output))


class TestCloudContextPendingAndLog(unittest.TestCase):
    def test_context_excludes_sensitive_messages_and_respects_n(self) -> None:
        recent = [
            Message(role=MessageRole.SYSTEM, content="Local system prompt"),
            Message(role=MessageRole.USER, content="First chat question"),
            Message(role=MessageRole.ASSISTANT, content="First chat answer"),
            Message(role=MessageRole.USER, content="Read this\n\n[Attached file: secret.pdf - read it with read_document]"),
            Message(role=MessageRole.TOOL, content='{"text": "<document_text>PRIVATE</document_text>"}', name="read_document"),
            Message(role=MessageRole.ASSISTANT, content="<document_text>More private doc text</document_text>"),
            Message(role=MessageRole.USER, content="[PERSISTENT MEMORY CONTEXT]\nUSER PREFERENCES:\n- pin: 1234"),
            Message(role=MessageRole.USER, content="/remind Pay rent @ tomorrow 9am"),
            Message(role=MessageRole.USER, content="Second chat question"),
            Message(role=MessageRole.ASSISTANT, content="Second chat answer"),
            Message(role=MessageRole.USER, content="Third chat question"),
        ]
        msgs, preview = build_cloud_messages(
            "Compare Raft and Paxos",
            recent,
            n=2,
            model="claude-sonnet-4",
            label="OmniRoute",
        )
        self.assertEqual(preview.model, "claude-sonnet-4")
        self.assertEqual(preview.label, "OmniRoute")
        self.assertEqual(preview.history, 2)
        self.assertEqual(msgs[0].role, MessageRole.SYSTEM)
        self.assertEqual(msgs[1].content, "Second chat answer")
        self.assertEqual(msgs[2].content, "Third chat question")
        self.assertEqual(msgs[3].content, "Compare Raft and Paxos")
        joined = "\n".join(m.content for m in msgs)
        for forbidden in ("secret.pdf", "<document_text>", "PRIVATE", "USER PREFERENCES", "/remind", "Local system prompt"):
            self.assertNotIn(forbidden, joined)
        self.assertEqual(preview.chars, sum(len(m.content) for m in msgs))

    def test_pending_requests_confirm_once_cancel_expiry_and_limit(self) -> None:
        now = [100.0]
        pending = PendingCloudRequests(ttl_seconds=300.0, max_pending=5, clock=lambda: now[0])
        sample_msgs = [Message(role=MessageRole.USER, content="Q")]

        req_id = pending.create("Q", sample_msgs)
        self.assertIsNotNone(pending.get(req_id))
        taken = pending.confirm(req_id)
        self.assertIsNotNone(taken)
        self.assertEqual(taken.question, "Q")
        # Confirm works once only
        self.assertIsNone(pending.confirm(req_id))

        # Cancel works
        cancel_id = pending.create("Q2", sample_msgs)
        self.assertTrue(pending.cancel(cancel_id))
        self.assertFalse(pending.cancel(cancel_id))
        self.assertIsNone(pending.confirm(cancel_id))

        # Expiry after 5 minutes (300s)
        exp_id = pending.create("Q3", sample_msgs)
        now[0] += 301.0
        self.assertIsNone(pending.confirm(exp_id))

        # Max 5 pending evicts oldest
        ids = [pending.create(f"Q-{i}", sample_msgs) for i in range(6)]
        self.assertIsNone(pending.get(ids[0]))
        for kept_id in ids[1:]:
            self.assertIsNotNone(pending.get(kept_id))

    def test_cloud_log_has_metadata_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "cloud_sends.jsonl"
            clog = CloudLog(log_path)
            clog.record(
                model="claude-sonnet-4",
                label="OmniRoute",
                purpose="deep",
                chars=412,
                history=2,
                ok=True,
            )
            clog.record(
                model="claude-sonnet-4",
                label="OmniRoute",
                purpose="deep",
                chars=200,
                history=0,
                ok=False,
                error="Failed with Bearer secret_abc12345678901234567890",
                custom_secrets=["my-custom-secret-999"],
            )
            raw = log_path.read_text(encoding="utf-8")
            self.assertNotIn("secret_abc12345678901234567890", raw)
            entries = clog.recent(10)
            self.assertEqual(len(entries), 2)
            self.assertEqual(set(entries[0].keys()), {"time", "model", "label", "purpose", "chars", "history", "ok"})
            self.assertEqual(entries[0]["purpose"], "deep")
            self.assertEqual(entries[0]["chars"], 412)
            self.assertTrue(entries[0]["ok"])
            self.assertFalse(entries[1]["ok"])


class TestCloudConfigAndWiring(unittest.TestCase):
    def test_disabled_by_default_in_create_agent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=False):
            for key in ("KRIS_CLOUD_ENABLED", "KRIS_CLOUD_MODEL", "KRIS_CLOUD_BASE_URL", "KRIS_CLOUD_API_KEY"):
                os.environ.pop(key, None)
            settings = Settings(ai_provider="mock", ai_model="mock-v1", memory_backend="sqlite", memory_db_path=str(Path(tmp) / "m.db"))
            agent = create_agent(settings=settings)
            try:
                self.assertIsNone(agent.cloud)
            finally:
                agent.close()

    def test_bad_cloud_config_leaves_cloud_off_without_crashing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            os.environ,
            {
                "KRIS_CLOUD_ENABLED": "true",
                "KRIS_CLOUD_BASE_URL": "http://remote-insecure.example.com/v1",
                "KRIS_CLOUD_MODEL": "auto",
            },
        ):
            settings = Settings(ai_provider="mock", ai_model="mock-v1", memory_backend="in_memory")
            agent = create_agent(settings=settings)
            try:
                self.assertIsNone(agent.cloud)
                self.assertIn("disabled", getattr(agent, "cloud_reason", ""))
            finally:
                agent.close()

        with patch.dict(
            os.environ,
            {"KRIS_CLOUD_ENABLED": "true", "KRIS_CLOUD_BASE_URL": "http://localhost:20128/v1", "KRIS_CLOUD_MODEL": "auto"},
        ):
            svc, reason = create_cloud_service()
            self.assertIsNone(svc)
            self.assertIn("auto", reason)


class TestCLIAndWebCloudIntegration(unittest.TestCase):
    server: ThreadingHTTPServer
    base_url: str
    state: _FakeCloudState

    @classmethod
    def setUpClass(cls) -> None:
        cls.server, cls.base_url, cls.state = _start_fake_cloud_server()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self) -> None:
        self.state.reset()
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = Settings(ai_provider="mock", ai_model="mock-v1", memory_backend="in_memory")
        self.pstore = PersonalStore(":memory:")
        self.persistent = SQLitePersistentMemory(":memory:")
        self.memory = ShortTermMemory(settings=self.settings)

        self.cloud_key = "test-cloud-secret-554433"
        self.cloud_cfg = CloudConfig(
            enabled=True,
            base_url=self.base_url,
            api_key=self.cloud_key,
            model="claude-sonnet-4",
            name="OmniRoute",
            timeout=10.0,
            history_messages=4,
        )
        self.cloud_provider = OpenAICompatibleProvider(
            model=self.cloud_cfg.model,
            base_url=self.cloud_cfg.base_url,
            api_key=self.cloud_cfg.api_key,
            settings=self.settings,
            timeout=self.cloud_cfg.timeout,
        )
        self.cloud_log = CloudLog(Path(self.tmp.name) / "cloud_sends.jsonl")
        self.cloud = CloudService(config=self.cloud_cfg, provider=self.cloud_provider, log=self.cloud_log)

        self.mock_agent = MagicMock()
        self.mock_agent.settings = self.settings
        self.mock_agent.memory = self.memory
        self.mock_agent.persistent_memory = self.persistent
        self.mock_agent.cloud = self.cloud
        self.mock_agent.cloud_reason = "enabled"

    def tearDown(self) -> None:
        self.persistent.close()
        self.pstore.close()
        self.tmp.cleanup()

    def test_cli_deep_confirm_decline_and_cloud_status(self) -> None:
        # 1. Decline sends nothing
        outputs: list[str] = []
        cli = CLI(agent=self.mock_agent, input_fn=lambda _p: "n", output_fn=outputs.append, use_color=False, personal_store=self.pstore)
        self.assertTrue(cli.handle_command("/deep Why use WAL mode?"))
        self.assertEqual(len(self.state.requests), 0)
        self.assertTrue(any("Cancelled." in o for o in outputs))

        # 2. Confirm sends, saves prefixed turn, and logs metadata
        outputs.clear()
        cli_yes = CLI(agent=self.mock_agent, input_fn=lambda _p: "y", output_fn=outputs.append, use_color=False, personal_store=self.pstore)
        self.assertTrue(cli_yes.handle_command("/deep Why use WAL mode?"))
        self.assertEqual(len(self.state.requests), 1)
        self.assertTrue(any("[cloud: OmniRoute · claude-sonnet-4]" in o for o in outputs))
        recs = self.persistent.find_records(category="conversation", limit=5)
        self.assertEqual(len(recs), 1)
        self.assertIn("[cloud: OmniRoute · claude-sonnet-4]", recs[0].content)

        # 3. /cloud shows status without API key + last log line, and /help mentions both
        outputs.clear()
        self.assertTrue(cli_yes.handle_command("/cloud"))
        cloud_out = "\n".join(outputs)
        self.assertIn("OmniRoute", cloud_out)
        self.assertIn("claude-sonnet-4", cloud_out)
        self.assertIn(self.base_url, cloud_out)
        self.assertNotIn(self.cloud_key, cloud_out)
        self.assertIn("chars", cloud_out)

        help_text = cli_yes.format_help_display()
        self.assertIn("/deep", help_text)
        self.assertIn("/cloud", help_text)

    def test_cli_deep_when_disabled(self) -> None:
        self.mock_agent.cloud = None
        self.mock_agent.cloud_reason = "disabled (KRIS_CLOUD_ENABLED=false)"
        outputs: list[str] = []
        cli = CLI(agent=self.mock_agent, output_fn=outputs.append, use_color=False, personal_store=self.pstore)
        self.assertTrue(cli.handle_command("/deep Hello"))
        self.assertTrue(any("KRIS_CLOUD_ENABLED=true" in o for o in outputs))

    def test_web_deep_disabled_and_attachment_rejected(self) -> None:
        web_app = KrisWebApp(agent=self.mock_agent, store=self.pstore)
        res_attach = web_app.chat("/deep summarise this", attachment="notes.txt")
        self.assertFalse(res_attach["ok"])
        self.assertIn("cannot access attached files", res_attach["error"])

        self.mock_agent.cloud = None
        self.mock_agent.cloud_reason = "disabled (KRIS_CLOUD_ENABLED=false)"
        res_off = web_app.chat("/deep hello")
        self.assertTrue(res_off["ok"])
        self.assertEqual(res_off["model"], "command")
        self.assertIn("KRIS_CLOUD_ENABLED=true", res_off["reply"])

    def test_web_deep_preview_confirm_cancel_and_token_auth(self) -> None:
        web_app = KrisWebApp(agent=self.mock_agent, store=self.pstore)
        http_server = create_server(web_app, 0)
        port = http_server.server_address[1]
        t = threading.Thread(target=http_server.serve_forever, daemon=True)
        t.start()
        try:
            def post_json(path: str, body: dict[str, Any], token: str | None = web_app.token) -> tuple[int, dict[str, Any]]:
                headers = {"Content-Type": "application/json"}
                if token is not None:
                    headers["X-Kris-Token"] = token
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}{path}",
                    data=json.dumps(body).encode("utf-8"),
                    headers=headers,
                    method="POST",
                )
                try:
                    with urllib.request.urlopen(req, timeout=5.0) as resp:
                        return resp.status, json.loads(resp.read().decode("utf-8"))
                except urllib.error.HTTPError as err:
                    try:
                        return err.code, json.loads(err.read().decode("utf-8"))
                    finally:
                        err.close()

            # 1. /deep returns preview card and sends nothing
            code, res = post_json("/api/chat", {"message": "/deep Compare B-tree and LSM tree"})
            self.assertEqual(code, HTTPStatus.OK)
            self.assertTrue(res["ok"])
            self.assertEqual(res["model"], "command")
            self.assertIn("cloud_confirm", res)
            confirm_id = res["cloud_confirm"]["id"]
            self.assertEqual(res["cloud_confirm"]["label"], "OmniRoute")
            self.assertEqual(res["cloud_confirm"]["model"], "claude-sonnet-4")
            self.assertEqual(len(self.state.requests), 0)

            # 2. Missing token on confirm/cancel is refused (401)
            unauth_code, _ = post_json("/api/cloud/confirm", {"id": confirm_id}, token=None)
            self.assertEqual(unauth_code, HTTPStatus.UNAUTHORIZED)
            self.assertEqual(len(self.state.requests), 0)

            # 3. Confirm runs once and returns "<label> · <model>"
            conf_code, conf_res = post_json("/api/cloud/confirm", {"id": confirm_id})
            self.assertEqual(conf_code, HTTPStatus.OK)
            self.assertTrue(conf_res["ok"])
            self.assertEqual(conf_res["reply"], "Hello from cloud.")
            self.assertEqual(conf_res["model"], "OmniRoute · claude-sonnet-4")
            self.assertEqual(len(self.state.requests), 1)

            # Second confirm with same id fails
            conf2_code, conf2_res = post_json("/api/cloud/confirm", {"id": confirm_id})
            self.assertEqual(conf2_code, HTTPStatus.OK)
            self.assertFalse(conf2_res["ok"])

            # 4. Cancel removes pending request without sending
            _, res2 = post_json("/api/chat", {"message": "/deep Second question"})
            cancel_id = res2["cloud_confirm"]["id"]
            can_code, can_res = post_json("/api/cloud/cancel", {"id": cancel_id})
            self.assertEqual(can_code, HTTPStatus.OK)
            self.assertTrue(can_res["cancelled"])
            conf3_code, conf3_res = post_json("/api/cloud/confirm", {"id": cancel_id})
            self.assertFalse(conf3_res["ok"])
            self.assertEqual(len(self.state.requests), 1)

            # 5. Stop button stops a running cloud request mid-stream
            self.state.mode = "slow_sse"
            self.state.stream_first_sent.clear()
            self.state.stream_continue.clear()
            _, res3 = post_json("/api/chat", {"message": "/deep Long cloud reply"})
            stop_req_id = res3["cloud_confirm"]["id"]

            confirm_result_holder: list[tuple[int, dict[str, Any]]] = []

            def run_confirm() -> None:
                confirm_result_holder.append(post_json("/api/cloud/confirm", {"id": stop_req_id}))

            worker = threading.Thread(target=run_confirm, daemon=True)
            worker.start()
            self.assertTrue(self.state.stream_first_sent.wait(timeout=3.0))

            stop_code, stop_res = post_json("/api/stop", {})
            self.assertEqual(stop_code, HTTPStatus.OK)
            self.assertTrue(stop_res["stopping"])
            self.state.stream_continue.set()
            worker.join(timeout=3.0)

            self.assertEqual(len(confirm_result_holder), 1)
            self.assertTrue(confirm_result_holder[0][1].get("stopped"))
        finally:
            http_server.shutdown()
            http_server.server_close()


if __name__ == "__main__":
    unittest.main()
