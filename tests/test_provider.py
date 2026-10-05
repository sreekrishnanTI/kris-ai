"""Unit and security tests for AI Provider abstraction and MockProvider."""

from dataclasses import FrozenInstanceError
import socket
import subprocess
import unittest
from unittest.mock import patch

from app.core.config import Settings
from app.providers.base import (
    AIProvider,
    InvalidRequestError,
    Message,
    MessageRole,
    ProviderError,
    ProviderResponse,
    ProviderUnavailableError,
    ToolCallRequest,
)
from app.providers.mock_provider import MockProvider


class TestProviderContractAndMock(unittest.TestCase):
    """Test suite covering provider contract, validation, security, and mock behavior."""

    def setUp(self) -> None:
        """Create fresh default settings and mock provider for each test."""
        self.settings = Settings(
            ai_provider="mock",
            ai_model="mock-v1",
            ai_api_key=None,
            max_short_term_messages=5,
            max_input_length=100,
        )
        self.provider = MockProvider(model="mock-v1", settings=self.settings)

    # 1. MockProvider can be instantiated
    def test_mock_provider_instantiation(self) -> None:
        """Verify MockProvider instantiates cleanly with model and settings."""
        self.assertIsInstance(self.provider, AIProvider)
        self.assertEqual(self.provider.model, "mock-v1")
        self.assertEqual(self.provider.call_count, 0)
        self.assertIsNone(self.provider.last_messages)

    # 2. MockProvider requires no API key
    def test_mock_provider_requires_no_api_key(self) -> None:
        """Verify MockProvider operates without any API key present in settings."""
        self.assertIsNone(self.settings.ai_api_key)
        response = self.provider.generate_response([Message(role=MessageRole.USER, content="Hello")])
        self.assertIsInstance(response, ProviderResponse)
        self.assertTrue(response.is_success)

    # 3. A valid user message produces a ProviderResponse
    def test_valid_user_message_produces_response(self) -> None:
        """Verify valid user message returns structured ProviderResponse with correct fields."""
        messages = [
            Message(role=MessageRole.SYSTEM, content="System initializing."),
            Message(role=MessageRole.USER, content="Status check"),
        ]
        response = self.provider.generate_response(messages)

        self.assertIsInstance(response, ProviderResponse)
        self.assertEqual(response.model, "mock-v1")
        self.assertEqual(response.finish_reason, "stop")
        self.assertFalse(response.has_tool_calls)
        self.assertIn("Status check", response.content)
        self.assertEqual(self.provider.call_count, 1)
        self.assertEqual(len(self.provider.last_messages), 2)

    # 4. The response is deterministic
    def test_response_is_deterministic(self) -> None:
        """Verify identical inputs produce identical deterministic mock outputs."""
        messages = [Message(role=MessageRole.USER, content="Predictable query")]
        resp1 = self.provider.generate_response(messages)
        resp2 = self.provider.generate_response(messages)

        self.assertEqual(resp1.content, resp2.content)
        self.assertEqual(resp1.finish_reason, resp2.finish_reason)
        self.assertEqual(resp1.model, resp2.model)
        self.assertEqual(resp1.content, "[MOCK] I received your message: Predictable query")

    # 5. Invalid message roles are rejected
    def test_invalid_message_roles_rejected(self) -> None:
        """Verify string roles outside system/user/assistant/tool raise InvalidRequestError."""
        with self.assertRaises(InvalidRequestError) as ctx:
            Message(role="hacker", content="Test")
        self.assertIn("Invalid message role", str(ctx.exception))

        with self.assertRaises(InvalidRequestError):
            Message(role=123, content="Test")  # type: ignore

    # 6. Empty/invalid message content is rejected
    def test_empty_or_whitespace_message_content_rejected(self) -> None:
        """Verify empty strings or purely whitespace content raise InvalidRequestError."""
        with self.assertRaises(InvalidRequestError) as ctx:
            Message(role=MessageRole.USER, content="")
        self.assertIn("cannot be empty", str(ctx.exception))

        with self.assertRaises(InvalidRequestError):
            Message(role=MessageRole.USER, content="   \t\n  ")

        with self.assertRaises(InvalidRequestError):
            Message(role=MessageRole.USER, content=None)  # type: ignore

    # 7. Excessively large input is rejected according to our configuration policy
    def test_excessively_large_input_rejected(self) -> None:
        """Verify message exceeding max_input_length is rejected with InvalidRequestError."""
        # Config has max_input_length=100
        oversized_content = "X" * 101
        msg = Message(role=MessageRole.USER, content=oversized_content)
        with self.assertRaises(InvalidRequestError) as ctx:
            self.provider.generate_response([msg])
        self.assertIn("exceeds maximum input length", str(ctx.exception))

    def test_excessive_message_count_rejected(self) -> None:
        """Verify sequence exceeding max_short_term_messages is rejected."""
        # Config has max_short_term_messages=5
        msgs = [Message(role=MessageRole.USER, content=f"msg {i}") for i in range(6)]
        with self.assertRaises(InvalidRequestError) as ctx:
            self.provider.generate_response(msgs)
        self.assertIn("exceeds maximum allowed limit", str(ctx.exception))

    def test_empty_message_sequence_rejected(self) -> None:
        """Verify empty sequence raises InvalidRequestError."""
        with self.assertRaises(InvalidRequestError):
            self.provider.generate_response([])

    # 8. Provider exceptions behave predictably
    def test_provider_exceptions_hierarchy(self) -> None:
        """Verify custom exception inheritance and chaining behavior."""
        self.assertTrue(issubclass(InvalidRequestError, ProviderError))
        self.assertTrue(issubclass(ProviderUnavailableError, ProviderError))

        # Test exception chaining without leaking sensitive internal details
        cause = ConnectionRefusedError("Connection reset by peer")
        err = ProviderUnavailableError("Downstream provider unreachable.")
        err.__cause__ = cause
        self.assertIs(err.__cause__, cause)
        self.assertEqual(str(err), "Downstream provider unreachable.")

    # 9. No secret appears in provider errors or representations
    def test_no_secret_appears_in_representation_or_errors(self) -> None:
        """Verify secrets in settings or environment never leak into provider representations."""
        secret_settings = Settings(
            ai_provider="mock",
            ai_api_key="super_secret_key_never_leak_this",
        )
        provider_with_secret = MockProvider(settings=secret_settings)
        prov_repr = repr(provider_with_secret.settings)

        self.assertNotIn("super_secret_key_never_leak_this", prov_repr)
        self.assertIn("***REDACTED***", prov_repr)

    # 10. The provider does not perform network or OS operations
    def test_mock_provider_never_calls_network_or_os(self) -> None:
        """Security test: Prove MockProvider performs zero socket or subprocess operations."""
        with patch.object(socket, "socket", side_effect=RuntimeError("Network access forbidden")):
            with patch.object(subprocess, "Popen", side_effect=RuntimeError("Subprocess forbidden")):
                messages = [Message(role=MessageRole.USER, content="Safe offline query")]
                response = self.provider.generate_response(messages)
                self.assertIn("[MOCK]", response.content)

    # Immutability and serialization tests
    def test_message_immutability(self) -> None:
        """Verify Message is immutable (frozen)."""
        msg = Message(role=MessageRole.USER, content="Immutable message")
        with self.assertRaises(FrozenInstanceError):
            msg.content = "Mutated"  # type: ignore

    def test_message_to_dict_serialization(self) -> None:
        """Verify serialization to standard dictionary format."""
        msg = Message(role=MessageRole.TOOL, content="Result payload", name="get_time")
        d = msg.to_dict()
        self.assertEqual(d, {"role": "tool", "content": "Result payload", "name": "get_time"})

    def test_tool_call_request_validation(self) -> None:
        """Verify ToolCallRequest validation."""
        req = ToolCallRequest(id="call_123", name="get_time", arguments={"timezone": "UTC"})
        self.assertEqual(req.id, "call_123")
        self.assertEqual(req.name, "get_time")

        with self.assertRaises(InvalidRequestError):
            ToolCallRequest(id="", name="get_time")

        with self.assertRaises(InvalidRequestError):
            ToolCallRequest(id="call_123", name="")


if __name__ == "__main__":
    unittest.main()
