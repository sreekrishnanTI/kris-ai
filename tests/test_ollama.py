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
    ProviderRateLimitError,
    ProviderTimeoutError,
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
        """Verify connection failure maps to helpful error advising to run 'ollama serve' and is not retried."""
        mock_urlopen.side_effect = urllib.error.URLError("Connection refused")

        messages = [Message(role=MessageRole.USER, content="Hello")]
        with self.assertRaises(ProviderUnavailableError) as ctx:
            self.provider.generate_response(messages)
        self.assertIn("Ensure Ollama is installed and running", str(ctx.exception))
        self.assertEqual(mock_urlopen.call_count, 1)

    @patch("urllib.request.urlopen")
    def test_model_not_found_error_handling(self, mock_urlopen) -> None:
        """Verify HTTP 404 from Ollama maps to error advising 'ollama pull' and is not retried."""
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
        self.assertEqual(mock_urlopen.call_count, 1)

    @patch("urllib.request.urlopen")
    def test_http_429_mapped_to_rate_limit_error(self, mock_urlopen) -> None:
        """Verify HTTP 429 maps to ProviderRateLimitError, extracts Retry-After, and is not retried."""
        mock_urlopen.side_effect = urllib.error.HTTPError(
            url="http://localhost:11434/api/chat",
            code=429,
            msg="Too Many Requests",
            hdrs={"Retry-After": "20"},
            fp=io.BytesIO(b"rate limit"),
        )

        messages = [Message(role=MessageRole.USER, content="Hello")]
        with self.assertRaises(ProviderRateLimitError) as ctx:
            self.provider.generate_response(messages)

        self.assertIn("rate limit exceeded", str(ctx.exception))
        self.assertEqual(ctx.exception.retry_after, 20.0)
        self.assertIsInstance(ctx.exception, ProviderUnavailableError)
        self.assertEqual(mock_urlopen.call_count, 1)

    @patch("urllib.request.urlopen")
    def test_network_timeout_mapped_to_provider_timeout_error(self, mock_urlopen) -> None:
        """Verify socket and URL timeouts map to ProviderTimeoutError and are not retried."""
        # 1. TimeoutError
        mock_urlopen.side_effect = TimeoutError("Request timed out")
        messages = [Message(role=MessageRole.USER, content="Hello")]
        with self.assertRaises(ProviderTimeoutError) as ctx:
            self.provider.generate_response(messages)
        self.assertIn("timed out", str(ctx.exception))
        self.assertEqual(ctx.exception.timeout, 10.0)
        self.assertIsInstance(ctx.exception, ProviderUnavailableError)
        self.assertEqual(mock_urlopen.call_count, 1)

        # 2. URLError with "timed out"
        mock_urlopen.reset_mock()
        mock_urlopen.side_effect = urllib.error.URLError("Connection timed out")
        with self.assertRaises(ProviderTimeoutError) as ctx:
            self.provider.generate_response(messages)
        self.assertEqual(ctx.exception.timeout, 10.0)
        self.assertEqual(mock_urlopen.call_count, 1)

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_transient_http_500_retries_once_and_succeeds(self, mock_urlopen, mock_sleep) -> None:
        """Verify HTTP 500 transient server error retries exactly once and succeeds."""
        mock_success = {
            "model": "llama3.2",
            "message": {"role": "assistant", "content": "Recovered from Ollama 500."},
            "done": True,
        }
        err_stream = io.BytesIO(b"Internal Server Error")
        mock_urlopen.side_effect = [
            urllib.error.HTTPError(url="http://fake", code=500, msg="Server Error", hdrs={}, fp=err_stream),
            FakeHTTPResponse(mock_success),
        ]

        messages = [Message(role=MessageRole.USER, content="Hello")]
        response = self.provider.generate_response(messages)

        self.assertTrue(response.is_success)
        self.assertEqual(response.content, "Recovered from Ollama 500.")
        self.assertEqual(mock_urlopen.call_count, 2)
        mock_sleep.assert_called_once_with(0.5)

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_transient_http_502_and_503_retry_succeeds(self, mock_urlopen, mock_sleep) -> None:
        """Verify HTTP 502 and 503 transient errors are retried."""
        for code in (502, 503):
            mock_sleep.reset_mock()
            mock_urlopen.reset_mock()
            mock_success = {
                "model": "llama3.2",
                "message": {"role": "assistant", "content": f"Recovered from {code}."},
                "done": True,
            }
            err_stream = io.BytesIO(b"Transient Gateway or Unavailable")
            mock_urlopen.side_effect = [
                urllib.error.HTTPError(url="http://fake", code=code, msg="Transient Error", hdrs={}, fp=err_stream),
                FakeHTTPResponse(mock_success),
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
            urllib.error.HTTPError(url="http://fake", code=500, msg="Error 2", hdrs={}, fp=err2),
        ]

        messages = [Message(role=MessageRole.USER, content="Hello")]
        with self.assertRaises(ProviderUnavailableError) as ctx:
            self.provider.generate_response(messages)

        self.assertIn("HTTP 500", str(ctx.exception))
        self.assertEqual(mock_urlopen.call_count, 2)
        mock_sleep.assert_called_once_with(0.5)

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_retry_logging_safe_and_redacted(self, mock_urlopen, mock_sleep) -> None:
        """Verify retry warnings log safe HTTP status and attempts without leaking prompts."""
        mock_success = {
            "model": "llama3.2",
            "message": {"role": "assistant", "content": "Done."},
            "done": True,
        }
        err_stream = io.BytesIO(b"Internal Error")
        mock_urlopen.side_effect = [
            urllib.error.HTTPError(url="http://fake", code=500, msg="Server Error", hdrs={}, fp=err_stream),
            FakeHTTPResponse(mock_success),
        ]

        messages = [Message(role=MessageRole.USER, content="Confidential user instructions")]
        with self.assertLogs("kris.provider.ollama", level="WARNING") as captured_logs:
            self.provider.generate_response(messages)

        log_text = "\n".join(captured_logs.output)
        self.assertIn("HTTP 500", log_text)
        self.assertIn("attempt 1/2", log_text)
        self.assertNotIn("Confidential user instructions", log_text)

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_http_429_short_retry_after_succeeds(self, mock_urlopen, mock_sleep) -> None:
        """Verify HTTP 429 with Retry-After <= 2.0s retries once and succeeds in Ollama."""
        mock_success = {
            "model": "llama3.2",
            "message": {"role": "assistant", "content": "Recovered from 429."},
            "done": True,
        }
        err_stream = io.BytesIO(b"Rate Limit")
        mock_urlopen.side_effect = [
            urllib.error.HTTPError(url="http://fake", code=429, msg="Rate Limited", hdrs={"Retry-After": "1.0"}, fp=err_stream),
            FakeHTTPResponse(mock_success),
        ]

        messages = [Message(role=MessageRole.USER, content="Hello")]
        response = self.provider.generate_response(messages)

        self.assertTrue(response.is_success)
        self.assertEqual(response.content, "Recovered from 429.")
        self.assertEqual(mock_urlopen.call_count, 2)
        mock_sleep.assert_called_once_with(1.0)

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_http_429_zero_seconds_retries_immediately(self, mock_urlopen, mock_sleep) -> None:
        """Verify HTTP 429 with Retry-After: 0 retries once immediately in Ollama."""
        mock_success = {
            "model": "llama3.2",
            "message": {"role": "assistant", "content": "Zero wait recovery."},
            "done": True,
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
        """Verify HTTP 429 with past HTTP-date retries once immediately in Ollama."""
        mock_success = {
            "model": "llama3.2",
            "message": {"role": "assistant", "content": "Past date recovery."},
            "done": True,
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
        """Verify mixed sequence of 500 then 429 stops strictly after two total attempts in Ollama."""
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
        """Verify mixed sequence of 429 then 503 stops strictly after two total attempts in Ollama."""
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
        """Verify consecutive 429 errors stop strictly after two total attempts in Ollama."""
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

    @patch("urllib.request.urlopen")
    def test_in_payload_error_raises_provider_unavailable_error(self, mock_urlopen) -> None:
        """Verify Ollama JSON response with top-level error raises ProviderUnavailableError."""
        mock_err_response = {
            "error": "model 'llama3.2' not found, try pulling it first",
        }
        mock_urlopen.return_value = FakeHTTPResponse(mock_err_response)

        messages = [Message(role=MessageRole.USER, content="Hello")]
        with self.assertRaises(ProviderUnavailableError) as ctx:
            self.provider.generate_response(messages)

        self.assertIn("Ollama server error: model 'llama3.2' not found", str(ctx.exception))

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_http_error_closed_on_retry_and_terminal_paths(self, mock_urlopen, mock_sleep) -> None:
        """Verify that HTTPError.close() is called on retryable attempts and terminal failure."""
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

    @patch("urllib.request.urlopen")
    def test_model_without_tools_support_retries_successfully(self, mock_urlopen: MagicMock) -> None:
        """Verify 400 'does not support tools' triggers automatic retry without tools payload."""
        import io
        import urllib.error

        # First call raises HTTP 400 with "does not support tools"
        err_fp = io.BytesIO(b'{"error":"model does not support tools"}')
        err400 = urllib.error.HTTPError("http://localhost:11434/api/chat", 400, "Bad Request", {}, err_fp)
        err400.close = MagicMock()

        # Second call returns valid response without tools
        success_body = json.dumps({
            "model": "dolphin-llama3:8b",
            "message": {"role": "assistant", "content": "I am Dolphin, ready to assist."},
            "done": True,
        }).encode("utf-8")
        mock_resp = MagicMock()
        mock_resp.read.return_value = success_body
        mock_resp.__enter__.return_value = mock_resp

        mock_urlopen.side_effect = [err400, mock_resp]

        messages = [Message(role=MessageRole.USER, content="Hello")]
        tools = [{"name": "some_tool", "description": "tool desc", "input_schema": {}}]

        resp = self.provider.generate_response(messages, tools=tools)

        self.assertEqual(resp.content, "I am Dolphin, ready to assist.")
        self.assertEqual(mock_urlopen.call_count, 2)
        err400.close.assert_called_once()

    @patch.dict("os.environ", {}, clear=False)
    @patch("urllib.request.urlopen")
    def test_payload_disables_thinking_by_default(self, mock_urlopen: MagicMock) -> None:
        """Verify /api/chat payload sends think=False by default."""
        import os

        os.environ.pop("OLLAMA_THINK", None)
        mock_urlopen.return_value = FakeHTTPResponse({
            "model": "qwen3.5:4b",
            "message": {"role": "assistant", "content": "Fast reply."},
            "done": True,
        })

        self.provider.generate_response([Message(role=MessageRole.USER, content="Hi")])

        req = mock_urlopen.call_args[0][0]
        sent = json.loads(req.data.decode("utf-8"))
        self.assertIn("think", sent)
        self.assertIs(sent["think"], False)

    @patch.dict("os.environ", {"OLLAMA_THINK": "true"})
    @patch("urllib.request.urlopen")
    def test_ollama_think_env_true_omits_think_field(self, mock_urlopen: MagicMock) -> None:
        """Verify OLLAMA_THINK=true omits the 'think' field from /api/chat payload."""
        mock_urlopen.return_value = FakeHTTPResponse({
            "model": "qwen3.5:4b",
            "message": {"role": "assistant", "content": "Thinking reply."},
            "done": True,
        })

        self.provider.generate_response([Message(role=MessageRole.USER, content="Hi")])

        req = mock_urlopen.call_args[0][0]
        sent = json.loads(req.data.decode("utf-8"))
        self.assertNotIn("think", sent)

    @patch.dict("os.environ", {}, clear=False)
    @patch("urllib.request.urlopen")
    def test_http_400_think_unsupported_retries_and_remembers(self, mock_urlopen: MagicMock) -> None:
        """Verify HTTP 400 mentioning 'think' retries once without 'think' and remembers per instance."""
        import os

        os.environ.pop("OLLAMA_THINK", None)
        err400 = urllib.error.HTTPError(
            "http://localhost:11434/api/chat",
            400,
            "Bad Request",
            {},
            io.BytesIO(b'{"error":"invalid option or unsupported parameter: think"}'),
        )
        err400.close = MagicMock()

        resp1 = FakeHTTPResponse({
            "model": "llama3.2",
            "message": {"role": "assistant", "content": "Retried cleanly."},
            "done": True,
        })
        resp2 = FakeHTTPResponse({
            "model": "llama3.2",
            "message": {"role": "assistant", "content": "Remembered on next turn."},
            "done": True,
        })
        mock_urlopen.side_effect = [err400, resp1, resp2]

        out1 = self.provider.generate_response([Message(role=MessageRole.USER, content="Turn 1")])
        self.assertEqual(out1.content, "Retried cleanly.")
        self.assertEqual(mock_urlopen.call_count, 2)
        err400.close.assert_called_once()

        first_payload = json.loads(mock_urlopen.call_args_list[0][0][0].data.decode("utf-8"))
        retry_payload = json.loads(mock_urlopen.call_args_list[1][0][0].data.decode("utf-8"))
        self.assertIs(first_payload.get("think"), False)
        self.assertNotIn("think", retry_payload)

        # Next turn on the same instance omits 'think' immediately (1 call)
        out2 = self.provider.generate_response([Message(role=MessageRole.USER, content="Turn 2")])
        self.assertEqual(out2.content, "Remembered on next turn.")
        self.assertEqual(mock_urlopen.call_count, 3)
        third_payload = json.loads(mock_urlopen.call_args_list[2][0][0].data.decode("utf-8"))
        self.assertNotIn("think", third_payload)


if __name__ == "__main__":
    unittest.main()
