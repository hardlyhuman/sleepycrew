import fcntl
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from research_fixtures import research_fixture

from sleepycrew.cli import main, read_config
from sleepycrew.core import STAGES, Candidate
from sleepycrew.process import ProcessFailure
from sleepycrew.workflow import create_run, load_manifest, save


class CLITests(unittest.TestCase):
    def test_reviews_only_cli_preserves_guard_and_skips_other_providers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = root / "config.json"
            config.write_text(
                json.dumps(
                    {
                        "miner": "./missing",
                        "runs": "./runs",
                        "projects": {"sample": None},
                        "planning_provider": "codex",
                        "strict_weekly_quota": True,
                        "codex_reserve": 50,
                        "quota_buffer": 0,
                        "review_provider": "freellmapi",
                        "freellmapi_review_projects": ["sample"],
                        "freellmapi_review_routes": ["nemotron-ultra", "kilo-auto-free"],
                    }
                )
            )
            run = create_run(root / "runs", [Candidate("sample", "Check sample")])
            state = load_manifest(run)
            task = state["tasks"][0]
            directory = run / task["key"]
            for stage in STAGES[:3]:
                task["stages"][stage.name]["status"] = "complete"
                (directory / stage.artifact).write_text(stage.name)
            (directory / "CHANGES.patch").write_text("+sample")
            (directory / "CHANGES.stat").write_text("one file")
            task["status"] = "paused"
            task["stages"]["review"]["status"] = "deferred"
            save(run, state)
            args = ["--config", str(config), "resume", run.name, "--reviews-only", "--for", "10m"]
            output = io.StringIO()
            with (
                redirect_stdout(output),
                patch.dict(os.environ, {"PATH": ""}),
                patch("sleepycrew.cli.check_weekly") as quota,
                patch("sleepycrew.cli.require_research_auth") as auth,
                patch("sleepycrew.freellmapi_review.gateway_key", return_value="fake") as key,
                patch(
                    "sleepycrew.process.run_command",
                    side_effect=[ProcessFailure("review: rate limited"), "CHANGES_REQUIRED\nFix sample"],
                ) as calls,
            ):
                self.assertEqual(main(args), 0)
                key.assert_not_called()
                self.assertEqual(load_manifest(run), state)
                self.assertIn("NVIDIA Nemotron 3 Ultra → Kilo Auto Free · 180s/attempt", output.getvalue())
                self.assertIn("stop all Codex stages at 50%", output.getvalue())
                self.assertEqual(main(args + ["--execute"]), 0)
                self.assertEqual(main(args + ["--execute"]), 0)
                self.assertEqual(
                    [c.args[0][-1] for c in calls.call_args_list], ["nemotron-ultra", "kilo-auto-free"]
                )
                quota.assert_not_called()
                auth.assert_not_called()
            result = load_manifest(run)["tasks"][0]
            self.assertEqual(result["verdict"], "CHANGES_REQUIRED")
            self.assertEqual(result["stages"]["review"]["fallback_reasons"], ["nemotron-ultra: rate limited"])

    def test_report_html_selects_saved_run_and_markdown_remains_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = root / "config.json"
            config.write_text(json.dumps({"miner": "unused", "runs": "runs", "projects": {"personal": None}}))
            old, latest = (root / "runs" / run_id for run_id in ("20261217", "20261218"))
            for run in (old, latest):
                run.mkdir(parents=True)
                (run / "manifest.json").write_text(json.dumps({"schema": 1, "tasks": []}))
            markdown = old / "REPORT.md"
            markdown.write_text("# Saved Markdown report\n")
            args = ["--config", str(config), "report"]

            with redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(main(args + ["--html"]), 0)
            self.assertEqual(stdout.getvalue().strip(), str(latest.resolve() / "REPORT.html"))
            self.assertIn("No tasks in this run.", (latest / "REPORT.html").read_text())
            self.assertFalse((old / "REPORT.html").exists())

            with redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(main(args + [old.name, "--html"]), 0)
            self.assertEqual(stdout.getvalue().strip(), str(old.resolve() / "REPORT.html"))
            self.assertIn(old.name, (old / "REPORT.html").read_text())

            with redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(main(args + [old.name]), 0)
            self.assertEqual(stdout.getvalue(), "# Saved Markdown report\n\n")
            self.assertEqual(markdown.read_text(), "# Saved Markdown report\n")

    def test_auto_revision_requires_a_json_boolean(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "config.json"
            raw = {"miner": "miner", "runs": "runs", "projects": {"personal": None}}
            config.write_text(json.dumps(raw))
            self.assertIs(read_config(config)["auto_revision"], False)
            for invalid in (1, "false", None, []):
                with self.subTest(value=invalid):
                    config.write_text(json.dumps(dict(raw, auto_revision=invalid)))
                    with self.assertRaisesRegex(ValueError, "auto_revision must be a boolean"):
                        read_config(config)

    def test_dry_run_and_full_pipeline_with_stub_executables(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir = root / "bin"
            bin_dir.mkdir()

            def executable(name, body):
                file = bin_dir / name
                file.write_text("#!/bin/sh\nset -eu\n" + body)
                file.chmod(0o755)
                return file

            miner = executable(
                "miner",
                """if [ "$1" = status ]; then
  printf '%s\\n' '{"agents":[{"name":"codex","installed":true,"left_percent":90}]}'
else
  printf '%s\\n' '[{"text":"Write public example","mentions":1,"last_seen":"2026-12-18"}]'
fi
""",
            )
            executable(
                "claude",
                """prompt=$(cat)
case "$prompt" in
  *"Revised diff"*) printf 'APPROVE\\nReviewed revision.\\n' ;;
  *"supervising reviewer"*)
    if [ "${TEST_AUTO_REVISION:-}" = 1 ]; then
      printf 'CHANGES_REQUIRED\\nCorrect the artifact.\\n'
    else
      printf 'APPROVE\\nReviewed.\\n'
    fi ;;
  *) printf 'PUBLIC_RESEARCH_QUERY: Find public examples\\nAcceptance criteria\\n' ;;
esac
""",
            )
            executable("gemini", "cat >/dev/null\ncat <<'RESEARCH'\n" + research_fixture() + "RESEARCH\n")
            executable(
                "codex",
                """prompt=$(cat)
case "$prompt" in
  *"one corrective pass"*) printf 'Corrected artifact\\n' > result.md ;;
  *) printf 'Artifact\\n' > result.md ;;
esac
printf 'Updated result.md.\\n'
""",
            )
            executable("caffeinate", "exit 0\n")
            policy = root / "policy.toml"
            policy.write_text("")
            config = root / "config.json"
            config.write_text(
                json.dumps(
                    {
                        "miner": str(miner),
                        "runs": str(root / "runs"),
                        "policy": str(policy),
                        "projects": {"personal": None},
                        "codex_reserve": 40,
                    }
                )
            )
            args = ["--config", str(config), "run", "--project", "personal", "--for", "5m"]
            with patch.dict(
                os.environ,
                {
                    "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                    "GEMINI_API_KEY": "test-only-no-network",
                },
            ):
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    self.assertEqual(main(args), 0)
                    self.assertFalse((root / "runs").exists())
                    result = main(args + ["--execute"])
                    self.assertEqual(result, 0)
            run = next(p for p in (root / "runs").iterdir() if p.is_dir())
            task = load_manifest(run)["tasks"][0]
            self.assertEqual(task["status"], "complete")
            self.assertIn("+Artifact", (run / task["key"] / "CHANGES.patch").read_text())
            self.assertIn("APPROVE", (run / "REPORT.md").read_text())
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(main(["--config", str(config), "inspect-patch", "latest", "--json"]), 0)
            (inspection,) = json.loads(output.getvalue())["inspections"]
            self.assertEqual(inspection["base"], task["base"]["snapshot_commit"])
            self.assertEqual(inspection["paths"], [{"path": "result.md", "added": 1, "deleted": 0}])

            raw = json.loads(config.read_text())
            raw.update(auto_revision=True, claude_review_limit=2)
            config.write_text(json.dumps(raw))
            with (
                patch.dict(
                    os.environ,
                    {
                        "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                        "GEMINI_API_KEY": "test-only-no-network",
                        "TEST_AUTO_REVISION": "1",
                    },
                ),
                patch("sleepycrew.cli.read_live_weekly", return_value=90) as read_weekly,
                redirect_stdout(io.StringIO()),
                redirect_stderr(io.StringIO()),
            ):
                self.assertEqual(main(args + ["--execute", "--repeat"]), 0)
            read_weekly.assert_called_once()
            revised_run = next(p for p in (root / "runs").iterdir() if p.is_dir() and p != run)
            revised_task = load_manifest(revised_run)["tasks"][0]
            self.assertEqual(revised_task["status"], "complete")
            self.assertIn(
                "+Corrected artifact", (revised_run / revised_task["key"] / "REVISED.patch").read_text()
            )

    def test_research_only_help(self):
        for command in ("run", "resume"):
            with self.subTest(command=command), redirect_stdout(io.StringIO()) as stdout:
                with self.assertRaises(SystemExit) as result:
                    main([command, "--help"])
                self.assertEqual(result.exception.code, 0)
                self.assertIn("--workflow {full,research-only}", stdout.getvalue())

    def test_research_only_cli_dispatch_and_mode_scoped_completion(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            policy = root / "policy.toml"
            policy.touch()
            config = root / "config.json"
            config.write_text(
                json.dumps(
                    {
                        "miner": "unused",
                        "runs": "runs",
                        "policy": "policy.toml",
                        "projects": {"personal": None},
                        "strict_weekly_quota": True,
                    }
                )
            )
            common = ["--config", str(config)]
            run_args = common + ["run", "--project", "personal", "--task", "Research a topic"]
            research_args = run_args + ["--workflow", "research-only"]
            with redirect_stdout(io.StringIO()) as preview:
                self.assertEqual(main(research_args), 0)
            self.assertIn("claude:plan → gemini:research → claude:review", preview.getvalue())
            self.assertNotIn("Codex", preview.getvalue())
            self.assertFalse((root / "runs").exists())

            outputs = ["PUBLIC_RESEARCH_QUERY: Find public sources", research_fixture(), "APPROVE\nReviewed"]
            with (
                patch("sleepycrew.cli.require_research_auth"),
                patch("sleepycrew.cli.shutil.which", return_value=None) as which,
                patch("sleepycrew.cli.run_command", side_effect=outputs) as run_command,
                patch("sleepycrew.cli.read_live_weekly") as quota,
                redirect_stdout(io.StringIO()),
            ):
                which.side_effect = lambda name: "/stub/claude" if name == "claude" else None
                self.assertEqual(main(research_args + ["--execute"]), 0)
                self.assertEqual(
                    [call.args[0][0] for call in run_command.call_args_list], ["claude", "gemini", "claude"]
                )
                quota.assert_not_called()
                self.assertTrue(all(call.args[0] not in ("codex", "git") for call in which.call_args_list))

            run = next(p for p in (root / "runs").iterdir() if p.is_dir())
            self.assertEqual(load_manifest(run)["workflow"], "research-only")
            with redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(main(run_args), 0)
            self.assertIn("  [personal] Research a topic", stdout.getvalue())
            with redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(main(research_args), 0)
            self.assertNotIn("  [personal] Research a topic", stdout.getvalue())

            resume_args = common + ["resume", run.name]
            with redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(main(resume_args), 0)
                self.assertIn("workflow research-only", stdout.getvalue())
            with patch("sleepycrew.cli.run_live") as live, redirect_stderr(io.StringIO()) as stderr:
                self.assertNotEqual(main(resume_args + ["--workflow", "full", "--execute"]), 0)
                self.assertIn("Cannot resume research-only run with --workflow full", stderr.getvalue())
                live.assert_not_called()


class QueueCLITests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.runs = self.root / "runs"
        self.queue = self.runs / "queue.json"
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.log = self.root / "calls"
        self.env = {
            **os.environ,
            "PATH": str(self.bin) + os.pathsep + os.environ["PATH"],
            "GEMINI_API_KEY": "test-only-no-network",
            "CREW_STUB_ROOT": str(self.root),
        }
        self.executable(
            "miner",
            r"""case "$1" in
  status) printf '%s\n' '{"agents":[{"name":"codex","installed":true,"left_percent":90}]}' ;;
  *) printf '%s\n' '[{"text":"Mined idea","mentions":5}]' ;;
esac
""",
        )
        self.executable("caffeinate", "exit 0\n")
        self.executable(
            "claude",
            r"""prompt=$(cat)
case "$prompt" in
  *"supervising reviewer"*)
    printf 'review\n' >> "$CREW_STUB_ROOT/calls"
    cat "$CREW_STUB_ROOT/verdict"
    ;;
  *)
    printf 'plan\n' >> "$CREW_STUB_ROOT/calls"
    printf 'PUBLIC_RESEARCH_QUERY: Find public examples\n'
    ;;
esac
""",
        )
        self.executable(
            "gemini",
            r"""cat >/dev/null
printf 'research\n' >> "$CREW_STUB_ROOT/calls"
if [ -f "$CREW_STUB_ROOT/pause" ]; then
  printf 'Simulated interruption\n' >&2
  exit 1
fi
cat <<'BRIEF'
"""
            + research_fixture()
            + r"""BRIEF
""",
        )
        self.executable(
            "codex",
            r"""cat >/dev/null
printf 'implement\n' >> "$CREW_STUB_ROOT/calls"
printf 'Artifact\n' > result.md
printf 'Created result.md.\n'
""",
        )
        (self.root / "verdict").write_text("APPROVE\n")
        policy = self.root / "policy.toml"
        policy.write_text("")
        self.config = self.root / "config.json"
        self.config.write_text(
            json.dumps(
                {
                    "miner": str(self.bin / "miner"),
                    "runs": str(self.runs),
                    "policy": str(policy),
                    "projects": {"alpha": None, "beta": None},
                }
            )
        )

    def executable(self, name, body):
        path = self.bin / name
        path.write_text("#!/bin/sh\nset -eu\n" + body)
        path.chmod(0o755)

    def cli(self, *args, code=0):
        result = subprocess.run(
            [sys.executable, "-m", "sleepycrew", "--config", str(self.config), *args],
            cwd=Path(__file__).resolve().parents[1],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result.stdout, result.stderr

    def add(self, project, title):
        key = Candidate(project, title).key
        self.assertIn(key, self.cli("queue", "add", "--project", project, title)[0])
        return key

    def saved_runs(self):
        return [path for path in self.runs.iterdir() if (path / "manifest.json").is_file()]

    def test_persistence_order_project_scope_and_read_only_preview(self):
        self.cli("queue", "list")
        self.cli("run", "--queue")
        self.assertFalse(self.runs.exists())

        beta = self.add("beta", "Write example")
        alpha = self.add("alpha", "Write example")
        before_duplicate = self.queue.read_bytes()
        self.assertEqual(self.add("alpha", "Write   example"), alpha)
        self.assertEqual(self.queue.read_bytes(), before_duplicate)
        third = self.add("alpha", "Another task")
        before = self.queue.read_bytes()
        listing, _ = self.cli("queue", "list")
        self.assertEqual([line.split()[0] for line in listing.splitlines()], [beta, alpha, third])
        preview, _ = self.cli("run", "--queue", "--project", "alpha", "--max-tasks", "1")
        self.assertIn(alpha, preview)
        self.assertNotIn(beta, preview)
        self.assertNotIn(third, preview)
        self.assertFalse(self.log.exists())
        self.assertEqual(self.saved_runs(), [])
        self.assertEqual(self.queue.read_bytes(), before)
        self.assertIn("Mined idea", self.cli("ideas", "--project", "beta")[0])
        manual, _ = self.cli("run", "--project", "alpha", "--task", "Manual task")
        self.assertIn("Manual task", manual)
        self.assertNotIn(alpha, manual)

        self.cli("queue", "remove", "--project", "beta", alpha, code=1)
        self.cli("queue", "remove", "--project", "alpha", alpha)
        self.assertEqual(
            [line.split()[0] for line in self.cli("queue", "list")[0].splitlines()], [beta, third]
        )
        self.cli("queue", "add", "Missing project", code=2)
        self.cli("queue", "remove", beta, code=2)
        self.cli("run", "--queue", "--repeat", code=1)

    def test_resume_and_skip_terminal_tasks_with_scoped_limit(self):
        first = self.add("alpha", "First")
        second = self.add("alpha", "Second")
        other = self.add("beta", "Other")
        pause = self.root / "pause"
        pause.touch()
        run_args = ("run", "--queue", "--project", "alpha", "--max-tasks", "1", "--execute")
        self.cli(*run_args, code=2)
        (run,) = self.saved_runs()
        (task,) = load_manifest(run)["tasks"]
        self.assertEqual((task["key"], task["status"]), (first, "paused"))
        self.assertEqual(self.log.read_text().splitlines(), ["plan", "research"])
        self.assertIn("paused", self.cli("queue", "list", "--project", "alpha")[0])
        pause.unlink()
        self.cli(*run_args)
        self.assertEqual(self.saved_runs(), [run])
        self.assertEqual(load_manifest(run)["tasks"][0]["status"], "complete")
        self.assertEqual(
            self.log.read_text().splitlines(), ["plan", "research", "research", "implement", "review"]
        )

        (self.root / "verdict").write_text("CHANGES_REQUIRED\n")
        self.cli(*run_args)
        listing, _ = self.cli("queue", "list")
        self.assertIn(f"{first}  [alpha] complete", listing)
        self.assertIn(f"{second}  [alpha] needs_review", listing)
        self.assertIn(f"{other}  [beta] pending", listing)
        self.assertEqual(len(self.saved_runs()), 2)
        calls = self.log.read_bytes()
        self.assertIn("No eligible queued tasks", self.cli(*run_args)[0])
        self.assertEqual(self.log.read_bytes(), calls)

        manifest = (run / "manifest.json").read_bytes()
        self.cli("queue", "remove", "--project", "alpha", first)
        self.assertEqual((run / "manifest.json").read_bytes(), manifest)
        self.assertEqual(self.add("alpha", "First"), first)
        self.cli(*run_args)
        self.assertEqual(self.log.read_bytes(), calls)

    def test_removed_paused_task_cannot_resume_until_reapproved(self):
        task = self.add("alpha", "Pause then remove")
        pause = self.root / "pause"
        pause.touch()
        self.cli("run", "--queue", "--execute", code=2)
        (run,) = self.saved_runs()
        self.cli("queue", "remove", "--project", "alpha", task)
        self.assertIn("No eligible queued tasks", self.cli("run", "--queue", "--execute")[0])
        self.assertIn("removed from the queue", self.cli("resume", run.name, "--execute", code=1)[1])
        self.assertEqual(self.log.read_text().splitlines(), ["plan", "research"])
        self.assertEqual(load_manifest(run)["tasks"][0]["status"], "paused")
        pause.unlink()
        self.assertEqual(self.add("alpha", "Pause then remove"), task)
        self.cli("resume", run.name, "--execute")
        self.assertEqual(self.saved_runs(), [run])
        self.assertEqual(load_manifest(run)["tasks"][0]["status"], "complete")
        self.assertEqual(
            self.log.read_text().splitlines(), ["plan", "research", "research", "implement", "review"]
        )

    def test_terminal_history_from_ordinary_run_suppresses_queue_execution(self):
        candidate = Candidate("alpha", "Previously reviewed")
        run = create_run(self.runs, [candidate])
        state = load_manifest(run)
        state["tasks"][0]["status"] = "needs_review"
        save(run, state)
        self.add(candidate.project, candidate.text)
        self.cli("run", "--queue", "--execute")
        self.assertEqual(self.saved_runs(), [run])
        self.assertFalse(self.log.exists())
        self.assertIn(
            candidate.key,
            self.cli("run", "--project", candidate.project, "--task", candidate.text, "--repeat")[0],
        )

    def test_resume_after_snapshot_setup_was_interrupted(self):
        candidate = Candidate("alpha", "Interrupted snapshot")
        self.add(candidate.project, candidate.text)
        run = create_run(self.runs, [candidate], queued=True)
        state = load_manifest(run)
        (task,) = state["tasks"]
        task["status"] = "running"
        task["stages"]["plan"]["status"] = "complete"
        task["stages"]["research"]["status"] = "complete"
        task["stages"]["implement"]["status"] = "running"
        save(run, state)
        directory = run / candidate.key
        (directory / "PLAN.md").write_text("PUBLIC_RESEARCH_QUERY: Find public examples\n")
        (directory / "RESEARCH.md").write_text("Saved public citations.\n")
        partial = directory / "workspace.preparing"
        partial.mkdir()
        (partial / "partial.txt").write_text("Partial snapshot\n")

        self.cli("run", "--queue", "--execute")
        self.assertEqual(self.saved_runs(), [run])
        self.assertEqual(load_manifest(run)["tasks"][0]["status"], "complete")
        self.assertEqual(self.log.read_text().splitlines(), ["implement", "review"])
        (archived,) = directory.glob("workspace.preparing.interrupted-*")
        self.assertTrue((archived / "partial.txt").is_file())

    def test_malformed_queue_is_never_overwritten_or_dispatched(self):
        self.runs.mkdir()
        bad_record = {"project": "alpha", "text": "Mismatched ID", "key": "0" * 16}
        for bad_queue in (
            b"{",
            b'{"schema":2,"tasks":[]}',
            b'{"schema":1,"tasks":[null]}',
            json.dumps({"schema": 1, "tasks": [bad_record]}).encode(),
        ):
            with self.subTest(queue=bad_queue):
                self.queue.write_bytes(bad_queue)
                self.cli("queue", "add", "--project", "alpha", "Still approved", code=1)
                self.cli("run", "--queue", "--execute", code=1)
                self.assertEqual(self.queue.read_bytes(), bad_queue)
        self.assertEqual(self.saved_runs(), [])
        self.assertFalse(self.log.exists())

    def test_live_lock_blocks_dispatch_and_edits_but_allows_preview(self):
        key = self.add("alpha", "Locked")
        before = self.queue.read_bytes()
        with (self.runs / ".active.lock").open("a+") as active:
            fcntl.flock(active, fcntl.LOCK_EX)
            self.assertIn(key, self.cli("run", "--queue")[0])
            _, error = self.cli("run", "--queue", "--execute", code=1)
            self.assertIn("in progress", error)
            self.cli("queue", "remove", "--project", "alpha", key, code=1)
        self.assertEqual(self.queue.read_bytes(), before)
        self.assertEqual(self.saved_runs(), [])
        self.assertFalse(self.log.exists())


if __name__ == "__main__":
    unittest.main()
