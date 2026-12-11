"""Configuration module for KRIS AI.

Handles environment loading, type-safe settings parsing, strict validation,
and defensive secret redaction to prevent accidental token exposure.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

# Define project root (d:\Kris AI\) based on this file's location: app/core/config.py
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


def resolve_data_dir(raw: Optional[str] = None) -> Path:
    """Resolve KRIS's data directory (KRIS_DATA_DIR env/arg, defaulting to <project>/data)."""
    val = raw if raw is not None else os.getenv("KRIS_DATA_DIR")
    if val and str(val).strip():
        return Path(os.path.expandvars(os.path.expanduser(str(val).strip()))).resolve()
    return PROJECT_ROOT / "data"

# Allowed configuration values
VALID_ENVIRONMENTS = {"development", "testing", "production"}
VALID_LOG_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
VALID_PROVIDERS = {"mock", "gemini", "openai", "anthropic", "ollama"}
VALID_MEMORY_BACKENDS = {"sqlite", "in_memory"}


class ConfigValidationError(ValueError):
    """Raised when environment configuration violates safety, type, or boundary constraints.
    
    Security note: Exception messages must never include raw secret values.
    """
    pass


@dataclass(frozen=True)
class Settings:
    """Immutable application settings container.
    
    Implements secure string representation to ensure sensitive credentials
    are never leaked into terminal logs, exception tracebacks, or monitoring streams.
    """
    app_name: str = "KRIS AI"
    app_env: str = "development"
    log_level: str = "INFO"
    ai_provider: str = "mock"
    ai_model: str = "mock-v1"
    ai_api_key: Optional[str] = field(default=None, repr=False)
    memory_backend: str = "sqlite"
    memory_db_path: Optional[str] = None
    max_short_term_messages: int = 20
    max_input_length: int = 2000
    ai_timeout_seconds: Optional[float] = None
    ai_tool_model: Optional[str] = None
    data_dir: Optional[str] = None

    def __repr__(self) -> str:
        """Redact secrets when printing or logging the configuration object."""
        masked_key = "***REDACTED***" if self.ai_api_key else None
        return (
            f"Settings("
            f"app_name={self.app_name!r}, "
            f"app_env={self.app_env!r}, "
            f"log_level={self.log_level!r}, "
            f"ai_provider={self.ai_provider!r}, "
            f"ai_model={self.ai_model!r}, "
            f"ai_api_key={masked_key!r}, "
            f"memory_backend={self.memory_backend!r}, "
            f"memory_db_path={self.memory_db_path!r}, "
            f"max_short_term_messages={self.max_short_term_messages}, "
            f"max_input_length={self.max_input_length}, "
            f"ai_timeout_seconds={self.ai_timeout_seconds}, "
            f"ai_tool_model={self.ai_tool_model!r}, "
            f"data_dir={self.data_dir!r}"
            f")"
        )

    def to_safe_dict(self) -> dict[str, object]:
        """Convert settings to dictionary with sensitive keys securely masked."""
        return {
            "app_name": self.app_name,
            "app_env": self.app_env,
            "log_level": self.log_level,
            "ai_provider": self.ai_provider,
            "ai_model": self.ai_model,
            "ai_api_key": "***REDACTED***" if self.ai_api_key else None,
            "memory_backend": self.memory_backend,
            "memory_db_path": self.memory_db_path,
            "max_short_term_messages": self.max_short_term_messages,
            "max_input_length": self.max_input_length,
            "ai_timeout_seconds": self.ai_timeout_seconds,
            "ai_tool_model": self.ai_tool_model,
            "data_dir": self.data_dir,
        }


def _validate_settings(
    app_name: str,
    app_env: str,
    log_level: str,
    ai_provider: str,
    ai_model: str,
    ai_api_key: Optional[str],
    max_short_term_messages: int,
    max_input_length: int,
    memory_backend: str = "sqlite",
    ai_timeout_seconds: Optional[float] = None,
) -> None:
    """Validate settings against security and operational boundaries."""
    if not app_name or not app_name.strip():
        raise ConfigValidationError("APP_NAME cannot be empty.")

    if app_env not in VALID_ENVIRONMENTS:
        raise ConfigValidationError(
            f"Invalid APP_ENV: '{app_env}'. Must be one of {sorted(VALID_ENVIRONMENTS)}."
        )

    if log_level not in VALID_LOG_LEVELS:
        raise ConfigValidationError(
            f"Invalid LOG_LEVEL: '{log_level}'. Must be one of {sorted(VALID_LOG_LEVELS)}."
        )

    if ai_provider not in VALID_PROVIDERS:
        raise ConfigValidationError(
            f"Invalid AI_PROVIDER: '{ai_provider}'. Must be one of {sorted(VALID_PROVIDERS)}."
        )

    if not ai_model or not ai_model.strip():
        raise ConfigValidationError("AI_MODEL cannot be empty.")

    if memory_backend not in VALID_MEMORY_BACKENDS:
        raise ConfigValidationError(
            f"Invalid MEMORY_BACKEND: '{memory_backend}'. Must be one of {sorted(VALID_MEMORY_BACKENDS)}."
        )

    # Providers requiring credentials
    cloud_providers_requiring_keys = {"gemini", "openai", "anthropic"}
    if ai_provider in cloud_providers_requiring_keys:
        if not ai_api_key or not ai_api_key.strip():
            raise ConfigValidationError(
                f"AI_API_KEY must be provided and non-empty when AI_PROVIDER is '{ai_provider}'."
            )

    # DoS protection limits
    if not (1 <= max_short_term_messages <= 100):
        raise ConfigValidationError(
            f"MAX_SHORT_TERM_MESSAGES must be between 1 and 100 (got {max_short_term_messages})."
        )

    if not (10 <= max_input_length <= 10000):
        raise ConfigValidationError(
            f"MAX_INPUT_LENGTH must be between 10 and 10000 (got {max_input_length})."
        )

    if ai_timeout_seconds is not None:
        if not (5.0 <= ai_timeout_seconds <= 600.0):
            raise ConfigValidationError(
                f"AI_TIMEOUT_SECONDS must be between 5.0 and 600.0 (got {ai_timeout_seconds})."
            )


def load_settings(env_file_path: Optional[Path | str] = None) -> Settings:
    """Load settings from environment variables and an optional .env file.
    
    Args:
        env_file_path: Optional path to .env file. Defaults to PROJECT_ROOT / '.env'.
        
    Returns:
        Settings: Validated immutable settings instance.
        
    Raises:
        ConfigValidationError: If configuration values are invalid or bounds are violated.
    """
    target_env_file = Path(env_file_path) if env_file_path else PROJECT_ROOT / ".env"
    
    # Load .env without overriding already set system/test environment variables
    if target_env_file.is_file():
        load_dotenv(dotenv_path=target_env_file, override=False)

    app_name = os.getenv("APP_NAME", "KRIS AI").strip()
    app_env = os.getenv("APP_ENV", "development").strip().lower()
    log_level = os.getenv("LOG_LEVEL", "INFO").strip().upper()
    ai_provider = os.getenv("AI_PROVIDER", "mock").strip().lower()
    ai_model = os.getenv("AI_MODEL", "mock-v1").strip()
    ai_api_key = os.getenv("AI_API_KEY") or os.getenv("GEMINI_API_KEY")
    if ai_api_key is not None:
        ai_api_key = ai_api_key.strip()
        if not ai_api_key:
            ai_api_key = None

    memory_backend = os.getenv("MEMORY_BACKEND", os.getenv("KRIS_MEMORY_BACKEND", "sqlite")).strip().lower()
    memory_db_path = os.getenv("MEMORY_DB_PATH", os.getenv("KRIS_MEMORY_DB_PATH"))
    if memory_db_path is not None:
        memory_db_path = memory_db_path.strip()
        if not memory_db_path:
            memory_db_path = None

    # Parse and validate numeric boundaries
    raw_max_messages = os.getenv("MAX_SHORT_TERM_MESSAGES", "20")
    try:
        max_short_term_messages = int(raw_max_messages)
    except ValueError as exc:
        raise ConfigValidationError(
            f"MAX_SHORT_TERM_MESSAGES must be an integer (got '{raw_max_messages}')."
        ) from exc

    raw_max_input = os.getenv("MAX_INPUT_LENGTH", "2000")
    try:
        max_input_length = int(raw_max_input)
    except ValueError as exc:
        raise ConfigValidationError(
            f"MAX_INPUT_LENGTH must be an integer (got '{raw_max_input}')."
        ) from exc

    raw_timeout = os.getenv("AI_TIMEOUT_SECONDS") or os.getenv("PROVIDER_TIMEOUT_SECONDS")
    ai_timeout_seconds: Optional[float] = None
    if raw_timeout is not None and raw_timeout.strip():
        try:
            ai_timeout_seconds = float(raw_timeout.strip())
        except ValueError as exc:
            raise ConfigValidationError(
                f"AI_TIMEOUT_SECONDS must be a number (got '{raw_timeout}')."
            ) from exc

    ai_tool_model = (os.getenv("AI_TOOL_MODEL") or "").strip() or None
    data_dir = (os.getenv("KRIS_DATA_DIR") or "").strip() or None

    _validate_settings(
        app_name=app_name,
        app_env=app_env,
        log_level=log_level,
        ai_provider=ai_provider,
        ai_model=ai_model,
        ai_api_key=ai_api_key,
        max_short_term_messages=max_short_term_messages,
        max_input_length=max_input_length,
        memory_backend=memory_backend,
        ai_timeout_seconds=ai_timeout_seconds,
    )

    return Settings(
        app_name=app_name,
        app_env=app_env,
        log_level=log_level,
        ai_provider=ai_provider,
        ai_model=ai_model,
        ai_api_key=ai_api_key,
        memory_backend=memory_backend,
        memory_db_path=memory_db_path,
        max_short_term_messages=max_short_term_messages,
        max_input_length=max_input_length,
        ai_timeout_seconds=ai_timeout_seconds,
        ai_tool_model=ai_tool_model,
        data_dir=data_dir,
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Cached singleton accessor for application settings.
    
    Call get_settings.cache_clear() if environment needs to be reloaded in tests.
    """
    return load_settings()
