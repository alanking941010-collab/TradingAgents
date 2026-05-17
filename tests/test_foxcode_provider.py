"""Tests for Foxcode provider support in TradingAgents."""

from __future__ import annotations

import os
import unittest

import pytest

from tradingagents.llm_clients.factory import _OPENAI_COMPATIBLE, create_llm_client
from tradingagents.llm_clients.model_catalog import get_known_models, get_model_options


@pytest.mark.unit
class TestFoxcodeProvider(unittest.TestCase):
    def test_foxcode_is_supported_by_openai_compatible_factory(self):
        self.assertIn("foxcode", _OPENAI_COMPATIBLE)

    def test_foxcode_catalog_exposes_gpt55_for_quick_and_deep_modes(self):
        self.assertIn("foxcode", get_known_models())
        self.assertIn("gpt-5.5", get_known_models()["foxcode"])
        self.assertIn(("GPT-5.5 via Foxcode Codex Responses", "gpt-5.5"), get_model_options("foxcode", "quick"))
        self.assertIn(("GPT-5.5 via Foxcode Codex Responses", "gpt-5.5"), get_model_options("foxcode", "deep"))

    def test_factory_creates_foxcode_client_with_default_coding_endpoint(self):
        os.environ["FOXCODE_API_KEY"] = "test-foxcode-key-12345"
        try:
            client = create_llm_client(provider="foxcode", model="gpt-5.5")
            self.assertEqual(client.provider, "foxcode")
            self.assertEqual(client.model, "gpt-5.5")
            self.assertTrue(client.validate_model())

            llm = client.get_llm()
            self.assertEqual(llm.openai_api_base, "https://code.newcli.com/codex/v1")
            self.assertEqual(
                llm.openai_api_key.get_secret_value(),
                "test-foxcode-key-12345",
            )
            self.assertTrue(llm.use_responses_api)
        finally:
            del os.environ["FOXCODE_API_KEY"]


if __name__ == "__main__":
    unittest.main()
