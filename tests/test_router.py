"""Unit and security tests for ProviderRouter and hardware utilities."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from app.core.config import ConfigValidationError, Settings
from app.core.hardware import get_model_recommendations, get_system_specs
from app.providers.gemini_provider import GeminiProvider
from app.providers.mock_provider import MockProvider
from app.providers.ollama_provider import OllamaProvider
from app.providers.router import ProviderRouter, get_provider


class TestProviderRouter(unittest.TestCase):
    """Test suite covering dynamic provider selection, fallback behaviors, and hardware inspection."""

    def test_get_supported_providers(self) -> None:
        """Verify list of supported providers includes mock, gemini, and ollama."""
        supported = ProviderRouter.get_supported_providers()
        self.assertIn("mock", supported)
        self.assertIn("gemini", supported)
        self.assertIn("ollama", supported)

    def test_route_to_mock_provider(self) -> None:
        """Verify routing to mock provider produces MockProvider instance."""
        settings = Settings(ai_provider="mock", ai_model="mock-v1")
        provider = ProviderRouter.create_provider(settings=settings)
        self.assertIsInstance(provider, MockProvider)
        self.assertEqual(provider.model, "mock-v1")

    def test_route_to_gemini_provider(self) -> None:
        """Verify routing to gemini produces GeminiProvider instance with key."""
        settings = Settings(
            ai_provider="gemini",
            ai_model="gemini-1.5-flash",
            ai_api_key="fake-test-key-12345",
        )
        provider = ProviderRouter.create_provider(settings=settings)
        self.assertIsInstance(provider, GeminiProvider)
        self.assertEqual(provider.model, "gemini-1.5-flash")

    def test_route_to_ollama_provider(self) -> None:
        """Verify routing to ollama produces OllamaProvider instance."""
        settings = Settings(ai_provider="ollama", ai_model="llama3.2")
        provider = ProviderRouter.create_provider(settings=settings)
        self.assertIsInstance(provider, OllamaProvider)
        self.assertEqual(provider.model, "llama3.2")

    def test_unsupported_provider_raises_error(self) -> None:
        """Verify unknown provider raises ConfigValidationError when fallback is disabled."""
        settings = Settings(ai_provider="unsupported_cloud_xyz")
        with self.assertRaises(ConfigValidationError) as ctx:
            ProviderRouter.create_provider(settings=settings, fallback_to_mock=False)
        self.assertIn("Unsupported AI provider", str(ctx.exception))

    def test_unsupported_provider_with_fallback(self) -> None:
        """Verify unknown provider falls back to MockProvider when fallback_to_mock is True."""
        settings = Settings(ai_provider="unknown_provider")
        provider = ProviderRouter.create_provider(settings=settings, fallback_to_mock=True)
        self.assertIsInstance(provider, MockProvider)

    def test_convenience_get_provider(self) -> None:
        """Verify module-level get_provider helper creates provider."""
        settings = Settings(ai_provider="mock")
        provider = get_provider(settings=settings)
        self.assertIsInstance(provider, MockProvider)

    def test_router_preserves_provider_specific_default_timeouts(self) -> None:
        """Verify router preserves Gemini (30s) and Ollama (180s) defaults when unset."""
        gemini_settings = Settings(
            ai_provider="gemini",
            ai_model="gemini-1.5-flash",
            ai_api_key="fake-test-key-12345",
            ai_timeout_seconds=None,
        )
        gemini = ProviderRouter.create_provider(settings=gemini_settings)
        self.assertIsInstance(gemini, GeminiProvider)
        self.assertEqual(gemini.timeout, 30.0)

        ollama_settings = Settings(
            ai_provider="ollama",
            ai_model="llama3.2",
            ai_timeout_seconds=None,
        )
        ollama = ProviderRouter.create_provider(settings=ollama_settings)
        self.assertIsInstance(ollama, OllamaProvider)
        self.assertEqual(ollama.timeout, 180.0)

    def test_router_propagates_custom_timeout_override(self) -> None:
        """Verify explicit ai_timeout_seconds overrides defaults for both providers."""
        gemini_settings = Settings(
            ai_provider="gemini",
            ai_model="gemini-1.5-flash",
            ai_api_key="fake-test-key-12345",
            ai_timeout_seconds=45.0,
        )
        gemini = ProviderRouter.create_provider(settings=gemini_settings)
        self.assertEqual(gemini.timeout, 45.0)

        ollama_settings = Settings(
            ai_provider="ollama",
            ai_model="llama3.2",
            ai_timeout_seconds=45.0,
        )
        ollama = ProviderRouter.create_provider(settings=ollama_settings)
        self.assertEqual(ollama.timeout, 45.0)

    # Hardware inspection tests
    def test_get_system_specs_returns_safe_dict(self) -> None:
        """Verify get_system_specs returns structured dictionary without crashing."""
        specs = get_system_specs()
        self.assertIn("os_name", specs)
        self.assertIn("architecture", specs)
        self.assertIn("cpu_count", specs)
        self.assertIn("python_version", specs)
        self.assertGreaterEqual(specs["cpu_count"], 1)

    def test_get_model_recommendations(self) -> None:
        """Verify hardware guidance calculates appropriate model tiers."""
        rec_small = get_model_recommendations(vram_gb=4.0)
        self.assertEqual(rec_small["recommended_tier"], "Small (1B - 3B)")

        rec_std = get_model_recommendations(vram_gb=8.0)
        self.assertEqual(rec_std["recommended_tier"], "Standard (7B - 8B)")

        rec_adv = get_model_recommendations(vram_gb=16.0)
        self.assertEqual(rec_adv["recommended_tier"], "Advanced (14B)")

        rec_flagship = get_model_recommendations(vram_gb=24.0)
        self.assertEqual(rec_flagship["recommended_tier"], "Workstation (32B - 70B)")


if __name__ == "__main__":
    unittest.main()
