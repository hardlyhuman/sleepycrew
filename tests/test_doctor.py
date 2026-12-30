import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from sleepycrew.cli import main


class DoctorTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.home = self.root / "home"
        self.home.mkdir()
        self.calls = self.root / "calls.jsonl"
        self.policy = self.root / "policy.toml"
        self.policy.touch()
        self.config = self.root / "config.json"
        self.env = {"PATH": str(self.bin), "HOME": str(self.home)}
        self.write_config()
        self.stub("miner", {})
        self.stub("git", {})
        self.claude_help = """Usage: claude [options] [command]
Options:
  --restricted
  --strict-mcp-config
  --mcp-config <config>
  --disable-slash-commands
  --tools <tools>
  --no-session-persistence
  --output-format <format>
  -p, --print
  --model <model>
Commands:
  auth  Manage authentication
"""
        self.claude = {
            ("--version",): (0, "2.1.7 (Claude Code)"),
            ("--help",): (0, self.claude_help),
            ("auth", "--help"): (0, "Commands:\n  status  Show status"),
            ("auth", "status"): (0, '{"loggedIn": true, "email": "account@example.test"}'),
        }
        self.codex = {
            ("--version",): (0, "codex-cli 0.99.1"),
            ("--help",): (
                0,
                "Commands:\n  exec  Run\n  login  Manage login\n  app-server  Server\n\n"
                "Options:\n  -a, --ask-for-approval <mode>",
            ),
            ("exec", "--help"): (
                0,
                "Options:\n  --ignore-user-config\n  -s, --sandbox <mode>\n"
                "  -c, --config <key=value>\n  --skip-git-repo-check\n  --color <color>",
            ),
            ("app-server", "--help"): (0, "Options:\n  --listen <url>"),
            ("login", "--help"): (0, "Commands:\n  status  Show login status"),
            ("login", "status"): (0, "Logged in using an API key - fake-secret-from-status"),
        }
        self.gemini = {
            ("--version",): (0, "0.12.3-nightly.20261218.fake-build-token"),
            ("--help",): (
                0,
                "Options:\n  -s, --sandbox\n  --skip-trust\n  --approval-mode\n"
                "  -e, --extensions\n  --allowed-mcp-server-names\n  --policy\n"
                "  --output-format\n  -p, --prompt",
            ),
        }
        self.agy = {
            ("--version",): (0, "Antigravity CLI 1.2.3"),
            ("--help",): (
                0,
                "Available Commands:\n  login  Manage login\n\nOptions:\n"
                "  --mode\n  --sandbox\n  --disable-slash-commands\n  --model\n"
                "  --settings\n  --input-format\n  --output-format",
            ),
            ("login", "--help"): (0, "Options:\n  --status  Show sign-in status"),
            ("login", "--status"): (0, "Signed in as account@example.test"),
        }

    def write_config(self, **overrides):
        config = {
            "miner": "bin/miner",
            "runs": "runs",
            "policy": self.policy.name,
            "projects": {"example": None},
            **overrides,
        }
        self.config.write_text(json.dumps(config))

    def stub(self, name, responses, folder=None):
        path = (folder or self.bin) / name
        path.write_text(
            f"#!{sys.executable}\n"
            "import json, os, sys, time\n"
            "args = tuple(sys.argv[1:])\n"
            f"with open({str(self.calls)!r}, 'a') as record:\n"
            f"    record.write(json.dumps([{name!r}, *args]) + '\\n')\n"
            "assert sys.stdin.read() == ''\n"
            "assert 'GEMINI_API_KEY' not in os.environ\n"
            f"responses = {responses!r}\n"
            "result, output = responses.get(args, (90, 'unexpected command'))\n"
            "if output is None:\n"
            "    time.sleep(10)\n"
            "else:\n"
            "    print(output, file=sys.stderr)\n"
            "sys.exit(result)\n"
        )
        path.chmod(0o755)

    def doctor(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, self.env, clear=True), patch("sleepycrew.cli.ROOT", self.root):
            with redirect_stdout(stdout), redirect_stderr(stderr):
                code = main(["--config", str(self.config), "doctor"])
        output = stdout.getvalue()
        self.assertEqual(stderr.getvalue(), "")
        for secret in ("fake-secret", "account@example.test", "fake-build-token"):
            self.assertNotIn(secret, output)
        self.assertFalse((self.root / "runs").exists())
        calls = (
            [json.loads(line) for line in self.calls.read_text().splitlines()] if self.calls.exists() else []
        )
        return code, output, calls

    def test_reports_versions_scoped_flags_and_auth_without_inference(self):
        self.write_config(strict_weekly_quota=True, models={"claude": "--fake-secret-model"})
        self.env["GEMINI_API_KEY"] = "fake-secret-from-env"
        for name in ("claude", "codex", "gemini"):
            self.stub(name, getattr(self, name))

        code, output, calls = self.doctor()

        self.assertEqual(code, 0, output)
        for version in ("2.1.7", "0.99.1", "0.12.3-nightly.20261218"):
            self.assertIn(f"version {version}", output)
        self.assertIn("codex flags advertised · --ask-for-approval", output)
        self.assertIn("codex exec flags advertised", output)
        self.assertIn("codex app-server flags advertised · --listen", output)
        self.assertIn("Auth configured locally", output)
        self.assertEqual(output.count("Auth signed in"), 2)
        expected = [(name, *args) for name in ("claude", "codex", "gemini") for args in getattr(self, name)]
        self.assertCountEqual([tuple(call) for call in calls], expected)

    def test_reports_missing_and_incompatible_providers_and_signed_out(self):
        self.claude[("--help",)] = (
            0,
            self.claude_help.replace("--restricted", "--restricted-extra")
            + "    Example text mentions --restricted\n",
        )
        self.claude[("auth", "status")] = (1, '{"loggedIn": false, "details": "fake-secret-error"}')
        self.stub("claude", self.claude)
        self.codex[("--help",)] = (
            0,
            "Options:\n  --ask-for-approval <mode>\n\n  login appears in an example only",
        )
        self.stub("codex", self.codex)
        self.stub("gemini", self.gemini, folder=self.root)
        self.env["PATH"] = os.pathsep.join((os.path.relpath(self.root), self.env["PATH"]))

        code, output, calls = self.doctor()

        self.assertEqual(code, 1)
        self.assertIn("claude flags missing · --restricted", output)
        self.assertIn("Auth signed out. Run claude auth login", output)
        self.assertIn("codex exec is missing from help", output)
        self.assertIn("Auth unknown. Check sign-in with codex login", output)
        self.assertIn("gemini · missing", output)
        self.assertNotIn(["codex", "login", "status"], calls)
        self.assertFalse(any(call[0] == "gemini" for call in calls))

    def test_antigravity_fallback_and_account_only_auth(self):
        self.write_config(research_provider="agy")
        fallback = self.home / ".local" / "bin"
        fallback.mkdir(parents=True)
        self.stub("agy", self.agy, folder=fallback)
        self.stub("claude", self.claude)
        self.stub("codex", self.codex)

        code, output, calls = self.doctor()
        self.assertEqual(code, 0, output)
        self.assertIn("agy · found, version 1.2.3", output)
        self.assertIn(["agy", "login", "--status"], calls)

        settings = self.home / ".gemini" / "antigravity-cli" / "settings.json"
        settings.parent.mkdir(parents=True)
        for config in ('{"modelProvider":"gemini","apiKey":"fake-secret-from-config"}', "[]"):
            with self.subTest(config=config):
                settings.write_text(config)
                self.calls.unlink()

                code, output, calls = self.doctor()

                self.assertEqual(code, 1)
                self.assertIn("Auth blocked. Check Antigravity settings", output)
                self.assertNotIn(["agy", "login", "--status"], calls)

    def test_probe_timeout_and_oversized_help_have_safe_diagnostics(self):
        self.stub("claude", self.claude)
        self.stub("codex", self.codex)
        self.gemini[("--version",)] = (0, None)
        self.gemini[("--help",)] = (0, "fake-secret" * 15000)
        self.stub("gemini", self.gemini)
        self.policy.unlink()

        with patch("sleepycrew.doctor.PROBE_TIMEOUT", 0.5):
            code, output, _ = self.doctor()

        self.assertEqual(code, 1)
        self.assertIn("version check timed out", output)
        self.assertIn("Help returned too much output", output)
        self.assertIn("Auth method undetected", output)
        self.assertIn("Gemini policy · missing", output)


class ProbeTests(unittest.TestCase):
    def test_stderr_cannot_override_stdout_or_leak_credentials(self):
        from sleepycrew.doctor import probe_environment
        from sleepycrew.process import run_probe

        script = "import sys; print('1.2.3'); print('fake-secret', file=sys.stderr)"
        with tempfile.TemporaryDirectory() as tmp:
            code, text = run_probe([sys.executable, "-c", script], tmp, 5, probe_environment())
        self.assertEqual(code, 0)
        self.assertEqual(text.strip(), "1.2.3")

    def test_free_review_does_not_require_claude(self):
        from sleepycrew.doctor import show_doctor

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            policy = root / "policy.toml"
            policy.touch()
            cfg = dict(
                planning_provider="codex",
                research_provider="agy",
                review_provider="freellmapi",
                projects={"test": None},
                miner=Path(sys.executable),
                policy=policy,
            )
            with (
                patch("sleepycrew.doctor.check_provider", return_value=True) as probe,
                patch("sleepycrew.freellmapi_review.gateway_key", return_value="fake-secret"),
                redirect_stdout(io.StringIO()) as captured,
            ):
                self.assertEqual(show_doctor(cfg, root), 0)
            self.assertEqual([c.args[1] for c in probe.call_args_list], ["codex", "agy"])
            self.assertNotIn("fake-secret", captured.getvalue())
