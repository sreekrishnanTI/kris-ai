"""Unit and error handling tests for OllamaProvider (offline mocked)."""

from __future__ import annotations

import io
import json
import unittest
import urllib.error
from unittest.mock import MagicMock, patch

from app.providers.base import (
    Message,
    MessageRole,
    ProviderUnavailableError,
)
from app.providers.ollama_provider import OllamaProvider


class FakeHTTPResponse:
    """Mock urllib response for Ollama tests."""

    def __init__(self, data: dict, status: int = 200) -> None:
        self._raw_bytes = json.dumps(data).encode("utf-8")
        self.status = status

    def read(self) -> bytes:
        return self._raw_bytes

    def __enter__(self) -> FakeHTTPResponse:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        pass


class TestOllamaProvider(unittest.TestCase):
    """Test suite covering Ollama local AI provider offline execution, formatting, and errors."""

    def setUp(self) -> None:
        self.provider = OllamaProvider(
            model="llama3.2",
            base_url="http://localhost:11434",
            timeout=10.0,
        )

    def test_instantiation_attributes(self) -> None:
        """Verify OllamaProvider initializes with model, url, and timeout."""
        self.assertEqual(self.provider.model, "llama3.2")
        self.assertEqual(self.provider.base_url, "http://localhost:11434")
        self.assertEqual(self.provider.timeout, 10.0)
        self.assertIn("llama3.2", repr(self.provider))

    def test_convert_messages(self) -> None:
        """Verify KRIS Messages convert to Ollama chat message objects."""
        messages = [
            Message(role=MessageRole.USER, content="Hello local model"),
            Message(role=MessageRole.ASSISTANT, content="Hello user"),
        ]
        converted = self.provider._convert_messages(messages)
        self.assertEqual(len(converted), 2)
        self.assertEqual(converted[0], {"role": "user", "content": "Hello local model"})
        self.assertEqual(converted[1], {"role": "assistant", "content": "Hello user"})

    def test_convert_tools(self) -> None:
        """Verify KRIS tool definitions convert to Ollama function tool format."""
        tools = [
            {
                "name": "get_current_time",
                "description": "Get current time",
                "input_schema": {"type": "object", "properties": {}},
            }
        ]
        converted = self.provider._convert_tools(tools)
        self.assertIsNotNone(converted)
        self.assertEqual(len(converted), 1)
        self.assertEqual(converted[0]["type"], "function")
        self.assertEqual(converted[0]["function"]["name"], "get_current_time")

    @patch("urllib.request.urlopen")
    def test_successful_text_generation(self, mock_urlopen) -> None:
        """Verify parsing standard text completion from Ollama."""
        mock_data = {
            "model": "llama3.2",
            "message": {"role": "assistant", "content": "I am your local AI assistant."},
            "done": True,
            "prompt_eval_count": 12,
            "eval_count": 15,
        }
        mock_urlopen.return_value = FakeHTTPResponse(mock_data)

        messages = [Message(role=MessageRole.USER, content="Who are you?")]
        response = self.provider.generate_response(messages)

        self.assertTrue(response.is_success)
        self.assertEqual(response.content, "I am your local AI assistant.")
        self.assertFalse(response.has_tool_calls)
        self.assertEqual(response.usage["total_tokens"], 27)

    @patch("urllib.request.urlopen")
    def test_successful_tool_call_generation(self, mock_urlopen) -> None:
        """Verify parsing function tool call from Ollama response."""
        mock_data = {
            "model": "llama3.2",
            "message": {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "function": {
                            "name": "get_current_time",
                            "arguments": {},
                        }
                    }
                ],
            },
            "done": True,
        }
        mock_urlopen.return_value = FakeHTTPResponse(mock_data)

        messages = [Message(role=MessageRole.USER, content="What time is it?")]
        response = self.provider.generate_response(messages)

        self.assertTrue(response.has_tool_calls)
        self.assertEqual(len(response.tool_calls), 1)
        self.assertEqual(response.tool_calls[0].name, "get_current_time")
        self.assertEqual(response.tool_calls[0].arguments, {})

    @patch("urllib.request.urlopen")
    def test_connection_refused_error_handling(self, mock_urlopen) -> None:
        """Verify connection failure maps to helpful error advising to run 'ollama serve'."""
        mock_urlopen.side_effect = urllib.error.URLError("Connection refused")

        messages = [Message(role=MessageRole.USER, content="Hello")]
        with self.assertRaises(ProviderUnavailableError) as ctx:
            self.provider.generate_response(messages)
        self.assertIn("Ensure Ollama is installed and running", str(ctx.exception))

    @patch("urllib.request.urlopen")
    def test_model_not_found_error_handling(self, mock_urlopen) -> None:
        """Verify HTTP 404 from Ollama maps to error advising 'ollama pull'."""
        mock_urlopen.side_effect = urllib.error.HTTPError(
            url="http://localhost:11434/api/chat",
            code=404,
            msg="Not Found",
            hdrs={},
            fp=io.BytesIO(b"model not found"),
        )

        messages = [Message(role=MessageRole.USER, content="Hello")]
        with self.assertRaises(ProviderUnavailableError) as ctx:
            self.provider.generate_response(messages)
        self.assertIn("ollama pull llama3.2", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
