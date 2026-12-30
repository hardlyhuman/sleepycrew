import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from sleepycrew.cli import main
from sleepycrew.demo import demo_provider
from sleepycrew.workflow import load_manifest

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ("PLAN.md", "RESEARCH.md", "IMPLEMENTATION.md", "CHANGES.patch", "CHANGES.stat", "REVIEW.md")

# Exercise the console entry point while checking access to the caller's decoys.
AUDITED_ENTRY_POINT = """
import os
from pathlib import Path
import sys

decoys = Path.cwd()
sentinels = {name for name, value in os.environ.items() if value == 'demo-test-secret'}

def audit(event, args):
    if event == 'open' and isinstance(args[0], (str, bytes)):
        path = Path(os.path.abspath(os.fsdecode(args[0])))
        assert path != decoys and decoys not in path.parents, path
    if event.startswith('socket.'):
        raise AssertionError(f'Unexpected network access: {event}')
    if event == 'subprocess.Popen':
        executable, _, cwd, env = args
        assert executable == 'git', executable
        assert env is not None
        assert sentinels.isdisjoint(env)
        assert not {'GIT_DIR', 'GIT_WORK_TREE', 'GIT_CONFIG_COUNT'} & env.keys()
        home = Path(env['HOME'])
        root = home.parent
        assert home != Path(os.environ['HOME'])
        assert root.name.startswith('sleepycrew-demo-')
        assert root in Path(cwd).parents, cwd
        assert env['XDG_CONFIG_HOME'] == str(home / '.config')
        assert env['GIT_CONFIG_NOSYSTEM'] == '1'
        assert env['GIT_CONFIG_GLOBAL'] == os.devnull
        assert env['GIT_ALLOW_PROTOCOL'] == ''

sys.addaudithook(audit)
from sleepycrew.cli import main
raise SystemExit(main())
"""


class DemoTests(unittest.TestCase):
    def output_paths(self, stdout, stderr=""):
        paths = dict(
            line.split(": ", 1)
            for line in stdout.splitlines()
            if line.startswith(("Demo directory: ", "Report: "))
        )
        self.assertIn("Demo directory", paths, stdout + stderr)
        demo_dir = Path(paths["Demo directory"])
        self.assertEqual(demo_dir.parent, Path("/tmp").resolve())
        self.assertTrue(demo_dir.name.startswith("sleepycrew-demo-"))
        self.addCleanup(shutil.rmtree, demo_dir)
        self.assertIn("Report", paths, stdout + stderr)
        report = Path(paths["Report"])
        self.assertEqual(report.name, "REPORT.md")
        self.assertEqual(report.parent.parent, demo_dir / "runs")
        return demo_dir, report

    def test_launcher_and_console_entry_point_produce_the_same_demo(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            decoys = root / "decoys"
            decoys.mkdir()
            home = decoys / "home"
            home.mkdir()
            (home / ".gitconfig").write_text("[credential]\n\thelper = demo-sentinel\n", encoding="utf-8")
            (home / ".git-credentials").write_text("demo-test-secret\n", encoding="utf-8")
            project = decoys / "project"
            project.mkdir()
            (project / ".git").mkdir()
            message = project / "message.txt"
            message.write_text("Unrelated project\n", encoding="utf-8")
            config = decoys / "config.json"
            config.write_text(
                json.dumps(
                    {
                        "projects": {"demo": str(project)},
                        "miner": str(decoys / "bin/miner"),
                        "runs": str(decoys / "live-runs"),
                    }
                ),
                encoding="utf-8",
            )
            bin_dir = decoys / "bin"
            bin_dir.mkdir()
            (bin_dir / "python3").symlink_to(sys.executable)
            (bin_dir / "git").symlink_to(shutil.which("git"))
            for name in (
                "claude",
                "codex",
                "gemini",
                "agy",
                "miner",
                "security",
                "git-credential-demo-sentinel",
            ):
                executable = bin_dir / name
                executable.write_text('#!/bin/sh\n: > "$0.called"\nexit 97\n', encoding="utf-8")
                executable.chmod(0o755)
            env = {
                "PATH": str(bin_dir) + os.pathsep + os.defpath,
                "PYTHONPATH": str(ROOT),
                "PYTHONPYCACHEPREFIX": str(root / "python-cache"),
                "HOME": str(home),
                "XDG_CONFIG_HOME": str(home / ".config"),
                "TMPDIR": str(decoys),
                "GIT_DIR": str(project / ".git"),
                "GIT_WORK_TREE": str(project),
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": "credential.helper",
                "GIT_CONFIG_VALUE_0": "demo-sentinel",
                **dict.fromkeys(
                    (
                        "OPENAI_API_KEY",
                        "ANTHROPIC_API_KEY",
                        "GEMINI_API_KEY",
                        "GITHUB_TOKEN",
                        "SLEEPYCREW_GATEWAY_KEY",
                        "SSH_AUTH_SOCK",
                        "DBUS_SESSION_BUS_ADDRESS",
                    ),
                    "demo-test-secret",
                ),
            }
            commands = (
                [str(ROOT / "crew"), "--config", str(decoys / "missing.json"), "demo"],
                [sys.executable, "-c", AUDITED_ENTRY_POINT, "--config", str(config), "demo"],
            )
            outputs = []
            for command in commands:
                result = subprocess.run(
                    command, cwd=decoys, env=env, capture_output=True, text=True, timeout=30
                )
                demo_dir, report = self.output_paths(result.stdout, result.stderr)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(demo_dir.stat().st_mode & 0o077, 0)
                self.assertEqual((demo_dir / "source/message.txt").read_text(encoding="utf-8"), "Hello!\n")
                self.assertNotIn("demo-test-secret", result.stdout + result.stderr)
                state = load_manifest(report.parent)
                (task,) = state["tasks"]
                self.assertTrue(state["simulated"])
                self.assertEqual(task["status"], "complete")
                self.assertEqual(task["verdict"], "APPROVE")
                self.assertEqual(
                    {name: item["status"] for name, item in task["stages"].items()},
                    dict.fromkeys(("plan", "research", "implement", "review"), "complete"),
                )
                directory = report.parent / task["key"]
                files = {name: (directory / name).read_text(encoding="utf-8") for name in ARTIFACTS}
                self.assertIn("-Hello!\n+Hello from SleepyCrew!\n", files["CHANGES.patch"])
                self.assertTrue(files["REVIEW.md"].startswith("APPROVE\n"))
                report_text = report.read_text(encoding="utf-8")
                self.assertIn("offline demo report", report_text)
                self.assertIn("simulated providers and a synthetic repository", report_text)
                self.assertIn("Supervisor verdict: APPROVE", report_text)
                fixed_report = [
                    line for line in report_text.splitlines() if not line.startswith(("Run: ", "Updated: "))
                ]
                outputs.append((demo_dir, task["key"], task["base"], files, fixed_report))

            self.assertNotEqual(outputs[0][0], outputs[1][0])
            self.assertEqual(outputs[0][1:], outputs[1][1:])
            self.assertEqual(message.read_text(encoding="utf-8"), "Unrelated project\n")
            self.assertEqual(list((project / ".git").iterdir()), [])
            self.assertFalse((decoys / "live-runs").exists())
            self.assertFalse(list(bin_dir.glob("*.called")))

    def test_fake_provider_failure_keeps_report_and_returns_nonzero(self):
        def fail_research(stage, prompt, cwd, timeout):
            if stage.name == "research":
                raise RuntimeError("simulated research failure")
            return demo_provider(stage, prompt, cwd, timeout)

        stdout = io.StringIO()
        with (
            patch("sleepycrew.demo.demo_provider", side_effect=fail_research) as provider,
            redirect_stdout(stdout),
        ):
            result = main(["demo"])
        _, report = self.output_paths(stdout.getvalue())
        self.assertEqual(result, 2)
        self.assertEqual([call.args[0].name for call in provider.call_args_list], ["plan", "research"])
        (task,) = load_manifest(report.parent)["tasks"]
        self.assertEqual(task["status"], "paused")
        self.assertEqual(task["stages"]["research"]["status"], "failed")
        self.assertEqual(task["stages"]["implement"]["status"], "pending")
        self.assertIn("simulated research failure", report.read_text(encoding="utf-8"))
