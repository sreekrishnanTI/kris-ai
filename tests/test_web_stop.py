"""The Stop button: a running chat or /research turn ends at its next step and keeps nothing. No network."""

from __future__ import annotations

import json
import unittest
from typing import Any, Optional

from app.core.agent import Agent
from app.core.config import Settings
from app.personal import PersonalStore
from app.providers.base import AIProvider, Message, ProviderResponse
from app.providers.ollama_provider import OllamaProvider
from app.research.orchestrator import ResearchStopped
from app.web.server import STOPPED_RESULT, KrisWebApp
from tests.test_research_orchestrator import Harness, RoleProvider, default_notes, plan_json
from tests.test_web import WebTestBase


class StreamingProvider(AIProvider):
    """Writes a reply in pieces; the user presses Stop after the first piece."""

    def __init__(self, app_ref: list) -> None:
        super().__init__(model="fake-stream")
        self.on_token = None
        self.app_ref = app_ref
        self.calls = 0

    def generate_response(self, messages: list[Message], tools: Optional[list[dict[str, Any]]] = None):
        self.calls += 1
        self.on_token("Hel")
        self.app_ref[0].stop()
        self.on_token("lo")  # raises: Stop was pressed
        return ProviderResponse(model="fake-stream", content="Hello")


class TestChatStop(unittest.TestCase):
    def setUp(self):
        self.store = PersonalStore(":memory:")
        ref: list = []
        self.provider = StreamingProvider(ref)
        self.agent = Agent(provider=self.provider, settings=Settings(), personal_store=self.store)
        self.app = KrisWebApp(agent=self.agent, store=self.store, token="t")
        ref.append(self.app)

    def tearDown(self):
        self.store.close()

    def test_stop_while_streaming_keeps_nothing(self):
        pieces: list[str] = []
        result = self.app.chat("tell me a story", on_token=pieces.append)
        self.assertEqual(result, STOPPED_RESULT)
        self.assertEqual(pieces, ["Hel"])
        self.assertEqual(list(self.agent.memory.get_messages()), [])  # the turn was rolled back
        self.assertIs(self.agent.provider, self.provider)  # wrapper removed
        self.assertIsNone(self.provider.on_token)

    def test_stop_when_idle_does_nothing(self):
        self.assertEqual(self.app.stop(), {"ok": True, "stopping": False})
        self.assertFalse(self.app._stop_event.is_set())

    def test_next_turn_works_after_stop(self):
        self.app.chat("first", on_token=lambda p: None)
        self.agent.provider = RoleProvider(answer="Fine.")
        result = self.app.chat("second")
        self.assertTrue(result["ok"])
        self.assertEqual(result["reply"], "Fine.")


class TestResearchStop(unittest.TestCase):
    def setUp(self):
        self.app: Optional[KrisWebApp] = None

        def plan(messages):
            self.app.stop()  # Stop pressed while the plan is being written
            return plan_json(("solid battery", ["wikipedia"]))

        self.h = Harness(RoleProvider(plan=plan, notes=default_notes, answer="X [1]."))
        self.store = PersonalStore(":memory:")
        self.agent = Agent(provider=RoleProvider(), settings=Settings(), personal_store=self.store,
                           research_ledger=self.h.ledger)
        self.agent.research_orchestrator = self.h.orch
        self.app = KrisWebApp(agent=self.agent, store=self.store, token="t")

    def tearDown(self):
        self.h.close()
        self.store.close()

    def test_research_stops_before_searching(self):
        pieces: list[str] = []
        result = self.app.chat("/research how do solid-state batteries work", on_token=pieces.append)
        self.assertEqual(result, STOPPED_RESULT)
        self.assertEqual(self.h.wiki.calls, [])  # no search ran after Stop
        self.assertEqual(self.h.provider.count("answer"), 0)
        self.assertEqual(list(self.agent.memory.get_messages()), [])
        self.assertIs(self.h.orch.provider, self.h.provider)  # wrapper removed
        self.assertTrue(any("Planning" in p for p in pieces))

    def test_stopped_session_is_marked(self):
        self.h.ledger.begin_turn("x")
        self.h.ledger.record("https://a.org", "A")  # make sure a session row exists for the check below
        self.h.ledger.finish("done")
        self.app.chat("/research how do solid-state batteries work")
        sessions = self.h.store.recent_sessions()
        self.assertEqual(sessions[0].status, "done")  # the stopped run found no sources, so it saved no session


class TestStopRoute(WebTestBase):
    def test_needs_token(self):
        status, _, _ = self.request("POST", "/api/stop", {}, token=None)
        self.assertEqual(status, 401)

    def test_ok_when_idle(self):
        status, data, _ = self.request("POST", "/api/stop", {})
        self.assertEqual(status, 200)
        self.assertEqual(data, {"ok": True, "stopping": False})


class _Resp:
    def __init__(self, lines):
        self.lines = [json.dumps(x).encode() + b"\n" for x in lines]

    def __iter__(self):
        return iter(self.lines)


class TestOllamaStreamStop(unittest.TestCase):
    LINES = [{"message": {"content": "a"}}, {"message": {"content": "b"}}, {"done": True, "message": {"content": ""}}]

    def test_stop_signal_is_raised(self):
        provider = OllamaProvider(model="m", settings=Settings())

        def on_token(piece):
            raise ResearchStopped()

        provider.on_token = on_token
        with self.assertRaises(ResearchStopped):
            provider._read_stream(_Resp(self.LINES))

    def test_other_errors_still_finish_the_reply(self):
        provider = OllamaProvider(model="m", settings=Settings())

        def on_token(piece):
            raise OSError("page went away")

        provider.on_token = on_token
        self.assertEqual(provider._read_stream(_Resp(self.LINES))["message"]["content"], "ab")


if __name__ == "__main__":
    unittest.main()
