import json
import unittest

from sleepycrew.antigravity import agy_prompt, build_agy_command, parse_agy_result
from sleepycrew.process import ProcessFailure


class AntigravityTests(unittest.TestCase):
    def test_command_applies_research_role_restrictions(self):
        cmd = build_agy_command("/test/agy", "gemini-4-neon-xhigh")
        self.assertIn("--sandbox", cmd)
        self.assertEqual(cmd[cmd.index("--mode") + 1], "plan")
        self.assertNotIn("--dangerously-skip-permissions", cmd)
        self.assertEqual(cmd[cmd.index("--model") + 1], "gemini-4-neon-xhigh")
        settings = json.loads(cmd[cmd.index("--settings") + 1])
        for rule in ("command(*)", "read_file(*)", "write_file(*)", "mcp(*)", "execute_url(*)"):
            self.assertIn(rule, settings["permissions"]["deny"])
        self.assertFalse(settings["allowNonWorkspaceAccess"])

    def test_stream_protocol_extracts_final_response(self):
        user = json.loads(agy_prompt("Public question"))
        self.assertEqual(user["message"]["content"], "Public question")
        data = '{"event":"step_update"}\n{"event":"result","result":{"response":"Evidence"}}\n'
        self.assertEqual(parse_agy_result(data), "Evidence")
        with self.assertRaises(ProcessFailure):
            parse_agy_result('{"event":"step_update"}')
