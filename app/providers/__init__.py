"""Provider package for KRIS AI.

Defines the abstract AIProvider contract, concrete model providers, and provider router.
"""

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
from app.providers.gemini_provider import GeminiProvider
from app.providers.mock_provider import MockProvider
from app.providers.ollama_provider import OllamaProvider
from app.providers.router import ProviderRouter, get_provider

__all__ = [
    "AIProvider",
    "GeminiProvider",
    "InvalidRequestError",
    "Message",
    "MessageRole",
    "MockProvider",
    "OllamaProvider",
    "ProviderError",
    "ProviderResponse",
    "ProviderRouter",
    "ProviderUnavailableError",
    "ToolCallRequest",
    "get_provider",
]
