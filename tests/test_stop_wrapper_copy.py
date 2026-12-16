"""Review fix: the Stop wrapper must survive copy.copy (used by research_provider for /practice) without
recursion, and changes to the copy must never reach the real provider."""

from __future__ import annotations

import copy
import threading
import unittest

from app.core.config import Settings
from app.providers.mock_provider import MockProvider
from app.research.orchestrator import research_provider
from app.web.server import _StopCheckProvider, _StopRequested


class TestStopWrapperCopy(unittest.TestCase):
    def setUp(self):
        self.settings = Settings()
        self.inner = MockProvider(model="real-model", settings=self.settings)
        self.event = threading.Event()
        self.wrapper = _StopCheckProvider(self.inner, self.event, _StopRequested)

    def test_copy_does_not_recurse_and_is_independent(self):
        clone = copy.copy(self.wrapper)
        clone.model = "changed"
        self.assertEqual(self.inner.model, "real-model")

    def test_research_provider_leaves_real_settings_alone(self):
        clone = research_provider(self.wrapper)
        self.assertGreaterEqual(clone.settings.max_input_length, 10_000)
        self.assertEqual(self.inner.settings.max_input_length, self.settings.max_input_length)

    def test_copy_still_checks_stop(self):
        clone = copy.copy(self.wrapper)
        self.event.set()
        with self.assertRaises(_StopRequested):
            clone.generate_response([])

    def test_unknown_private_names_raise_attribute_error(self):
        with self.assertRaises(AttributeError):
            getattr(self.wrapper, "__setstate__no_such__")


if __name__ == "__main__":
    unittest.main()
