"""Unit tests for the centralized logging subsystem and safe redacting formatter."""

from __future__ import annotations

import logging
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.core.config import Settings
from app.core.logging import (
    RedactingFormatter,
    get_logger,
    reset_logging,
    setup_logging,
    ROOT_LOGGER_NAME,
)


class TestLoggingSubsystem(unittest.TestCase):
    """Test suite verifying logger configuration, idempotency, secret scrubbing, and fault tolerance."""

    def setUp(self) -> None:
        reset_logging()
        self.temp_dir = tempfile.TemporaryDirectory()
        self.log_file = Path(self.temp_dir.name) / "test_kris.log"

    def tearDown(self) -> None:
        reset_logging()
        self.temp_dir.cleanup()

    def test_setup_logging_honors_configured_level(self) -> None:
        """Verify setup_logging sets root logger level according to settings."""
        settings_debug = Settings(log_level="DEBUG")
        logger = setup_logging(
            settings=settings_debug,
            log_file=self.log_file,
            force_reconfigure=True,
        )
        self.assertEqual(logger.level, logging.DEBUG)

        settings_warn = Settings(log_level="WARNING")
        logger = setup_logging(
            settings=settings_warn,
            log_file=self.log_file,
            force_reconfigure=True,
        )
        self.assertEqual(logger.level, logging.WARNING)

    def test_setup_logging_idempotent_no_duplicate_handlers(self) -> None:
        """Verify calling setup_logging multiple times does not duplicate handlers."""
        settings = Settings(log_level="INFO")
        logger = setup_logging(
            settings=settings,
            log_file=self.log_file,
            force_reconfigure=True,
        )
        handler_count_1 = len(logger.handlers)

        # Second call without force_reconfigure should be a no-op
        setup_logging(settings=settings, log_file=self.log_file, force_reconfigure=False)
        self.assertEqual(len(logger.handlers), handler_count_1)

    def test_redacting_formatter_scrubs_api_keys_and_tokens(self) -> None:
        """Verify RedactingFormatter replaces API keys and bearer tokens with ***REDACTED***."""
        formatter = RedactingFormatter()

        # Google API key pattern
        raw_text_1 = "Request failed with key AIzaSyB1234567890123456789012345678901 in url"
        redacted_1 = formatter.redact(raw_text_1)
        self.assertNotIn("AIzaSyB1234567890123456789012345678901", redacted_1)
        self.assertIn("***REDACTED***", redacted_1)

        # OpenAI / generic sk- token pattern
        raw_text_2 = "Authorization token: sk-abc123456789012345678901234567890"
        redacted_2 = formatter.redact(raw_text_2)
        self.assertNotIn("sk-abc123456789012345678901234567890", redacted_2)
        self.assertIn("***REDACTED***", redacted_2)

        # Bearer token pattern
        raw_text_3 = "Headers: {'Authorization': 'Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.xyz'}"
        redacted_3 = formatter.redact(raw_text_3)
        self.assertNotIn("eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.xyz", redacted_3)
        self.assertIn("***REDACTED***", redacted_3)

    def test_redacting_formatter_scrubs_configured_secret(self) -> None:
        """Verify custom secrets configured in settings are scrubbed."""
        custom_secret = "my_custom_super_secret_passphrase_456"
        formatter = RedactingFormatter(secrets=[custom_secret])

        raw_text = f"Connection string contains secret: {custom_secret} and some parameters."
        redacted = formatter.redact(raw_text)
        self.assertNotIn(custom_secret, redacted)
        self.assertIn("***REDACTED***", redacted)

    def test_setup_logging_handles_filesystem_failure_gracefully(self) -> None:
        """Verify setup_logging falls back without raising exception if directory creation fails."""
        settings = Settings()
        with patch.object(Path, "mkdir", side_effect=OSError("Read-only filesystem")):
            # Should not crash KRIS AI, attaches fallback stream handler
            logger = setup_logging(
                settings=settings,
                log_file=self.log_file,
                force_reconfigure=True,
            )
            self.assertIsNotNone(logger)
            # Verify logger has at least one handler (fallback)
            self.assertTrue(len(logger.handlers) > 0)

    def test_get_logger_returns_namespaced_child_logger(self) -> None:
        """Verify get_logger returns child logger under root hierarchy."""
        agent_logger = get_logger("agent")
        self.assertEqual(agent_logger.name, f"{ROOT_LOGGER_NAME}.agent")

        root_logger = get_logger(ROOT_LOGGER_NAME)
        self.assertEqual(root_logger.name, ROOT_LOGGER_NAME)

    def test_test_suite_uses_temporary_log_directory(self) -> None:
        """Verify test runs redirect default logging away from real data/logs/kris.log."""
        import app.core.logging as logging_mod

        real_default = logging_mod.PROJECT_ROOT / "data" / "logs" / "kris.log"
        self.assertNotEqual(logging_mod.DEFAULT_LOG_FILE.resolve(), real_default.resolve())
        logger = setup_logging(settings=Settings(), force_reconfigure=True)
        self.assertIsNotNone(logger)


if __name__ == "__main__":
    unittest.main()
