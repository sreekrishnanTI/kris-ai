"""Review fix: Stop pressed while Ollama streams must surface as "stopped", not as a provider failure."""

from __future__ import annotations

import io
import json
import unittest
from unittest.mock import patch

from app.core.config import Settings
from app.providers.base import Message, MessageRole, ProviderUnavailableError
from app.providers.ollama_provider import OllamaProvider


class _StopNow(Exception):
    stops_stream = True


class _FakeStreamResponse(io.BytesIO):
    status = 200
    headers: dict = {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def _stream_body() -> bytes:
    lines = [{"message": {"content": "Hel"}}, {"message": {"content": "lo"}},
             {"done": True, "message": {"content": ""}}]
    return b"".join(json.dumps(x).encode() + b"\n" for x in lines)


class TestOllamaStopThroughGenerate(unittest.TestCase):
    def setUp(self):
        self.provider = OllamaProvider(model="m", settings=Settings())
        self.messages = [Message(role=MessageRole.USER, content="hi")]

    def test_stop_signal_survives_generate_response(self):
        def on_token(piece):
            raise _StopNow()

        self.provider.on_token = on_token
        with patch("urllib.request.urlopen", return_value=_FakeStreamResponse(_stream_body())):
            with self.assertRaises(_StopNow):
                self.provider.generate_response(self.messages)

    def test_other_callback_errors_still_finish_reply(self):
        pieces = []

        def on_token(piece):
            pieces.append(piece)
            raise OSError("page went away")

        self.provider.on_token = on_token
        with patch("urllib.request.urlopen", return_value=_FakeStreamResponse(_stream_body())):
            response = self.provider.generate_response(self.messages)
        self.assertEqual(response.content, "Hello")

    def test_real_failures_still_wrapped(self):
        with patch("urllib.request.urlopen", side_effect=RuntimeError("boom")):
            with self.assertRaises(ProviderUnavailableError):
                self.provider.generate_response(self.messages)


if __name__ == "__main__":
    unittest.main()
