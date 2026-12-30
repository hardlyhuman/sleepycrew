import io
import json
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from research_fixtures import research_fixture

from sleepycrew.cli import main
from sleepycrew.core import Candidate
from sleepycrew.process import ProcessFailure
from sleepycrew.workflow import create_run, execute_run, load_manifest


class TaskMetadataCLITests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.config_path = self.root / "config.json"
        self.metadata_path = self.root / "tasks.json"
        self.config = {"miner": "miner", "runs": "runs", "projects": {"example": None}}
        self.items = [{"text": f"Idea {i}", "mentions": 30 - i} for i in range(22)]
        self.child = Candidate("example", self.items[0]["text"]).key
        self.root_task = Candidate("example", self.items[-1]["text"]).key

    def write_metadata(self, entries):
        self.config["task_metadata"] = {"example": "tasks.json"}
        self.metadata_path.write_text(json.dumps({"version": 1, "tasks": entries}))

    def invoke(self, *args):
        self.config_path.write_text(json.dumps(self.config))
        output, error = io.StringIO(), io.StringIO()

        def fake_miner(command, *_):
            return json.dumps(self.items[: int(command[-1])])

        with (
            patch("sleepycrew.cli.run_command", side_effect=fake_miner),
            redirect_stdout(output),
            redirect_stderr(error),
        ):
            result = main(["--config", str(self.config_path), *args])
        return result, output.getvalue(), error.getvalue()

    def test_migrate_and_revert_with_prerequisite_beyond_default_discovery_limit(self):
        code, output, _ = self.invoke("ideas", "--all")
        self.assertEqual(code, 0)
        self.assertIn(self.root_task, output)

        self.write_metadata(
            {self.child: {"priority": 80, "depends_on": [self.root_task]}, self.root_task: {"priority": 1}}
        )
        command = ("run", "--project", "example", "--dry-run")
        code, output, _ = self.invoke(*command)
        self.assertEqual(code, 0)
        self.assertLess(output.index(self.root_task), output.index(self.child))
        self.assertIn(f"priority 80 · depends on {self.root_task}", output)

        code, output, _ = self.invoke(*command, "--idea", self.child, "--max-tasks", "1")
        self.assertEqual(code, 0)
        self.assertIn(self.root_task, output)
        self.assertNotIn(f"{self.child}  [example]", output)
        self.assertFalse((self.root / "runs").exists())

        self.config.pop("task_metadata")
        self.items.insert(0, {"text": "Idea   0", "mentions": 0})
        code, output, _ = self.invoke(*command)
        self.assertEqual(code, 0)
        self.assertEqual(output.count(f"{self.child}  [example]"), 1)
        self.assertIn("[example] Idea 1\n", output)
        self.assertNotIn(self.root_task, output)

    def test_invalid_graph_stops_live_and_manual_runs_before_auth_or_run_creation(self):
        missing = "deadbeefdeadbeef"
        cases = [
            (
                {self.child: {"depends_on": [self.root_task]}, self.root_task: {"depends_on": [self.child]}},
                f"{self.child} -> {self.root_task} -> {self.child}",
            ),
            ({self.root_task: {"depends_on": [missing]}}, f"{self.root_task}: unknown dependency {missing}"),
            ({self.root_task: {"depends_on": [self.root_task]}}, f"{self.root_task} depends on itself"),
            ({self.root_task: {"priority": True}}, "priority must be an integer"),
            ({self.child: {"depends_on": [self.root_task, self.root_task]}}, "duplicate dependency"),
            ({missing: {"priority": 5}}, "Unknown idea ID"),
        ]
        with patch("sleepycrew.cli.require_research_auth") as auth, patch("sleepycrew.cli.run_live") as live:
            for entries, message in cases:
                with self.subTest(message=message):
                    self.write_metadata(entries)
                    code, _, error = self.invoke(
                        "run",
                        "--execute",
                        "--project",
                        "example",
                        "--max-tasks",
                        "1",
                        "--task",
                        "An unrelated manual task",
                    )
                    self.assertEqual(code, 1)
                    self.assertIn(message, error)
            self.metadata_path.write_text(
                '{"version":1,"tasks":{"%s":{},"%s":{}}}' % (self.child, self.child)
            )
            code, _, error = self.invoke("run", "--execute", "--idea", self.child)
            self.assertEqual(code, 1)
            self.assertIn(f"Duplicate JSON key '{self.child}'", error)
            auth.assert_not_called()
            live.assert_not_called()
        self.assertFalse((self.root / "runs").exists())

    def test_review_history_requires_completion_and_is_snapshotted_at_selection(self):
        self.write_metadata({self.child: {"depends_on": [self.root_task]}})
        run = create_run(self.root / "runs", [Candidate("example", self.items[-1]["text"])])
        manifest = run / "manifest.json"
        state = load_manifest(run)
        state["tasks"][0]["status"] = "needs_review"
        manifest.write_text(json.dumps(state))
        command = ("run", "--idea", self.child, "--max-tasks", "1")
        code, output, _ = self.invoke(*command)
        self.assertEqual(code, 0)
        self.assertIn("No eligible ideas", output)
        code, output, _ = self.invoke(*command, "--repeat")
        self.assertEqual(code, 0)
        self.assertIn(self.root_task, output)

        state["tasks"][0]["status"] = "complete"
        content = json.dumps(state)
        manifest.write_text(content)
        with (
            patch("sleepycrew.cli.require_research_auth"),
            patch("sleepycrew.cli.run_live", return_value=0) as live,
        ):
            code, _, _ = self.invoke(*command, "--execute")
        self.assertEqual(code, 0)
        new_run = live.call_args.args[1]
        saved = load_manifest(new_run)["tasks"]
        self.assertEqual([(t["key"], t["depends_on"]) for t in saved], [(self.child, [])])
        self.assertEqual(manifest.read_text(), content)


def approve(stage, prompt, cwd, timeout):
    return {
        "plan": "PUBLIC_RESEARCH_QUERY: public topic",
        "review": "APPROVE",
        "research": research_fixture(),
    }.get(stage.name, "Done")


class DependencyWorkflowTests(unittest.TestCase):
    def test_parallel_worker_waits_for_both_prerequisite_approvals(self):
        first = Candidate("example", "First root", priority=2)
        second = Candidate("example", "Second root", priority=1)
        child = Candidate("example", "Dependent", priority=100, depends_on=(first.key, second.key))
        barrier = threading.Barrier(2)
        with tempfile.TemporaryDirectory() as directory:
            run = create_run(Path(directory), [child, second, first])

            def runner(stage, prompt, cwd, timeout):
                if stage.name == "research" and cwd.parent.name in child.depends_on:
                    barrier.wait(timeout=3)
                if stage.name == "plan" and cwd.parent.name == child.key:
                    completed = {t["key"] for t in load_manifest(run)["tasks"] if t["status"] == "complete"}
                    self.assertEqual(completed, set(child.depends_on))
                return approve(stage, prompt, cwd, timeout)

            self.assertTrue(execute_run(run, lambda _: None, runner, time.monotonic() + 10, parallel_tasks=2))

    def test_pending_dependent_waits_through_failure_and_resume(self):
        prerequisite = Candidate("example", "Root")
        child = Candidate("example", "Dependent", depends_on=(prerequisite.key,))
        for outcome in ("failure", "CHANGES_REQUIRED", "BLOCKED"):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as directory:
                run = create_run(Path(directory), [child, prerequisite])

                def runner(stage, prompt, cwd, timeout, outcome=outcome):
                    if stage.name == "review":
                        if outcome == "failure":
                            raise ProcessFailure("Review paused")
                        return outcome
                    return approve(stage, prompt, cwd, timeout)

                self.assertFalse(
                    execute_run(run, lambda _: None, runner, time.monotonic() + 10, parallel_tasks=2)
                )
                saved = load_manifest(run)["tasks"]
                self.assertEqual(saved[0]["stages"]["plan"]["status"], "pending")
                self.assertEqual(saved[1]["status"], "paused" if outcome == "failure" else "needs_review")
                self.assertEqual(
                    execute_run(run, lambda _: None, approve, time.monotonic() + 10), outcome == "failure"
                )

    def test_legacy_manifest_resumes_without_metadata_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            run = create_run(Path(directory), [Candidate("example", "Legacy idea")])
            state = load_manifest(run)
            task = state["tasks"][0]
            del task["priority"], task["depends_on"]
            task["status"] = "paused"
            task["stages"]["plan"]["status"] = "complete"
            (run / "manifest.json").write_text(json.dumps(state))
            (run / task["key"] / "PLAN.md").write_text("PUBLIC_RESEARCH_QUERY: public topic\n")
            calls = []

            def runner(stage, prompt, cwd, timeout):
                calls.append(stage.name)
                return approve(stage, prompt, cwd, timeout)

            self.assertTrue(execute_run(run, lambda _: None, runner, time.monotonic() + 10))
            self.assertEqual(calls, ["research", "implement", "review"])
            self.assertNotIn("depends_on", load_manifest(run)["tasks"][0])

    def test_create_run_validates_before_making_directory(self):
        first = Candidate("example", "First")
        second = Candidate("example", "Second", depends_on=(first.key,))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "runs"
            with self.assertRaisesRegex(ValueError, "Dependency cycle"):
                create_run(root, [replace(first, depends_on=(second.key,)), second])
            self.assertFalse(root.exists())
