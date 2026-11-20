"""AI Provider Router and Selection Architecture for KRIS AI.

Enables dynamic, configuration-driven routing between local AI runtimes (Ollama/GPU),
free cloud APIs (Gemini), and offline test doubles (MockProvider) without vendor lock-in.
"""

from __future__ import annotations

from typing import Optional

from app.core.config import ConfigValidationError, Settings, get_settings
from app.providers.base import AIProvider
from app.providers.gemini_provider import GeminiProvider
from app.providers.mock_provider import MockProvider
from app.providers.ollama_provider import OllamaProvider

SUPPORTED_PROVIDERS = {"mock", "gemini", "ollama"}


class ProviderRouter:
    """Factory and router for instantiating AI providers based on configuration and policies."""

    @classmethod
    def get_supported_providers(cls) -> list[str]:
        """Return list of supported provider identifiers."""
        return sorted(SUPPORTED_PROVIDERS)

    @classmethod
    def create_provider(
        cls,
        settings: Optional[Settings] = None,
        provider_name: Optional[str] = None,
        fallback_to_mock: bool = False,
    ) -> AIProvider:
        """Instantiate and return the appropriate AIProvider.
        
        Args:
            settings: Optional application settings. Defaults to get_settings().
            provider_name: Explicit provider override. Defaults to settings.ai_provider.
            fallback_to_mock: If True, falls back to MockProvider on configuration errors.
            
        Returns:
            AIProvider: Configured, validated provider instance.
            
        Raises:
            ConfigValidationError: If the requested provider is unsupported or credentials missing.
        """
        active_settings = settings or get_settings()
        name = (provider_name or active_settings.ai_provider).strip().lower()

        if name not in SUPPORTED_PROVIDERS:
            if fallback_to_mock:
                return MockProvider(model=active_settings.ai_model, settings=active_settings)
            raise ConfigValidationError(
                f"Unsupported AI provider '{name}'. Must be one of {sorted(SUPPORTED_PROVIDERS)}."
            )

        timeout_kwargs: dict[str, Any] = {}
        if active_settings.ai_timeout_seconds is not None:
            timeout_kwargs["timeout"] = active_settings.ai_timeout_seconds

        try:
            if name == "mock":
                return MockProvider(
                    model=active_settings.ai_model,
                    settings=active_settings,
                )
            elif name == "gemini":
                return GeminiProvider(
                    model=active_settings.ai_model,
                    api_key=active_settings.ai_api_key,
                    settings=active_settings,
                    **timeout_kwargs,
                )
            elif name == "ollama":
                chat = OllamaProvider(
                    model=active_settings.ai_model,
                    settings=active_settings,
                    **timeout_kwargs,
                )
                tool_model = active_settings.ai_tool_model
                if tool_model and tool_model != active_settings.ai_model:
                    from app.providers.dual_provider import DualModelProvider
                    tools = OllamaProvider(model=tool_model, settings=active_settings, **timeout_kwargs)
                    return DualModelProvider(tool_provider=tools, chat_provider=chat, settings=active_settings)
                return chat
        except Exception as exc:
            if fallback_to_mock:
                return MockProvider(model=active_settings.ai_model, settings=active_settings)
            raise

        # Fallback safeguard
        return MockProvider(model=active_settings.ai_model, settings=active_settings)


def get_provider(settings: Optional[Settings] = None) -> AIProvider:
    """Convenience bootstrap function to get the configured AIProvider."""
    return ProviderRouter.create_provider(settings=settings)
