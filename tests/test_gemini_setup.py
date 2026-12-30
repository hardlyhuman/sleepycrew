import json
import tempfile
import unittest
from pathlib import Path

from sleepycrew.core import STAGES, build_command
from sleepycrew.gemini_setup import auth_method, prepare_research_workspace
from sleepycrew.workflow import public_query


class GeminiSetupTests(unittest.TestCase):
    def test_auth_method_detects_config_without_reading_key_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = Path(tmp) / "settings.json"
            settings.write_text('{"security":{"auth":{"selectedType":"oauth-personal"}}}')
            self.assertEqual(auth_method(settings, {}), "oauth-personal")
            settings.write_text("{}")
            self.assertIsNone(auth_method(settings, {}))
            self.assertEqual(
                auth_method(settings, {"GEMINI_API_KEY": "secret-placeholder"}), "GEMINI_API_KEY"
            )

    def test_trust_only_fresh_research_folder_with_hooks_disabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = prepare_research_workspace(Path(tmp))
            self.assertEqual(path.parent, Path(tmp))
            config = json.loads((path / ".gemini/settings.json").read_text())
            self.assertFalse(config["hooksConfig"]["enabled"])
            self.assertFalse(config["skills"]["enabled"])
            self.assertIn("--skip-trust", build_command(STAGES[1], Path("/tmp/policy.toml")))

    def test_markdown_formatted_plan_query_supported(self):
        self.assertEqual(
            public_query("**PUBLIC_RESEARCH_QUERY:** Find public examples\n"), "Find public examples"
        )
        self.assertEqual(public_query("- `PUBLIC_RESEARCH_QUERY:` Public facts\n"), "Public facts")
