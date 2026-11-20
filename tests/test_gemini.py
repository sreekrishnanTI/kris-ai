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
    ContentFilterError,
    InvalidRequestError,
    Message,
    MessageRole,
    ProviderRateLimitError,
    ProviderTimeoutError,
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
        """Verify HTTP 400 Bad Request maps to InvalidRequestError without leaking key and is not retried."""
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
        self.assertEqual(mock_urlopen.call_count, 1)

    @patch("urllib.request.urlopen")
    def test_http_401_mapped_to_provider_unavailable_error(self, mock_urlopen) -> None:
        """Verify HTTP 401 Unauthorized maps to ProviderUnavailableError and is not retried."""
        err_stream = io.BytesIO(b"Unauthorized")
        mock_urlopen.side_effect = urllib.error.HTTPError(
            url="http://fake", code=401, msg="Unauthorized", hdrs={}, fp=err_stream
        )

        messages = [Message(role=MessageRole.USER, content="Hello")]
        with self.assertRaises(ProviderUnavailableError) as ctx:
            self.provider.generate_response(messages)
        self.assertIn("authentication failed", str(ctx.exception))
        self.assertEqual(mock_urlopen.call_count, 1)

    @patch("urllib.request.urlopen")
    def test_http_429_mapped_to_rate_limit_error(self, mock_urlopen) -> None:
        """Verify HTTP 429 maps to ProviderRateLimitError, extracts Retry-After, and is not retried."""
        err_stream = io.BytesIO(b"Resource Exhausted")
        mock_urlopen.side_effect = urllib.error.HTTPError(
            url="http://fake",
            code=429,
            msg="Too Many Requests",
            hdrs={"Retry-After": "45"},
            fp=err_stream,
        )

        messages = [Message(role=MessageRole.USER, content="Hello")]
        with self.assertRaises(ProviderRateLimitError) as ctx:
            self.provider.generate_response(messages)

        self.assertIn("rate limit exceeded", str(ctx.exception))
        self.assertEqual(ctx.exception.retry_after, 45.0)
        self.assertIsInstance(ctx.exception, ProviderUnavailableError)
        self.assertEqual(mock_urlopen.call_count, 1)

    @patch("urllib.request.urlopen")
    def test_http_429_handles_invalid_or_missing_retry_after(self, mock_urlopen) -> None:
        """Verify HTTP 429 safely handles invalid, date-form, or missing Retry-After header."""
        err_stream = io.BytesIO(b"Resource Exhausted")
        mock_urlopen.side_effect = urllib.error.HTTPError(
            url="http://fake",
            code=429,
            msg="Too Many Requests",
            hdrs={"Retry-After": "not-a-number"},
            fp=err_stream,
        )

        messages = [Message(role=MessageRole.USER, content="Hello")]
        with self.assertRaises(ProviderRateLimitError) as ctx:
            self.provider.generate_response(messages)

        self.assertIsNone(ctx.exception.retry_after)
        self.assertEqual(mock_urlopen.call_count, 1)

    @patch("urllib.request.urlopen")
    def test_network_timeout_mapped_cleanly(self, mock_urlopen) -> None:
        """Verify socket/request timeout maps to ProviderTimeoutError and is not retried."""
        mock_urlopen.side_effect = TimeoutError("Connection timed out")

        messages = [Message(role=MessageRole.USER, content="Hello")]
        with self.assertRaises(ProviderTimeoutError) as ctx:
            self.provider.generate_response(messages)

        self.assertIn("timed out", str(ctx.exception))
        self.assertEqual(ctx.exception.timeout, 10.0)
        self.assertIsInstance(ctx.exception, ProviderUnavailableError)
        self.assertEqual(mock_urlopen.call_count, 1)

    @patch("urllib.request.urlopen")
    def test_url_error_timeout_mapped_to_provider_timeout_error(self, mock_urlopen) -> None:
        """Verify URLError with 'timed out' in reason maps to ProviderTimeoutError."""
        mock_urlopen.side_effect = urllib.error.URLError("The read operation timed out")

        messages = [Message(role=MessageRole.USER, content="Hello")]
        with self.assertRaises(ProviderTimeoutError) as ctx:
            self.provider.generate_response(messages)

        self.assertIn("timed out", str(ctx.exception))
        self.assertEqual(ctx.exception.timeout, 10.0)
        self.assertEqual(mock_urlopen.call_count, 1)

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_transient_http_500_retries_once_and_succeeds(self, mock_urlopen, mock_sleep) -> None:
        """Verify HTTP 500 transient server error retries exactly once and succeeds."""
        mock_success_response = {
            "candidates": [
                {
                    "content": {
                        "role": "model",
                        "parts": [{"text": "Recovered from 500."}],
                    },
                    "finishReason": "STOP",
                }
            ]
        }
        err_stream = io.BytesIO(b"Internal Server Error")
        mock_urlopen.side_effect = [
            urllib.error.HTTPError(url="http://fake", code=500, msg="Server Error", hdrs={}, fp=err_stream),
            FakeHTTPResponse(mock_success_response),
        ]

        messages = [Message(role=MessageRole.USER, content="Hello")]
        response = self.provider.generate_response(messages)

        self.assertTrue(response.is_success)
        self.assertEqual(response.content, "Recovered from 500.")
        self.assertEqual(mock_urlopen.call_count, 2)
        mock_sleep.assert_called_once_with(0.5)

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_transient_http_502_and_503_retry_succeeds(self, mock_urlopen, mock_sleep) -> None:
        """Verify HTTP 502 and 503 transient errors are retried."""
        for code in (502, 503):
            mock_sleep.reset_mock()
            mock_urlopen.reset_mock()
            mock_success_response = {
                "candidates": [
                    {
                        "content": {
                            "role": "model",
                            "parts": [{"text": f"Recovered from {code}."}],
                        },
                        "finishReason": "STOP",
                    }
                ]
            }
            err_stream = io.BytesIO(b"Bad Gateway or Unavailable")
            mock_urlopen.side_effect = [
                urllib.error.HTTPError(url="http://fake", code=code, msg="Transient Error", hdrs={}, fp=err_stream),
                FakeHTTPResponse(mock_success_response),
            ]

            messages = [Message(role=MessageRole.USER, content="Hello")]
            response = self.provider.generate_response(messages)

            self.assertTrue(response.is_success)
            self.assertEqual(response.content, f"Recovered from {code}.")
            self.assertEqual(mock_urlopen.call_count, 2)
            mock_sleep.assert_called_once_with(0.5)

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_second_transient_failure_stops_after_two_attempts(self, mock_urlopen, mock_sleep) -> None:
        """Verify two consecutive transient server errors stop after 2 total attempts and raise."""
        err1 = io.BytesIO(b"First Server Error")
        err2 = io.BytesIO(b"Second Server Error")
        mock_urlopen.side_effect = [
            urllib.error.HTTPError(url="http://fake", code=500, msg="Error 1", hdrs={}, fp=err1),
            urllib.error.HTTPError(url="http://fake", code=503, msg="Error 2", hdrs={}, fp=err2),
        ]

        messages = [Message(role=MessageRole.USER, content="Hello")]
        with self.assertRaises(ProviderUnavailableError) as ctx:
            self.provider.generate_response(messages)

        self.assertIn("HTTP 503", str(ctx.exception))
        self.assertEqual(mock_urlopen.call_count, 2)
        mock_sleep.assert_called_once_with(0.5)

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_retry_logs_safe_and_redacted(self, mock_urlopen, mock_sleep) -> None:
        """Verify retry warnings log safe HTTP status and attempts without leaking secret keys or prompts."""
        mock_success_response = {
            "candidates": [
                {
                    "content": {"role": "model", "parts": [{"text": "Done."}]},
                    "finishReason": "STOP",
                }
            ]
        }
        err_stream = io.BytesIO(b"Internal Error")
        mock_urlopen.side_effect = [
            urllib.error.HTTPError(url="http://fake", code=500, msg="Server Error", hdrs={}, fp=err_stream),
            FakeHTTPResponse(mock_success_response),
        ]

        messages = [Message(role=MessageRole.USER, content="Sensitive prompt payload")]
        with self.assertLogs("kris.provider.gemini", level="WARNING") as captured_logs:
            self.provider.generate_response(messages)

        log_text = "\n".join(captured_logs.output)
        self.assertIn("HTTP 500", log_text)
        self.assertIn("attempt 1/2", log_text)
        self.assertNotIn(self.fake_api_key, log_text)
        self.assertNotIn("Sensitive prompt payload", log_text)

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_http_429_short_retry_after_succeeds(self, mock_urlopen, mock_sleep) -> None:
        """Verify HTTP 429 with Retry-After <= 2.0s retries once and succeeds."""
        mock_success = {
            "candidates": [
                {"content": {"role": "model", "parts": [{"text": "Recovered from 429."}]}, "finishReason": "STOP"}
            ]
        }
        err_stream = io.BytesIO(b"Rate Limit")
        mock_urlopen.side_effect = [
            urllib.error.HTTPError(url="http://fake", code=429, msg="Rate Limited", hdrs={"Retry-After": "1.5"}, fp=err_stream),
            FakeHTTPResponse(mock_success),
        ]

        messages = [Message(role=MessageRole.USER, content="Hello")]
        response = self.provider.generate_response(messages)

        self.assertTrue(response.is_success)
        self.assertEqual(response.content, "Recovered from 429.")
        self.assertEqual(mock_urlopen.call_count, 2)
        mock_sleep.assert_called_once_with(1.5)

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_http_429_zero_seconds_retries_immediately(self, mock_urlopen, mock_sleep) -> None:
        """Verify HTTP 429 with Retry-After: 0 retries once immediately."""
        mock_success = {
            "candidates": [
                {"content": {"role": "model", "parts": [{"text": "Zero wait recovery."}]}, "finishReason": "STOP"}
            ]
        }
        err_stream = io.BytesIO(b"Rate Limit")
        mock_urlopen.side_effect = [
            urllib.error.HTTPError(url="http://fake", code=429, msg="Rate Limited", hdrs={"Retry-After": "0"}, fp=err_stream),
            FakeHTTPResponse(mock_success),
        ]

        messages = [Message(role=MessageRole.USER, content="Hello")]
        response = self.provider.generate_response(messages)

        self.assertTrue(response.is_success)
        self.assertEqual(mock_urlopen.call_count, 2)
        mock_sleep.assert_called_once_with(0.0)

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_http_429_past_date_retries_immediately(self, mock_urlopen, mock_sleep) -> None:
        """Verify HTTP 429 with past HTTP-date retries once immediately."""
        mock_success = {
            "candidates": [
                {"content": {"role": "model", "parts": [{"text": "Past date recovery."}]}, "finishReason": "STOP"}
            ]
        }
        err_stream = io.BytesIO(b"Rate Limit")
        mock_urlopen.side_effect = [
            urllib.error.HTTPError(
                url="http://fake",
                code=429,
                msg="Rate Limited",
                hdrs={"Retry-After": "Wed, 21 Oct 2015 07:28:00 GMT"},
                fp=err_stream,
            ),
            FakeHTTPResponse(mock_success),
        ]

        messages = [Message(role=MessageRole.USER, content="Hello")]
        response = self.provider.generate_response(messages)

        self.assertTrue(response.is_success)
        self.assertEqual(mock_urlopen.call_count, 2)
        mock_sleep.assert_called_once_with(0.0)

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_mixed_500_then_429_stops_after_two_calls(self, mock_urlopen, mock_sleep) -> None:
        """Verify mixed sequence of 500 then 429 stops strictly after two total attempts."""
        err1 = io.BytesIO(b"Internal Error")
        err2 = io.BytesIO(b"Rate Limit")
        mock_urlopen.side_effect = [
            urllib.error.HTTPError(url="http://fake", code=500, msg="Server Error", hdrs={}, fp=err1),
            urllib.error.HTTPError(url="http://fake", code=429, msg="Rate Limit", hdrs={"Retry-After": "1"}, fp=err2),
        ]

        messages = [Message(role=MessageRole.USER, content="Hello")]
        with self.assertRaises(ProviderRateLimitError) as ctx:
            self.provider.generate_response(messages)

        self.assertEqual(ctx.exception.retry_after, 1.0)
        self.assertEqual(mock_urlopen.call_count, 2)
        mock_sleep.assert_called_once_with(0.5)

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_mixed_429_then_503_stops_after_two_calls(self, mock_urlopen, mock_sleep) -> None:
        """Verify mixed sequence of 429 then 503 stops strictly after two total attempts."""
        err1 = io.BytesIO(b"Rate Limit")
        err2 = io.BytesIO(b"Unavailable")
        mock_urlopen.side_effect = [
            urllib.error.HTTPError(url="http://fake", code=429, msg="Rate Limit", hdrs={"Retry-After": "1.0"}, fp=err1),
            urllib.error.HTTPError(url="http://fake", code=503, msg="Service Unavailable", hdrs={}, fp=err2),
        ]

        messages = [Message(role=MessageRole.USER, content="Hello")]
        with self.assertRaises(ProviderUnavailableError) as ctx:
            self.provider.generate_response(messages)

        self.assertIn("HTTP 503", str(ctx.exception))
        self.assertEqual(mock_urlopen.call_count, 2)
        mock_sleep.assert_called_once_with(1.0)

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_consecutive_429_stops_after_two_calls(self, mock_urlopen, mock_sleep) -> None:
        """Verify consecutive 429 errors stop strictly after two total attempts."""
        err1 = io.BytesIO(b"Rate Limit 1")
        err2 = io.BytesIO(b"Rate Limit 2")
        mock_urlopen.side_effect = [
            urllib.error.HTTPError(url="http://fake", code=429, msg="Rate Limit", hdrs={"Retry-After": "1.0"}, fp=err1),
            urllib.error.HTTPError(url="http://fake", code=429, msg="Rate Limit", hdrs={"Retry-After": "1.0"}, fp=err2),
        ]

        messages = [Message(role=MessageRole.USER, content="Hello")]
        with self.assertRaises(ProviderRateLimitError):
            self.provider.generate_response(messages)

        self.assertEqual(mock_urlopen.call_count, 2)
        mock_sleep.assert_called_once_with(1.0)

    def test_zero_subprocess_or_shell_calls(self) -> None:
        """Security: Verify GeminiProvider never executes subprocess or shell commands."""
        with patch.object(subprocess, "Popen", side_effect=RuntimeError("Subprocess blocked")):
            with patch.object(subprocess, "run", side_effect=RuntimeError("Subprocess blocked")):
                # Converting schemas and messages must perform zero process spawns
                _clean_schema_for_gemini({"type": "object"})
                self.provider._convert_messages_to_gemini([
                    Message(role=MessageRole.USER, content="test")
                ])

    @patch("urllib.request.urlopen")
    def test_gemini_candidate_safety_blocked_raises_content_filter_error(self, mock_urlopen) -> None:
        """Verify candidate finishReason SAFETY/RECITATION/BLOCKLIST/PROHIBITED_CONTENT/SPII raises ContentFilterError, not ProviderUnavailableError."""
        for blocked_reason in ["SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII"]:
            with self.subTest(reason=blocked_reason):
                mock_response = {
                    "candidates": [
                        {
                            "finishReason": blocked_reason,
                            "index": 0,
                        }
                    ]
                }
                mock_urlopen.return_value = FakeHTTPResponse(mock_response)
                messages = [Message(role=MessageRole.USER, content="Unsafe request")]

                with self.assertRaises(ContentFilterError) as ctx:
                    self.provider.generate_response(messages)

                self.assertIn(f"finishReason={blocked_reason}", str(ctx.exception))
                self.assertIsInstance(ctx.exception, ContentFilterError)
                self.assertNotIsInstance(ctx.exception, ProviderUnavailableError)

    @patch("urllib.request.urlopen")
    def test_gemini_prompt_blocked_raises_content_filter_error(self, mock_urlopen) -> None:
        """Verify promptFeedback.blockReason raises ContentFilterError, not ProviderUnavailableError."""
        mock_response = {
            "promptFeedback": {
                "blockReason": "SAFETY",
                "safetyRatings": [],
            }
        }
        mock_urlopen.return_value = FakeHTTPResponse(mock_response)
        messages = [Message(role=MessageRole.USER, content="Unsafe prompt")]

        with self.assertRaises(ContentFilterError) as ctx:
            self.provider.generate_response(messages)

        self.assertIn("Gemini blocked prompt execution: SAFETY.", str(ctx.exception))
        self.assertIsInstance(ctx.exception, ContentFilterError)
        self.assertNotIsInstance(ctx.exception, ProviderUnavailableError)

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_gemini_http_error_closed_on_retry_and_terminal_paths(self, mock_urlopen, mock_sleep) -> None:
        """Verify that HTTPError.close() is called on retryable attempts and terminal failure in GeminiProvider."""
        err1 = urllib.error.HTTPError(url="http://fake", code=500, msg="Server Error", hdrs={}, fp=io.BytesIO(b"error 1"))
        err1.close = MagicMock()
        err2 = urllib.error.HTTPError(url="http://fake", code=500, msg="Server Error", hdrs={}, fp=io.BytesIO(b"error 2"))
        err2.close = MagicMock()

        mock_urlopen.side_effect = [err1, err2]
        messages = [Message(role=MessageRole.USER, content="Hello")]

        with self.assertRaises(ProviderUnavailableError):
            self.provider.generate_response(messages)

        err1.close.assert_called_once()
        err2.close.assert_called_once()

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
