"""Tests for Phase 11 Step 1: Live mode backend (store, service, streaming, stop, and endpoints)."""

from __future__ import annotations

import http.client
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any, Callable, Optional
from unittest.mock import patch

from app.cloud import CloudConfig, CloudLog, CloudService
from app.core.agent import Agent
from app.core.config import Settings
from app.interfaces.cli import CLI
from app.live import (
    LIVE_SYSTEM_PROMPT,
    LiveService,
    LiveSessionEndedError,
    LiveSessionNotFoundError,
    LiveStore,
    SentenceBuffer,
)
from app.main import create_agent
from app.memory.persistent import SQLitePersistentMemory
from app.memory.short_term import ShortTermMemory
from app.personal.store import PersonalStore
from app.providers.base import AIProvider, Message, MessageRole, ProviderResponse
from app.web.phone import PhoneAuth
from app.web.server import KrisWebApp, create_server


class FakeStreamingProvider(AIProvider):
    """Offline fake provider supporting optional token streaming and controlled pause for Stop tests."""

    def __init__(self, model: str = "fake-live-model", pieces: Optional[list[str]] = None) -> None:
        super().__init__(model=model, settings=Settings())
        self.pieces: list[str] = pieces or ["First sentence. ", "Second sentence!"]
        self.calls: list[dict[str, Any]] = []
        self.on_token: Optional[Callable[[str], None]] = None
        self.pause_after_first = threading.Event()
        self.first_sent = threading.Event()
        self.allow_continue = threading.Event()
        self.allow_continue.set()

    def generate_response(
        self,
        messages: list[Message],
        tools: Optional[list[dict[str, Any]]] = None,
    ) -> ProviderResponse:
        self.validate_messages(messages)
        self.calls.append({"messages": list(messages), "tools": tools})
        collected: list[str] = []
        for idx, piece in enumerate(self.pieces):
            if self.pause_after_first.is_set() and idx > 0:
                self.allow_continue.wait(timeout=3.0)
            collected.append(piece)
            if self.on_token is not None:
                try:
                    self.on_token(piece)
                except Exception as exc:
                    if getattr(exc, "stops_stream", False):
                        raise
            if idx == 0:
                self.first_sent.set()
        return ProviderResponse(content="".join(collected).strip(), model=self.model)


class TestLiveStore(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "kris_live.db"
        self.store = LiveStore(str(self.db_path))

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def test_crud_title_truncation_and_delete(self) -> None:
        sess = self.store.start(brain="local", model="qwen3.5:4b")
        self.assertEqual(sess.title, "")
        self.assertIsNone(sess.ended_at)
        self.assertEqual(sess.turn_count, 0)

        long_question = "A" * 80 + " extra words"
        self.store.add_turn(sess.id, "user", long_question, source="voice")
        self.store.add_turn(sess.id, "assistant", "Short spoken reply.", source="text", latency_ms=123)

        loaded = self.store.get_session(sess.id)
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.title, "A" * 60)
        self.assertEqual(loaded.turn_count, 2)
        self.assertEqual(len(loaded.turns), 2)
        self.assertEqual(loaded.turns[0].source, "voice")
        self.assertEqual(loaded.turns[1].latency_ms, 123)

        renamed = self.store.rename(sess.id, "Morning chat")
        self.assertEqual(renamed.title, "Morning chat")

        ended = self.store.end(sess.id)
        self.assertIsNotNone(ended.ended_at)

        sess2 = self.store.start(brain="local", model="qwen3.5:4b", title="Second")
        listed = self.store.list_sessions(limit=1)
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0].id, sess2.id)

        self.assertTrue(self.store.delete(sess.id))
        self.assertIsNone(self.store.get_session(sess.id))
        self.assertFalse(self.store.delete(sess.id))


class TestSentenceSplitting(unittest.TestCase):
    def test_english_malayalam_and_decimal_numbers(self) -> None:
        buf = SentenceBuffer()
        tokens = [
            "The value is 3",
            ".",
            "5 today. ",
            "Is that clear? ",
            "നമസ്കാരം। ",
            "അടുത്തത് തുടങ്ങാം.",
        ]
        out: list[str] = []
        for tok in tokens:
            out.extend(buf.feed(tok))
        out.extend(buf.flush())
        self.assertEqual(
            out,
            [
                "The value is 3.5 today.",
                "Is that clear?",
                "നമസ്കാരം।",
                "അടുത്തത് തുടങ്ങാം.",
            ],
        )


class TestLiveServiceAndContext(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = LiveStore(":memory:")
        self.local = FakeStreamingProvider("local-4b")
        self.cloud_provider = FakeStreamingProvider("claude-sonnet-4", pieces=["Cloud spoken reply."])
        self.cloud_log = CloudLog(Path(self.tmp.name) / "cloud_sends.jsonl")
        self.cloud_cfg = CloudConfig(
            enabled=True,
            base_url="http://localhost:20128/v1",
            api_key="live-secret-999",
            model="claude-sonnet-4",
            name="OmniRoute",
        )
        self.cloud_service = CloudService(config=self.cloud_cfg, provider=self.cloud_provider, log=self.cloud_log)

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def test_context_isolation_and_history_turn_cap(self) -> None:
        svc = LiveService(self.store, self.local, cloud_service=None, history_turns=2, save_history=True)
        started = svc.start("local")
        sid = started["session_id"]

        # Turn 1, 2, 3 in this live session (history_turns=2 -> keeps last 2 turns = 4 messages)
        svc.turn(sid, "Live Q1", source="voice")
        svc.turn(sid, "Live Q2", source="voice")
        svc.turn(sid, "Live Q3", source="text")

        # Start another live session: must not bleed into session 1
        sid2 = svc.start("local")["session_id"]
        svc.turn(sid2, "Other session secret", source="text")

        svc.turn(sid, "Live Q4", source="voice")
        last_msgs = self.local.calls[-1]["messages"]
        self.assertIsNone(self.local.calls[-1]["tools"])
        self.assertEqual(last_msgs[0].role, MessageRole.SYSTEM)
        self.assertTrue(last_msgs[0].content.startswith(LIVE_SYSTEM_PROMPT))
        self.assertIn("The user just spoke English; reply in that language.", last_msgs[0].content)
        contents = [m.content for m in last_msgs[1:]]
        # Only last 2 turns (Q2, A2, Q3, A3) + new Q4
        self.assertEqual(len(contents), 5)
        self.assertNotIn("Live Q1", contents)
        self.assertNotIn("Other session secret", " ".join(contents))
        self.assertEqual(contents[0], "Live Q2")
        self.assertEqual(contents[-1], "Live Q4")

    def test_cloud_consent_and_metadata_logging(self) -> None:
        svc = LiveService(self.store, self.local, cloud_service=self.cloud_service)
        cfg = svc.config_summary(voice_in=True, voice_out=True)
        self.assertEqual(cfg["brains"], ["local", "cloud"])
        self.assertEqual(cfg["cloud_label"], "OmniRoute")
        self.assertTrue(cfg["voice_in"])
        self.assertTrue(cfg["voice_out"])

        # Without consent -> needs_consent and no session created
        pending = svc.start("cloud", consent=False)
        self.assertTrue(pending["needs_consent"])
        self.assertEqual(pending["label"], "OmniRoute")
        self.assertEqual(pending["model"], "claude-sonnet-4")
        self.assertEqual(svc.list_sessions(), [])

        # With consent -> creates session and logs metadata only
        started = svc.start("cloud", consent=True)
        reply, latency = svc.turn(started["session_id"], "Secret user spoken text", source="voice")
        self.assertEqual(reply, "Cloud spoken reply.")
        self.assertGreaterEqual(latency, 0)

        entries = self.cloud_log.recent(10)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["purpose"], "live")
        self.assertTrue(entries[0]["ok"])
        raw_log = (Path(self.tmp.name) / "cloud_sends.jsonl").read_text(encoding="utf-8")
        self.assertNotIn("Secret user spoken text", raw_log)
        self.assertNotIn("Cloud spoken reply.", raw_log)

    def test_local_works_without_cloud_and_refuses_cloud(self) -> None:
        svc = LiveService(self.store, self.local, cloud_service=None)
        self.assertEqual(svc.config_summary()["brains"], ["local"])
        with self.assertRaises(ValueError):
            svc.start("cloud", consent=True)
        sid = svc.start("local")["session_id"]
        reply, _ = svc.turn(sid, "Hello local", source="text")
        self.assertIn("First sentence.", reply)

    def test_ended_unknown_and_text_limit_refused(self) -> None:
        svc = LiveService(self.store, self.local, cloud_service=None)
        with self.assertRaises(LiveSessionNotFoundError):
            svc.turn(999, "Hi", source="text")
        sid = svc.start("local")["session_id"]
        with self.assertRaises(ValueError):
            svc.turn(sid, "x" * 2001, source="text")
        svc.end(sid)
        with self.assertRaises(LiveSessionEndedError):
            svc.turn(sid, "After end", source="text")

    def test_save_history_false_keeps_nothing_on_disk(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            os.environ,
            {"KRIS_DATA_DIR": tmp, "KRIS_LIVE_SAVE_HISTORY": "false"},
            clear=False,
        ):
            settings = Settings(ai_provider="mock", ai_model="mock-v1", memory_backend="sqlite", data_dir=tmp)
            agent = create_agent(settings=settings)
            try:
                started = agent.live.start("local")
                reply, _ = agent.live.turn(started["session_id"], "Ephemeral question", source="voice")
                self.assertTrue(reply)
                self.assertEqual(len(agent.live.get_session(started["session_id"]).turns), 2)
                self.assertFalse((Path(tmp) / "kris_live.db").exists())
            finally:
                agent.close()


class TestLiveWebEndpointsAndCLI(unittest.TestCase):
    TOKEN = "live-web-token"

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = Settings(ai_provider="mock", ai_model="mock-v1", memory_backend="in_memory")
        self.pstore = PersonalStore(":memory:")
        self.persistent = SQLitePersistentMemory(":memory:")
        self.memory = ShortTermMemory(settings=self.settings)
        # Put sensitive normal chat + personal data to prove Live context ignores all of it
        self.pstore.add_note("Secret PIN note 9876")
        self.memory.add_message(Message(role=MessageRole.USER, content="Normal chat secret 5432"))

        self.local = FakeStreamingProvider("qwen3.5:4b", pieces=["Sentence one. ", "Sentence two! ", "ദയവായി കേൾക്കൂ।"])
        self.live_store = LiveStore(str(Path(self.tmp.name) / "kris_live.db"))
        self.live = LiveService(self.live_store, self.local, cloud_service=None, save_history=True)

        self.agent = Agent(
            provider=self.local,
            memory=self.memory,
            settings=self.settings,
            persistent_memory=self.persistent,
            personal_store=self.pstore,
        )
        self.agent.live = self.live
        self.agent.cloud = None

        self.web_app = KrisWebApp(agent=self.agent, store=self.pstore, token=self.TOKEN)
        self.auth = PhoneAuth(Path(self.tmp.name) / "phone.json")
        self.auth.set_password("correct horse battery")
        self.server = create_server(
            self.web_app,
            0,
            allowed_hosts=["kris-live.tail1234.ts.net"],
            remote_auth=self.auth,
        )
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.live_store.close()
        self.persistent.close()
        self.pstore.close()
        self.tmp.cleanup()

    def call(self, method: str, path: str, body: Optional[dict[str, Any]] = None, *, token: Optional[str] = TOKEN, host: Optional[str] = None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers: dict[str, str] = {"Host": host or f"127.0.0.1:{self.port}"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        if token is not None:
            headers["X-Kris-Token"] = token
        conn.request(method, path, body=json.dumps(body).encode() if body is not None else None, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        return resp.status, raw

    def test_all_live_endpoints_require_token_and_remote_login(self) -> None:
        for method, path, body in (
            ("GET", "/api/live/config", None),
            ("POST", "/api/live/start", {"brain": "local"}),
            ("POST", "/api/live/turn/stream", {"session_id": 1, "text": "Hi", "source": "text"}),
            ("POST", "/api/live/end", {"session_id": 1}),
            ("GET", "/api/live/sessions", None),
            ("GET", "/api/live/sessions/1", None),
            ("POST", "/api/live/sessions/1/rename", {"title": "New"}),
            ("POST", "/api/live/sessions/1/delete", {}),
        ):
            status_no_tok, _ = self.call(method, path, body, token=None)
            self.assertEqual(status_no_tok, 401, msg=f"{method} {path} must require token")
            status_remote, _ = self.call(method, path, body, token=self.TOKEN, host="kris-live.tail1234.ts.net")
            self.assertEqual(status_remote, 401, msg=f"{method} {path} must require login on remote host")

    def test_live_lifecycle_streaming_ndjson_and_404s(self) -> None:
        st, raw = self.call("GET", "/api/live/config")
        self.assertEqual(st, 200)
        cfg = json.loads(raw)
        self.assertEqual(cfg["brains"], ["local"])

        st, raw = self.call("POST", "/api/live/start", {"brain": "local"})
        self.assertEqual(st, 200)
        sid = json.loads(raw)["session_id"]

        # Streaming NDJSON turn
        st, raw = self.call("POST", "/api/live/turn/stream", {"session_id": sid, "text": "Hello Kris", "source": "voice"})
        self.assertEqual(st, 200)
        events = [json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()]
        deltas = [e["delta"] for e in events if "delta" in e]
        sentences = [e["sentence"] for e in events if "sentence" in e]
        done = [e for e in events if e.get("done")]
        self.assertEqual(deltas, ["Sentence one. ", "Sentence two! ", "ദയവായി കേൾക്കൂ।"])
        self.assertEqual(sentences, ["Sentence one.", "Sentence two!", "ദയവായി കേൾക്കൂ।"])
        self.assertEqual(len(done), 1)
        self.assertTrue(done[0]["ok"])

        # Context sent to provider excluded normal chat secret and personal note
        sent_text = " ".join(m.content for m in self.local.calls[-1]["messages"])
        self.assertNotIn("9876", sent_text)
        self.assertNotIn("5432", sent_text)

        # Get, rename, list, end, delete, and 404 checks
        st, raw = self.call("GET", f"/api/live/sessions/{sid}")
        self.assertEqual(st, 200)
        self.assertEqual(len(json.loads(raw)["session"]["turns"]), 2)

        st, _ = self.call("POST", f"/api/live/sessions/{sid}/rename", {"title": "Renamed session"})
        self.assertEqual(st, 200)
        st, raw = self.call("GET", "/api/live/sessions")
        self.assertEqual(json.loads(raw)["sessions"][0]["title"], "Renamed session")

        st, _ = self.call("POST", "/api/live/end", {"session_id": sid})
        self.assertEqual(st, 200)
        st_ended, _ = self.call("POST", "/api/live/turn/stream", {"session_id": sid, "text": "More", "source": "text"})
        self.assertEqual(st_ended, 400)

        st, _ = self.call("POST", f"/api/live/sessions/{sid}/delete", {})
        self.assertEqual(st, 200)
        self.assertEqual(self.call("GET", f"/api/live/sessions/{sid}")[0], 404)
        self.assertEqual(self.call("POST", "/api/live/turn/stream", {"session_id": sid, "text": "Hi", "source": "text"})[0], 404)
        self.assertEqual(self.call("POST", "/api/live/end", {"session_id": 9999})[0], 404)

    def test_stop_mid_reply_saves_user_turn_only(self) -> None:
        st, raw = self.call("POST", "/api/live/start", {"brain": "local"})
        sid = json.loads(raw)["session_id"]

        self.local.pause_after_first.set()
        self.local.first_sent.clear()
        self.local.allow_continue.clear()

        result_holder: list[tuple[int, bytes]] = []

        def run_turn() -> None:
            result_holder.append(
                self.call("POST", "/api/live/turn/stream", {"session_id": sid, "text": "Barge in please", "source": "voice"})
            )

        t = threading.Thread(target=run_turn, daemon=True)
        t.start()
        self.assertTrue(self.local.first_sent.wait(timeout=3.0))

        stop_st, stop_raw = self.call("POST", "/api/stop", {})
        self.assertEqual(stop_st, 200)
        self.assertTrue(json.loads(stop_raw)["stopping"])
        self.local.allow_continue.set()
        t.join(timeout=3.0)

        turn_st, turn_raw = result_holder[0]
        self.assertEqual(turn_st, 200)
        events = [json.loads(line) for line in turn_raw.decode("utf-8").splitlines() if line.strip()]
        done = events[-1]
        self.assertTrue(done["done"])
        self.assertFalse(done["ok"])
        self.assertTrue(done["stopped"])

        # Only user text saved, no assistant reply
        sess = self.live.get_session(sid)
        self.assertEqual(len(sess.turns), 1)
        self.assertEqual(sess.turns[0].role, "user")
        self.assertEqual(sess.turns[0].text, "Barge in please")

    def test_cli_live_history_and_help(self) -> None:
        res = self.live.start("local")
        self.live.turn(res["session_id"], "Tell me a short story", source="voice")
        outputs: list[str] = []
        cli = CLI(agent=self.agent, output_fn=outputs.append, use_color=False, personal_store=self.pstore)
        self.assertTrue(cli.handle_command("/live_history"))
        joined = "\n".join(outputs)
        self.assertIn("Tell me a short story", joined)
        self.assertIn("local", joined)
        self.assertIn("/live_history", cli.format_help_display())


if __name__ == "__main__":
    unittest.main()
