import tempfile
import unittest
from pathlib import Path

from sleepycrew.core import Candidate, build_command, select_candidates, parse_duration, STAGES, workflow_stages
from sleepycrew.process import run_command, ProcessFailure

class CoreTests(unittest.TestCase):
    def test_role_commands_are_ordered_and_restricted(self):
        self.assertEqual([s.name for s in STAGES], ["plan", "research", "implement", "review"])
        self.assertEqual([s.agent for s in STAGES], ["claude", "gemini", "codex", "claude"])
        commands = {s.name: build_command(s, Path("/tmp/policy.toml")) for s in STAGES}
        for role in ("plan", "review"):
            self.assertIn("--restricted", commands[role])
            self.assertIn("--strict-mcp-config", commands[role])
            self.assertEqual(commands[role][commands[role].index("--tools") + 1], "")
        self.assertIn("plan", commands["research"])
        self.assertIn("--sandbox", commands["research"])
        self.assertNotIn("yolo", commands["research"])
        self.assertIn("workspace-write", commands["implement"])
        self.assertIn("sandbox_workspace_write.network_access=false", commands["implement"])

    def test_explicit_codex_model_retains_config_isolation(self):
        command=build_command(STAGES[2],Path("/tmp/policy.toml"),"configured-model")
        self.assertIn("--ignore-user-config",command)
        self.assertEqual(command[command.index("--model")+1],"configured-model")

    def test_codex_planner_is_read_only_and_supports_high_reasoning(self):
        plan=workflow_stages("codex")[0]
        self.assertEqual(plan.agent,"codex")
        command=build_command(plan,Path("/tmp/policy.toml"),"planner-model","high")
        self.assertIn("read-only",command)
        self.assertNotIn("workspace-write",command)
        self.assertIn("model_reasoning_effort=high",command)
        self.assertIn("--ignore-user-config",command)

    def test_ranked_selection_excludes_completed_and_deduplicates(self):
        a = Candidate("sealed", "A task", 4, "2026-12-18")
        b = Candidate("i-love-pets", "A task", 3, "2026-12-17")
        c = Candidate("sealed", "Another task", 2, "2026-12-16")
        self.assertNotEqual(a.key, b.key)
        self.assertEqual(select_candidates([a, a, b, c], {a.key}, 2), [b, c])

    def test_duration_validation(self):
        self.assertEqual(parse_duration("1h30m"), 5400)
        self.assertEqual(parse_duration("45m"), 2700)
        for bad in ("0m", "999h", "-10m", "1hgarbage"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_duration(bad)

    def test_process_accepts_stdin_and_captures_output(self):
        import sys
        with tempfile.TemporaryDirectory() as d:
            result = run_command([sys.executable, "-c", "print(input().upper())"], "hello\n", Path(d), 3)
            self.assertEqual(result.strip(), "HELLO")

    def test_process_timeout_is_reported(self):
        import sys
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ProcessFailure):
                run_command([sys.executable, "-c", "import time; time.sleep(5)"], "", Path(d), .1)

if __name__ == "__main__":
    unittest.main()
