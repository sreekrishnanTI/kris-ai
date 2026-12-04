"""Provider package for KRIS AI.

Defines the abstract AIProvider contract, concrete model providers, and provider router.
"""

from app.providers.base import (
    AIProvider,
    ContentFilterError,
    InvalidRequestError,
    Message,
    MessageRole,
    ProviderAuthenticationError,
    ProviderError,
    ProviderRateLimitError,
    ProviderResponse,
    ProviderTimeoutError,
    ProviderUnavailableError,
    ToolCallRequest,
    extract_retry_after,
    parse_retry_after,
)
from app.providers.gemini_provider import GeminiProvider
from app.providers.mock_provider import MockProvider
from app.providers.ollama_provider import OllamaProvider
from app.providers.openai_compat_provider import OpenAICompatibleProvider
from app.providers.router import ProviderRouter, get_provider

__all__ = [
    "AIProvider",
    "ContentFilterError",
    "GeminiProvider",
    "InvalidRequestError",
    "Message",
    "MessageRole",
    "MockProvider",
    "OllamaProvider",
    "OpenAICompatibleProvider",
    "ProviderAuthenticationError",
    "ProviderError",
    "ProviderRateLimitError",
    "ProviderResponse",
    "ProviderRouter",
    "ProviderTimeoutError",
    "ProviderUnavailableError",
    "ToolCallRequest",
    "extract_retry_after",
    "get_provider",
    "parse_retry_after",
]
