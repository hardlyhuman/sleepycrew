import fcntl
import os
import signal
import sys
import tempfile
import time
import unittest
from contextlib import suppress
from pathlib import Path

from sleepycrew.core import (
    STAGES,
    Candidate,
    build_command,
    parse_duration,
    select_candidates,
    workflow_stages,
)
from sleepycrew.process import ProcessFailure, run_command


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
        command = build_command(STAGES[2], Path("/tmp/policy.toml"), "configured-model")
        self.assertIn("--ignore-user-config", command)
        self.assertEqual(command[command.index("--model") + 1], "configured-model")

    def test_codex_planner_is_read_only_and_supports_high_reasoning(self):
        plan = workflow_stages("codex")[0]
        self.assertEqual(plan.agent, "codex")
        command = build_command(plan, Path("/tmp/policy.toml"), "planner-model", "high")
        self.assertIn("read-only", command)
        self.assertNotIn("workspace-write", command)
        self.assertIn("model_reasoning_effort=high", command)
        self.assertIn("--ignore-user-config", command)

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
        with tempfile.TemporaryDirectory() as d:
            result = run_command([sys.executable, "-c", "print(input().upper())"], "hello\n", Path(d), 3)
            self.assertEqual(result.strip(), "HELLO")

    def test_process_timeout_is_reported(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ProcessFailure):
                run_command([sys.executable, "-c", "import time; time.sleep(5)"], "", Path(d), 0.1)


class ProcessCancellationTests(unittest.TestCase):
    PROCESS_TREE = """\
import fcntl
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

if sys.argv[1] == "descendant":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    with Path("descendant.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        print("APPROVE", flush=True)
        Path("descendant.tmp").write_text(str(os.getpid()))
        Path("descendant.tmp").replace("descendant.pid")
        time.sleep(15)
else:
    Path("leader.pid").write_text(str(os.getpid()))
    subprocess.Popen([sys.executable, __file__, "descendant"])
    if sys.argv[1] == "wait":
        time.sleep(15)
"""

    def assert_tree_stopped(self, failure, message, *, cancel_from_monitor):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root / "tree.py"
            script.write_text(self.PROCESS_TREE)
            leader_pid = root / "leader.pid"
            descendant_pid = root / "descendant.pid"

            def monitor():
                if descendant_pid.is_file():
                    raise failure(message)

            try:
                with self.assertRaisesRegex(failure, message):
                    run_command(
                        [sys.executable, str(script), "wait" if cancel_from_monitor else "exit"],
                        "",
                        root,
                        3 if cancel_from_monitor else 2,
                        monitor=monitor if cancel_from_monitor else None,
                        poll_interval=0.05,
                    )
                self.assertTrue(descendant_pid.is_file(), "Subprocess tree never signaled readiness")
                with self.assertRaises(ProcessLookupError):
                    os.kill(int(leader_pid.read_text()), 0)

                # The kernel releases this lock on exit, even if the orphan is still a zombie.
                with (root / "descendant.lock").open("r+") as lock:
                    deadline = time.monotonic() + 1
                    while True:
                        try:
                            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                            break
                        except BlockingIOError:
                            if time.monotonic() >= deadline:
                                self.fail("Descendant survived process-group cancellation")
                            time.sleep(0.01)
            finally:
                # A broken cancellation path must not leave the fixture running.
                if leader_pid.is_file():
                    with suppress(ProcessLookupError):
                        os.killpg(int(leader_pid.read_text()), signal.SIGKILL)

    def test_monitor_failure_stops_process_group(self):
        self.assert_tree_stopped(ProcessFailure, "Synthetic monitor cancellation", cancel_from_monitor=True)

    def test_keyboard_interrupt_stops_process_group(self):
        self.assert_tree_stopped(KeyboardInterrupt, "Synthetic interrupt", cancel_from_monitor=True)

    def test_timeout_stops_descendant_after_group_leader_exits(self):
        self.assert_tree_stopped(ProcessFailure, "timed out", cancel_from_monitor=False)


if __name__ == "__main__":
    unittest.main()
