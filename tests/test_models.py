import unittest

from sleepycrew.models import choose, eligible


class ModelTests(unittest.TestCase):
    def test_catalog_picks_advertised_alias_and_supported_effort(self):
        entries = eligible(
            [
                {
                    "model": "gpt-6-astra",
                    "displayName": "GPT-6.3 Astra",
                    "supportedReasoningEfforts": [{"reasoningEffort": "high"}, {"reasoningEffort": "xhigh"}],
                },
                {
                    "model": "gpt-6.2-sol",
                    "supportedReasoningEfforts": [{"reasoningEffort": "medium"}, {"reasoningEffort": "high"}],
                },
                {"model": "codex-auto-review", "supportedReasoningEfforts": [{"reasoningEffort": "high"}]},
            ]
        )
        self.assertEqual(choose(entries, "plan", "gpt-6.3-astra", "xhigh"), ("gpt-6-astra", "xhigh"))
        self.assertEqual(choose(entries, "implement", "gpt-6.2-sol", "high"), ("gpt-6.2-sol", "high"))
        self.assertEqual(len(entries), 2)

    def test_only_advertised_default_can_be_fallback(self):
        entries = eligible(
            [
                {
                    "model": "supported-default",
                    "isDefault": True,
                    "supportedReasoningEfforts": [{"reasoningEffort": "medium"}],
                }
            ]
        )
        self.assertEqual(choose(entries, "plan", "unavailable", "xhigh"), ("supported-default", "medium"))
        with self.assertRaises(ValueError):
            choose(entries, "plan", "unavailable", "low")

    def test_hidden_and_review_only_catalog_rejected(self):
        with self.assertRaises(ValueError):
            eligible(
                [
                    {
                        "model": "codex-auto-review",
                        "supportedReasoningEfforts": [{"reasoningEffort": "high"}],
                    },
                    {
                        "model": "hidden",
                        "hidden": True,
                        "supportedReasoningEfforts": [{"reasoningEffort": "high"}],
                    },
                ]
            )
