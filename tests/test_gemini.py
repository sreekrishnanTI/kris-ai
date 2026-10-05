"""Unit, security, and optional live integration tests for GeminiProvider."""

from __future__ import annotations

import io
import json
import os
import subprocess
import unittest
import urllib.error
import urllib.request
from unittest.mock import MagicMock, patch

from app.core.config import Settings
from app.providers.base import (
    InvalidRequestError,
    Message,
    MessageRole,
    ProviderUnavailableError,
    ToolCallRequest,
)
from app.providers.gemini_provider import (
    DEFAULT_GEMINI_MODEL,
    GeminiProvider,
    _clean_schema_for_gemini,
)


class FakeHTTPResponse:
    """Mock urllib context-manager response."""

    def __init__(self, data: dict, status: int = 200) -> None:
        self._raw_bytes = json.dumps(data).encode("utf-8")
        self.status = status

    def read(self) -> bytes:
        return self._raw_bytes

    def __enter__(self) -> FakeHTTPResponse:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        pass


class TestGeminiProvider(unittest.TestCase):
    """Offline unit and security test suite for GeminiProvider using mocked HTTP calls."""

    def setUp(self) -> None:
        self.fake_api_key = "AIzaSyFakeKeyForTesting1234567890ABC"
        self.provider = GeminiProvider(
            model=DEFAULT_GEMINI_MODEL,
            api_key=self.fake_api_key,
            timeout=10.0,
        )

    # =========================================================================
    # 1. CREDENTIAL & INITIALIZATION TESTS
    # =========================================================================

    def test_instantiation_with_valid_key(self) -> None:
        """Verify successful instantiation when API key is provided directly."""
        provider = GeminiProvider(model="gemini-1.5-flash", api_key="secret-key-123")
        self.assertEqual(provider.model, "gemini-1.5-flash")
        self.assertEqual(provider.timeout, 30.0)

    def test_instantiation_from_settings(self) -> None:
        """Verify provider picks up API key from Settings if not passed explicitly."""
        settings = Settings(ai_api_key="settings-key-456")
        provider = GeminiProvider(settings=settings)
        self.assertEqual(provider._api_key, "settings-key-456")

    def test_missing_api_key_raises_invalid_request_error(self) -> None:
        """Verify instantiation without an API key raises InvalidRequestError."""
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(InvalidRequestError) as ctx:
                GeminiProvider(api_key=None, settings=Settings(ai_api_key=None))
            self.assertIn("Gemini API key is required", str(ctx.exception))

    def test_safe_repr_redacts_api_key(self) -> None:
        """Security: Verify repr() completely redacts the API key."""
        rep = repr(self.provider)
        self.assertNotIn(self.fake_api_key, rep)
        self.assertIn("***REDACTED***", rep)

    # =========================================================================
    # 2. SCHEMA & MESSAGE CONVERSION TESTS
    # =========================================================================

    def test_schema_conversion_to_gemini(self) -> None:
        """Verify standard JSON schema converts to Gemini OpenAPI uppercase format."""
        schema = {
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "City name"},
                "days": {"type": "integer", "description": "Forecast days"},
                "active": {"type": "boolean"},
            },
            "required": ["city"],
            "additionalProperties": False,
        }
        converted = _clean_schema_for_gemini(schema)
        self.assertEqual(converted["type"], "OBJECT")
        self.assertNotIn("additionalProperties", converted)
        self.assertEqual(converted["properties"]["city"]["type"], "STRING")
        self.assertEqual(converted["properties"]["days"]["type"], "INTEGER")
        self.assertEqual(converted["properties"]["active"]["type"], "BOOLEAN")
        self.assertEqual(converted["required"], ["city"])

    def test_convert_messages_structure(self) -> None:
        """Verify conversation messages convert to correct Gemini roles and structure."""
        messages = [
            Message(role=MessageRole.SYSTEM, content="System prompt instructions."),
            Message(role=MessageRole.USER, content="Hello assistant."),
            Message(role=MessageRole.ASSISTANT, content="Hello user."),
            Message(role=MessageRole.TOOL, content='{"time": "12:00"}', name="get_time"),
        ]
        sys_inst, contents = self.provider._convert_messages_to_gemini(messages)
        self.assertIsNotNone(sys_inst)
        self.assertIn("System prompt", sys_inst["parts"][0]["text"])

        roles = [c["role"] for c in contents]
        self.assertEqual(roles, ["user", "model", "function"])
        self.assertEqual(contents[2]["parts"][0]["functionResponse"]["name"], "get_time")

    def test_adjacent_same_role_messages_merged(self) -> None:
        """Verify adjacent user messages are merged into parts to satisfy Gemini API constraints."""
        messages = [
            Message(role=MessageRole.USER, content="Part 1"),
            Message(role=MessageRole.USER, content="Part 2"),
        ]
        _, contents = self.provider._convert_messages_to_gemini(messages)
        self.assertEqual(len(contents), 1)
        self.assertEqual(contents[0]["role"], "user")
        self.assertEqual(len(contents[0]["parts"]), 2)

    # =========================================================================
    # 3. MOCKED API RESPONSE TESTS (TEXT & TOOL CALLS)
    # =========================================================================

    @patch("urllib.request.urlopen")
    def test_successful_text_generation(self, mock_urlopen) -> None:
        """Verify normal text response parsing from Gemini REST payload."""
        mock_response = {
            "candidates": [
                {
                    "content": {
                        "role": "model",
                        "parts": [{"text": "I am KRIS AI, ready to assist."}],
                    },
                    "finishReason": "STOP",
                }
            ],
            "usageMetadata": {
                "promptTokenCount": 10,
                "candidatesTokenCount": 8,
                "totalTokenCount": 18,
            },
        }
        mock_urlopen.return_value = FakeHTTPResponse(mock_response)

        messages = [Message(role=MessageRole.USER, content="Identify yourself.")]
        response = self.provider.generate_response(messages)

        self.assertTrue(response.is_success)
        self.assertFalse(response.has_tool_calls)
        self.assertEqual(response.content, "I am KRIS AI, ready to assist.")
        self.assertEqual(response.finish_reason, "stop")
        self.assertEqual(response.usage["total_tokens"], 18)

    @patch("urllib.request.urlopen")
    def test_successful_tool_call_generation(self, mock_urlopen) -> None:
        """Verify model functionCall response translates into ToolCallRequest."""
        mock_response = {
            "candidates": [
                {
                    "content": {
                        "role": "model",
                        "parts": [
                            {
                                "functionCall": {
                                    "name": "get_current_time",
                                    "args": {},
                                }
                            }
                        ],
                    },
                    "finishReason": "STOP",
                }
            ]
        }
        mock_urlopen.return_value = FakeHTTPResponse(mock_response)

        tools = [
            {
                "name": "get_current_time",
                "description": "Get system time",
                "input_schema": {"type": "object", "properties": {}},
            }
        ]
        messages = [Message(role=MessageRole.USER, content="What time is it?")]
        response = self.provider.generate_response(messages, tools=tools)

        self.assertTrue(response.has_tool_calls)
        self.assertEqual(len(response.tool_calls), 1)
        self.assertEqual(response.tool_calls[0].name, "get_current_time")
        self.assertEqual(response.tool_calls[0].arguments, {})
        self.assertEqual(response.finish_reason, "tool_calls")

    @patch("urllib.request.urlopen")
    def test_multiple_tool_calls_generation(self, mock_urlopen) -> None:
        """Verify multiple functionCalls within a single response are parsed correctly."""
        mock_response = {
            "candidates": [
                {
                    "content": {
                        "role": "model",
                        "parts": [
                            {"functionCall": {"name": "get_current_time", "args": {}}},
                            {"functionCall": {"name": "get_project_info", "args": {}}},
                        ],
                    },
                    "finishReason": "STOP",
                }
            ]
        }
        mock_urlopen.return_value = FakeHTTPResponse(mock_response)

        messages = [Message(role=MessageRole.USER, content="Check status and time.")]
        response = self.provider.generate_response(messages)

        self.assertEqual(len(response.tool_calls), 2)
        names = [tc.name for tc in response.tool_calls]
        self.assertEqual(names, ["get_current_time", "get_project_info"])

    # =========================================================================
    # 4. ERROR HANDLING & SECURITY SANITIZATION TESTS
    # =========================================================================

    @patch("urllib.request.urlopen")
    def test_http_400_mapped_to_invalid_request_error(self, mock_urlopen) -> None:
        """Verify HTTP 400 Bad Request maps to InvalidRequestError without leaking key."""
        err_stream = io.BytesIO(f"Bad Request with key {self.fake_api_key}".encode("utf-8"))
        mock_urlopen.side_effect = urllib.error.HTTPError(
            url="http://fake", code=400, msg="Bad Request", hdrs={}, fp=err_stream
        )

        messages = [Message(role=MessageRole.USER, content="Hello")]
        with self.assertRaises(InvalidRequestError) as ctx:
            self.provider.generate_response(messages)

        err_str = str(ctx.exception)
        self.assertNotIn(self.fake_api_key, err_str)
        self.assertIn("[REDACTED]", err_str)

    @patch("urllib.request.urlopen")
    def test_http_401_mapped_to_provider_unavailable_error(self, mock_urlopen) -> None:
        """Verify HTTP 401 Unauthorized maps to ProviderUnavailableError."""
        err_stream = io.BytesIO(b"Unauthorized")
        mock_urlopen.side_effect = urllib.error.HTTPError(
            url="http://fake", code=401, msg="Unauthorized", hdrs={}, fp=err_stream
        )

        messages = [Message(role=MessageRole.USER, content="Hello")]
        with self.assertRaises(ProviderUnavailableError) as ctx:
            self.provider.generate_response(messages)
        self.assertIn("authentication failed", str(ctx.exception))

    @patch("urllib.request.urlopen")
    def test_http_429_mapped_to_rate_limit_error(self, mock_urlopen) -> None:
        """Verify HTTP 429 maps to rate limit error in ProviderUnavailableError."""
        err_stream = io.BytesIO(b"Resource Exhausted")
        mock_urlopen.side_effect = urllib.error.HTTPError(
            url="http://fake", code=429, msg="Too Many Requests", hdrs={}, fp=err_stream
        )

        messages = [Message(role=MessageRole.USER, content="Hello")]
        with self.assertRaises(ProviderUnavailableError) as ctx:
            self.provider.generate_response(messages)
        self.assertIn("rate limit exceeded", str(ctx.exception))

    @patch("urllib.request.urlopen")
    def test_network_timeout_mapped_cleanly(self, mock_urlopen) -> None:
        """Verify socket/request timeout maps to ProviderUnavailableError."""
        mock_urlopen.side_effect = TimeoutError("Connection timed out")

        messages = [Message(role=MessageRole.USER, content="Hello")]
        with self.assertRaises(ProviderUnavailableError) as ctx:
            self.provider.generate_response(messages)
        self.assertIn("timed out", str(ctx.exception))

    def test_zero_subprocess_or_shell_calls(self) -> None:
        """Security: Verify GeminiProvider never executes subprocess or shell commands."""
        with patch.object(subprocess, "Popen", side_effect=RuntimeError("Subprocess blocked")):
            with patch.object(subprocess, "run", side_effect=RuntimeError("Subprocess blocked")):
                # Converting schemas and messages must perform zero process spawns
                _clean_schema_for_gemini({"type": "object"})
                self.provider._convert_messages_to_gemini([
                    Message(role=MessageRole.USER, content="test")
                ])

    # =========================================================================
    # 5. OPTIONAL LIVE INTEGRATION TEST
    # =========================================================================

    @unittest.skipUnless(
        os.getenv("RUN_LIVE_GEMINI_TESTS") == "1"
        and bool(os.getenv("GEMINI_API_KEY") or os.getenv("AI_API_KEY")),
        "Live Gemini API test skipped. Set RUN_LIVE_GEMINI_TESTS=1 and GEMINI_API_KEY to execute.",
    )
    def test_live_gemini_api_call(self) -> None:  # pragma: no cover
        """Optional real network test against Google Gemini API when explicitly enabled."""
        live_key = os.getenv("GEMINI_API_KEY") or os.getenv("AI_API_KEY")
        provider = GeminiProvider(model="gemini-1.5-flash", api_key=live_key)
        messages = [Message(role=MessageRole.USER, content="Reply with exactly 'PONG'.")]
        response = provider.generate_response(messages)
        self.assertTrue(response.is_success)
        self.assertIn("PONG", response.content)


if __name__ == "__main__":
    unittest.main()
