"""Replies stream word by word: Ollama's stream is read piece by piece and passed to the web page."""

from __future__ import annotations

import http.client
import json
import threading
import unittest
from unittest.mock import MagicMock, patch

from app.core.agent import Agent
from app.core.config import Settings
from app.personal import PersonalStore
from app.providers.base import Message, MessageRole, ProviderResponse
from app.providers.dual_provider import DualModelProvider
from app.providers.mock_provider import MockProvider
from app.providers.ollama_provider import OllamaProvider
from app.web.server import KrisWebApp, create_server

TOKEN = "stream-test-token"


def _stream_response(lines):
    resp = MagicMock()
    resp.__iter__.return_value = iter([json.dumps(x).encode() + b"\n" for x in lines])
    resp.__enter__.return_value = resp
    return resp


class TestOllamaStreaming(unittest.TestCase):
    def setUp(self):
        self.provider = OllamaProvider(model="dolphin-llama3:8b")
        self.messages = [Message(role=MessageRole.USER, content="Hi")]

    @patch("urllib.request.urlopen")
    def test_pieces_are_passed_on_and_joined(self, mock_urlopen):
        mock_urlopen.return_value = _stream_response([
            {"message": {"role": "assistant", "content": "Hello"}, "done": False},
            {"message": {"role": "assistant", "content": " there"}, "done": False},
            {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 2},
        ])
        pieces = []
        self.provider.on_token = pieces.append
        response = self.provider.generate_response(self.messages)
        self.assertEqual(pieces, ["Hello", " there"])
        self.assertEqual(response.content, "Hello there")
        self.assertIs(json.loads(mock_urlopen.call_args[0][0].data)["stream"], True)

    @patch("urllib.request.urlopen")
    def test_error_inside_the_stream_raises_provider_error(self, mock_urlopen):
        from app.providers.base import ProviderError

        mock_urlopen.return_value = _stream_response([
            {"message": {"content": "Half an ans"}, "done": False}, {"error": "out of memory"}])
        self.provider.on_token = lambda _piece: None
        with self.assertRaises(ProviderError) as ctx:
            self.provider.generate_response(self.messages)
        self.assertIn("out of memory", str(ctx.exception))

    @patch("urllib.request.urlopen")
    def test_empty_stream_gives_empty_content_for_the_agent_to_reject(self, mock_urlopen):
        # Agent.process turns empty content into "AI provider returned an empty response." and
        # rolls memory back (tests/test_agent.py); the stream must not invent text here.
        mock_urlopen.return_value = _stream_response([{"message": {"content": ""}, "done": True}])
        self.provider.on_token = lambda _piece: None
        response = self.provider.generate_response(self.messages)
        self.assertEqual(response.content, "")
        self.assertFalse(response.has_tool_calls)

    @patch("urllib.request.urlopen")
    def test_a_failing_page_does_not_stop_the_reply(self, mock_urlopen):
        mock_urlopen.return_value = _stream_response([
            {"message": {"content": "Still "}, "done": False}, {"message": {"content": "saved"}, "done": True}])

        def gone(_piece):
            raise BrokenPipeError

        self.provider.on_token = gone
        self.assertEqual(self.provider.generate_response(self.messages).content, "Still saved")

    @patch("urllib.request.urlopen")
    def test_tool_requests_and_plain_calls_are_not_streamed(self, mock_urlopen):
        body = json.dumps({"message": {"role": "assistant", "content": "ok"}, "done": True}).encode()
        resp = MagicMock()
        resp.read.return_value = body
        resp.__enter__.return_value = resp
        mock_urlopen.return_value = resp
        self.provider.on_token = lambda piece: None
        self.provider.generate_response(self.messages, tools=[{"name": "t", "description": "d", "input_schema": {}}])
        self.assertIs(json.loads(mock_urlopen.call_args[0][0].data)["stream"], False)
        self.provider.on_token = None
        self.provider.generate_response(self.messages)
        self.assertIs(json.loads(mock_urlopen.call_args[0][0].data)["stream"], False)


class _Streaming(MockProvider):
    """Writes its reply in pieces, like Ollama does."""

    def __init__(self, pieces, **kwargs):
        super().__init__(**kwargs)
        self.pieces = pieces
        self.on_token = None

    def generate_response(self, messages, tools=None):
        for piece in self.pieces:
            if self.on_token:
                self.on_token(piece)
        return ProviderResponse(content="".join(self.pieces), model=self.model)


class TestDualStreaming(unittest.TestCase):
    def test_only_the_chat_model_streams(self):
        chat = _Streaming(["Hi", "!"], settings=Settings())
        dual = DualModelProvider(tool_provider=MockProvider(settings=Settings()), chat_provider=chat)
        pieces = []
        dual.on_token = pieces.append
        dual.generate_response([Message(role=MessageRole.USER, content="hello")], tools=None)
        self.assertEqual(pieces, ["Hi", "!"])
        dual.on_token = None
        dual.generate_response([Message(role=MessageRole.USER, content="hello")], tools=None)
        self.assertEqual(pieces, ["Hi", "!"])  # nothing streamed once switched off


class TestStreamEndpoint(unittest.TestCase):
    def setUp(self):
        self.store = PersonalStore(":memory:")
        self.provider = _Streaming(["The ", "answer ", "is 42."], settings=Settings())
        self.app = KrisWebApp(agent=Agent(provider=self.provider, settings=Settings(), personal_store=self.store),
                              store=self.store, token=TOKEN)
        self.server = create_server(self.app, 0)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.store.close()

    def stream(self, message, token=TOKEN):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"Host": f"127.0.0.1:{self.port}", "Content-Type": "application/json"}
        if token:
            headers["X-Kris-Token"] = token
        conn.request("POST", "/api/chat/stream", body=json.dumps({"message": message}).encode(), headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        return resp, raw

    def test_words_then_final_result(self):
        resp, raw = self.stream("What is the answer?")
        self.assertEqual(resp.status, 200)
        self.assertIn("application/x-ndjson", resp.getheader("Content-Type"))
        items = [json.loads(line) for line in raw.splitlines() if line.strip()]
        self.assertEqual([i["delta"] for i in items[:-1]], ["The ", "answer ", "is 42."])
        self.assertTrue(items[-1]["done"] and items[-1]["ok"])
        self.assertEqual(items[-1]["reply"], "The answer is 42.")
        self.assertIsNone(self.provider.on_token)  # switched off after the turn

    def test_commands_and_token_check(self):
        items = [json.loads(line) for line in self.stream("/todo buy milk")[1].splitlines() if line.strip()]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["model"], "command")
        self.assertEqual(self.stream("hi", token=None)[0].status, 401)


if __name__ == "__main__":
    unittest.main()
