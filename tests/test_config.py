"""Unit and security tests for app.core.config."""

import os
import unittest
from unittest.mock import patch

from app.core.config import (
    ConfigValidationError,
    Settings,
    load_settings,
    get_settings,
)


class TestConfig(unittest.TestCase):
    """Test suite for configuration loading, security, and validation."""

    def setUp(self) -> None:
        """Reset cached settings before each test."""
        get_settings.cache_clear()

    def tearDown(self) -> None:
        """Clear cache after each test."""
        get_settings.cache_clear()

    def test_default_settings(self) -> None:
        """Verify default settings load cleanly without any environment variables."""
        with patch.dict(os.environ, {}, clear=True):
            settings = load_settings(env_file_path="non_existent_file.env")
            self.assertEqual(settings.app_name, "KRIS AI")
            self.assertEqual(settings.app_env, "development")
            self.assertEqual(settings.log_level, "INFO")
            self.assertEqual(settings.ai_provider, "mock")
            self.assertEqual(settings.ai_model, "mock-v1")
            self.assertIsNone(settings.ai_api_key)
            self.assertEqual(settings.max_short_term_messages, 20)
            self.assertEqual(settings.max_input_length, 2000)

    def test_mock_provider_does_not_require_api_key(self) -> None:
        """Verify mock and local providers do not require an API key."""
        with patch.dict(os.environ, {"AI_PROVIDER": "mock"}, clear=True):
            settings = load_settings(env_file_path="non_existent_file.env")
            self.assertEqual(settings.ai_provider, "mock")
            self.assertIsNone(settings.ai_api_key)

    def test_cloud_provider_requires_api_key(self) -> None:
        """Verify cloud providers fail fast when API key is missing."""
        for provider in ("gemini", "openai", "anthropic"):
            with self.subTest(provider=provider):
                with patch.dict(os.environ, {"AI_PROVIDER": provider}, clear=True):
                    with self.assertRaises(ConfigValidationError) as ctx:
                        load_settings(env_file_path="non_existent_file.env")
                    self.assertIn("AI_API_KEY must be provided", str(ctx.exception))

    def test_cloud_provider_succeeds_with_api_key(self) -> None:
        """Verify cloud provider succeeds when API key is provided."""
        env_vars = {
            "AI_PROVIDER": "gemini",
            "AI_API_KEY": "test-secret-key-12345",
            "AI_MODEL": "gemini-1.5-pro",
        }
        with patch.dict(os.environ, env_vars, clear=True):
            settings = load_settings(env_file_path="non_existent_file.env")
            self.assertEqual(settings.ai_provider, "gemini")
            self.assertEqual(settings.ai_api_key, "test-secret-key-12345")

    def test_secret_is_masked_in_repr(self) -> None:
        """Security test: Verify raw API keys never appear in repr() or str()."""
        raw_secret = "super_confidential_secret_key_999"
        settings = Settings(ai_provider="mock", ai_api_key=raw_secret)
        repr_output = repr(settings)
        str_output = str(settings)

        self.assertNotIn(raw_secret, repr_output)
        self.assertNotIn(raw_secret, str_output)
        self.assertIn("***REDACTED***", repr_output)

    def test_secret_is_masked_in_safe_dict(self) -> None:
        """Security test: Verify raw API keys are redacted in to_safe_dict()."""
        raw_secret = "confidential_api_token"
        settings = Settings(ai_provider="mock", ai_api_key=raw_secret)
        safe_dict = settings.to_safe_dict()

        self.assertEqual(safe_dict["ai_api_key"], "***REDACTED***")

    def test_invalid_app_env_raises_validation_error(self) -> None:
        """Verify unrecognized APP_ENV values are rejected."""
        with patch.dict(os.environ, {"APP_ENV": "invalid_environment"}, clear=True):
            with self.assertRaises(ConfigValidationError) as ctx:
                load_settings(env_file_path="non_existent_file.env")
            self.assertIn("Invalid APP_ENV", str(ctx.exception))

    def test_invalid_log_level_raises_validation_error(self) -> None:
        """Verify unrecognized LOG_LEVEL values are rejected."""
        with patch.dict(os.environ, {"LOG_LEVEL": "VERBOSE"}, clear=True):
            with self.assertRaises(ConfigValidationError) as ctx:
                load_settings(env_file_path="non_existent_file.env")
            self.assertIn("Invalid LOG_LEVEL", str(ctx.exception))

    def test_invalid_ai_provider_raises_validation_error(self) -> None:
        """Verify unrecognized AI_PROVIDER values are rejected."""
        with patch.dict(os.environ, {"AI_PROVIDER": "unsupported_ai"}, clear=True):
            with self.assertRaises(ConfigValidationError) as ctx:
                load_settings(env_file_path="non_existent_file.env")
            self.assertIn("Invalid AI_PROVIDER", str(ctx.exception))

    def test_short_term_messages_boundary_validation(self) -> None:
        """Verify boundary checks on MAX_SHORT_TERM_MESSAGES to prevent DoS/OOM."""
        # Value too low
        with patch.dict(os.environ, {"MAX_SHORT_TERM_MESSAGES": "0"}, clear=True):
            with self.assertRaises(ConfigValidationError):
                load_settings(env_file_path="non_existent_file.env")

        # Value too high
        with patch.dict(os.environ, {"MAX_SHORT_TERM_MESSAGES": "101"}, clear=True):
            with self.assertRaises(ConfigValidationError):
                load_settings(env_file_path="non_existent_file.env")

        # Non-integer
        with patch.dict(os.environ, {"MAX_SHORT_TERM_MESSAGES": "ten"}, clear=True):
            with self.assertRaises(ConfigValidationError):
                load_settings(env_file_path="non_existent_file.env")

    def test_max_input_length_boundary_validation(self) -> None:
        """Verify boundary checks on MAX_INPUT_LENGTH."""
        with patch.dict(os.environ, {"MAX_INPUT_LENGTH": "5"}, clear=True):
            with self.assertRaises(ConfigValidationError):
                load_settings(env_file_path="non_existent_file.env")

        with patch.dict(os.environ, {"MAX_INPUT_LENGTH": "15000"}, clear=True):
            with self.assertRaises(ConfigValidationError):
                load_settings(env_file_path="non_existent_file.env")

    def test_cached_singleton_behavior(self) -> None:
        """Verify get_settings returns cached immutable instance."""
        s1 = get_settings()
        s2 = get_settings()
        self.assertIs(s1, s2)

    def test_ai_timeout_seconds_valid_configuration(self) -> None:
        """Verify AI_TIMEOUT_SECONDS and PROVIDER_TIMEOUT_SECONDS parse correctly."""
        with patch.dict(os.environ, {"AI_TIMEOUT_SECONDS": "45.0"}, clear=True):
            settings = load_settings(env_file_path="non_existent_file.env")
            self.assertEqual(settings.ai_timeout_seconds, 45.0)
            self.assertEqual(settings.to_safe_dict()["ai_timeout_seconds"], 45.0)

        with patch.dict(os.environ, {"PROVIDER_TIMEOUT_SECONDS": "90"}, clear=True):
            settings = load_settings(env_file_path="non_existent_file.env")
            self.assertEqual(settings.ai_timeout_seconds, 90.0)

    def test_ai_timeout_seconds_boundary_validation(self) -> None:
        """Verify AI_TIMEOUT_SECONDS enforces inclusive range 5.0 to 600.0."""
        # Value too low (< 5.0)
        with patch.dict(os.environ, {"AI_TIMEOUT_SECONDS": "4.9"}, clear=True):
            with self.assertRaises(ConfigValidationError) as ctx:
                load_settings(env_file_path="non_existent_file.env")
            self.assertIn("between 5.0 and 600.0", str(ctx.exception))

        # Value too high (> 600.0)
        with patch.dict(os.environ, {"AI_TIMEOUT_SECONDS": "600.1"}, clear=True):
            with self.assertRaises(ConfigValidationError) as ctx:
                load_settings(env_file_path="non_existent_file.env")
            self.assertIn("between 5.0 and 600.0", str(ctx.exception))

        # Non-numeric string
        with patch.dict(os.environ, {"AI_TIMEOUT_SECONDS": "sixty"}, clear=True):
            with self.assertRaises(ConfigValidationError) as ctx:
                load_settings(env_file_path="non_existent_file.env")
            self.assertIn("must be a number", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
