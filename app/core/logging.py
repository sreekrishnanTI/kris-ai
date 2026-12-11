"""Centralized, secure logging subsystem for KRIS AI.

Provides standard library logging configuration with automatic secret redaction,
rotating file logs, bounded retention, and defensive initialization.

Security & Architecture Guarantees:
- Zero third-party dependencies (standard library logging).
- Sensitive credentials, API keys, and bearer tokens are automatically redacted.
- Handlers are initialized safely and idempotently without duplicate attachment.
- Filesystem or permission failures during log directory creation never crash the application.
- Minimal, structured diagnostic logging without prompt or conversation leakage.
"""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import sys
from typing import Optional

from app.core.config import Settings, get_settings, resolve_data_dir

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_LOG_DIR = PROJECT_ROOT / "data" / "logs"
DEFAULT_LOG_FILE = DEFAULT_LOG_DIR / "kris.log"

# Default file rotation boundaries (5 MB per file, max 3 rotated backups)
DEFAULT_MAX_BYTES = 5 * 1024 * 1024
DEFAULT_BACKUP_COUNT = 3

# Regex patterns matching known token and credential structures
REDACTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Google API Keys (e.g. AIzaSy... or AIza...)
    re.compile(r"AIza[0-9A-Za-z_\-]{20,}", re.IGNORECASE),
    # OpenAI / Anthropic / Generic sk- keys
    re.compile(r"sk-[a-zA-Z0-9_\-]{20,}", re.IGNORECASE),
    # Bearer tokens
    re.compile(r"Bearer\s+[a-zA-Z0-9_\-\.]{20,}", re.IGNORECASE),
    # Key-value assignments like api_key='...' or secret="..."
    re.compile(
        r"(?:api[_-]?key|token|secret)['\":\s=]+['\"]?([a-zA-Z0-9_\-]{8,})['\"]?",
        re.IGNORECASE,
    ),
)

ROOT_LOGGER_NAME = "kris"

# Attach NullHandler to root logger hierarchy to prevent unhandled logger warnings
logging.getLogger(ROOT_LOGGER_NAME).addHandler(logging.NullHandler())


class RedactingFormatter(logging.Formatter):
    """Log formatter that automatically scrubs credentials, API keys, and bearer tokens."""

    def __init__(
        self,
        fmt: Optional[str] = None,
        datefmt: Optional[str] = None,
        secrets: Optional[list[str]] = None,
    ) -> None:
        super().__init__(fmt=fmt, datefmt=datefmt)
        self.secrets: list[str] = [
            s.strip() for s in (secrets or []) if s and len(s.strip()) >= 6
        ]

    def format(self, record: logging.LogRecord) -> str:
        formatted = super().format(record)
        return self.redact(formatted)

    def redact(self, text: str) -> str:
        """Sanitize text by replacing sensitive patterns and explicit secrets with ***REDACTED***."""
        if not text:
            return ""

        sanitized = text

        # 1. Redact known explicit secrets
        for secret in self.secrets:
            if secret in sanitized:
                sanitized = sanitized.replace(secret, "***REDACTED***")

        # 2. Redact matching regex token patterns
        for pattern in REDACTION_PATTERNS:
            sanitized = pattern.sub("***REDACTED***", sanitized)

        return sanitized


_logging_initialized = False


def setup_logging(
    settings: Optional[Settings] = None,
    log_file: Optional[Path | str] = None,
    force_reconfigure: bool = False,
    include_console: bool = False,
) -> logging.Logger:
    """Initialize centralized logging for KRIS AI safely and idempotently.

    Args:
        settings: Application settings for log_level and secret resolution.
        log_file: Optional path override for the rotating log file.
        force_reconfigure: If True, clears existing handlers and reconfigures.
        include_console: If True, attaches a stderr StreamHandler (kept False by default for CLI).

    Returns:
        logging.Logger: The configured 'kris' root logger.
    """
    global _logging_initialized

    logger = logging.getLogger(ROOT_LOGGER_NAME)

    if _logging_initialized and not force_reconfigure:
        return logger

    if settings is None:
        try:
            settings = get_settings()
        except Exception:
            settings = Settings()

    # Determine numeric log level from settings
    level_name = (settings.log_level or "INFO").upper()
    numeric_level = getattr(logging, level_name, logging.INFO)
    logger.setLevel(numeric_level)

    # Clean existing non-Null handlers if reconfiguring
    if force_reconfigure:
        for handler in list(logger.handlers):
            if not isinstance(handler, logging.NullHandler):
                logger.removeHandler(handler)

    # Build known secrets list for redaction
    known_secrets: list[str] = []
    if settings.ai_api_key:
        known_secrets.append(settings.ai_api_key)

    formatter = RedactingFormatter(
        fmt="%(asctime)s [%(levelname)s] [%(name)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        secrets=known_secrets,
    )

    # Resolve target log file (explicit override > KRIS_DATA_DIR / settings.data_dir > DEFAULT_LOG_FILE)
    if log_file:
        target_path = Path(log_file)
    elif getattr(settings, "data_dir", None):
        target_path = resolve_data_dir(settings.data_dir) / "logs" / "kris.log"
    elif (os.getenv("KRIS_DATA_DIR") or "").strip():
        target_path = resolve_data_dir() / "logs" / "kris.log"
    else:
        target_path = DEFAULT_LOG_FILE

    file_handler_attached = False
    try:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            filename=str(target_path),
            maxBytes=DEFAULT_MAX_BYTES,
            backupCount=DEFAULT_BACKUP_COUNT,
            encoding="utf-8",
            delay=True,
        )
        file_handler.setLevel(numeric_level)
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)
        file_handler_attached = True
    except Exception as exc:
        # File or directory creation failed; do not crash KRIS AI
        fallback_handler = logging.StreamHandler(sys.stderr)
        fallback_handler.setLevel(logging.WARNING)
        fallback_handler.setFormatter(formatter)
        logger.addHandler(fallback_handler)
        logger.warning(
            "Could not initialize rotating file logger at '%s': %s. Fallback to stderr.",
            target_path,
            exc,
        )

    # Optional console handler for testing or debugging
    if include_console and file_handler_attached:
        console_handler = logging.StreamHandler(sys.stderr)
        console_handler.setLevel(numeric_level)
        console_handler.setFormatter(formatter)
        logger.addHandler(console_handler)

    _logging_initialized = True
    return logger


def get_logger(name: str = ROOT_LOGGER_NAME) -> logging.Logger:
    """Retrieve a named logger safely under the 'kris' hierarchy."""
    if name == ROOT_LOGGER_NAME or name.startswith(f"{ROOT_LOGGER_NAME}."):
        return logging.getLogger(name)
    return logging.getLogger(f"{ROOT_LOGGER_NAME}.{name}")


def reset_logging() -> None:
    """Reset the logging subsystem and close/detach handlers (useful for testing)."""
    global _logging_initialized
    logger = logging.getLogger(ROOT_LOGGER_NAME)
    for handler in list(logger.handlers):
        if not isinstance(handler, logging.NullHandler):
            try:
                handler.close()
            except Exception:
                pass
            logger.removeHandler(handler)
    _logging_initialized = False

