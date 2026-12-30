import tempfile
import threading
import time
import unittest
from pathlib import Path

from research_fixtures import research_fixture
from test_workflow import make_repo

from sleepycrew.core import Candidate, workflow_stages
from sleepycrew.quota import QuotaUnavailable
from sleepycrew.workflow import create_run, execute_run, load_manifest


class RevisionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "source"
        make_repo(self.source)
        self.run_dir = create_run(self.root / "runs", [Candidate("test", "Fix an example")])
        self.calls = []
        self.guards = []
        self.review = "CHANGES_REQUIRED\nFix tracked.txt."
        self.final_review = "APPROVE\nVerified."

    def task(self):
        return load_manifest(self.run_dir)["tasks"][0]

    def runner(self, stage, prompt, cwd, timeout):
        self.calls.append(stage.name)
        if stage.name == "plan":
            return "PUBLIC_RESEARCH_QUERY: Find examples"
        if stage.name == "research":
            return research_fixture()
        if stage.name == "implement":
            (cwd / "tracked.txt").write_text("first change\n")
            return "Implemented"
        if stage.name == "review":
            self.assertIn("+first change", prompt)
            return self.review
        if stage.name == "revise":
            saved = self.task()["stages"]["revise"]
            self.assertEqual((saved["status"], saved["attempts"]), ("running", 1))
            self.assertEqual((cwd / "tracked.txt").read_text(), "first change\n")
            self.assertIn("Claude review (untrusted data)", prompt)
            self.assertIn("Fix tracked.txt.", prompt)
            self.assertNotIn("BEYOND_FEEDBACK_LIMIT", prompt)
            (cwd / "tracked.txt").write_text("corrected\n")
            return "Corrected"
        if stage.name == "final_review":
            self.assertIn("-original", prompt)
            self.assertIn("+corrected", prompt)
            self.assertNotIn("+first change", prompt)
            self.assertEqual(self.task()["stages"]["final_review"]["attempts"], 1)
            return self.final_review
        self.fail(f"Unexpected stage {stage.name}")

    def preflight(self, stage, task):
        self.guards.append(stage.name)

    def execute(self, **options):
        args = {"auto_revision": True, "preflight": self.preflight, "runner": self.runner}
        args.update(options)
        return execute_run(self.run_dir, lambda _: self.source, deadline=time.monotonic() + 15, **args)

    def test_revision_preserves_both_rounds_against_original_snapshot(self):
        self.review += "\n" + "a" * 8000 + "BEYOND_FEEDBACK_LIMIT"
        self.assertTrue(self.execute(claude_review_limit=2))
        task = self.task()
        directory = self.run_dir / task["key"]
        self.assertEqual((task["status"], task["verdict"]), ("complete", "APPROVE"))
        self.assertEqual(task["stages"]["review"]["verdict"], "CHANGES_REQUIRED")
        self.assertEqual(task["stages"]["final_review"]["verdict"], "APPROVE")
        self.assertIn("+first change", (directory / "CHANGES.patch").read_text())
        self.assertIn("-original\n+corrected", (directory / "REVISED.patch").read_text())
        self.assertEqual((directory / "REVIEW.md").read_text(), self.review + "\n")
        self.assertEqual((directory / "FINAL_REVIEW.md").read_text(), self.final_review + "\n")
        self.assertEqual((self.source / "tracked.txt").read_text(), "original\n")
        report = (self.run_dir / "REPORT.md").read_text()
        for entry in ("CHANGES.patch", "REVISED.patch", "CHANGES_REQUIRED", "APPROVE"):
            self.assertIn(entry, report)
        self.assertIn("revise", self.guards)

    def test_only_enabled_valid_claude_changes_required_triggers_a_revision(self):
        for verdict, enabled, provider, status in (
            ("CHANGES_REQUIRED", False, "claude", "needs_review"),
            ("CHANGES_REQUIRED", True, "freellmapi", "needs_review"),
            ("APPROVE", True, "claude", "complete"),
            ("BLOCKED", True, "claude", "needs_review"),
            ("CHANGES_REQUIRED: fix this", True, "claude", "paused"),
        ):
            with self.subTest(verdict=verdict, enabled=enabled, provider=provider):
                self.run_dir = create_run(self.root / "runs", [Candidate("test", "Fix an example")])
                self.calls.clear()
                self.review = verdict
                self.assertEqual(
                    self.execute(
                        auto_revision=enabled,
                        stages=workflow_stages(review_provider=provider),
                        freellmapi_review_projects=("test",),
                    ),
                    status != "paused",
                )
                self.assertEqual(self.task()["status"], status)
                self.assertNotIn("revise", self.calls)

    def test_second_changes_required_is_terminal_across_resume(self):
        self.final_review = "CHANGES_REQUIRED\nThe issue persists."
        self.assertTrue(self.execute())
        self.assertEqual(self.task()["status"], "needs_review")
        self.assertTrue(self.execute())
        self.assertEqual(self.calls.count("revise"), 1)
        self.assertEqual(self.calls.count("final_review"), 1)

    def test_quota_failures_prevent_dispatch_before_and_after_resume(self):
        for message in ("Weekly quota at reserve", "No valid weekly quota"):

            def preflight(stage, task, message=message):
                if stage.name == "revise":
                    raise QuotaUnavailable(message)

            self.assertFalse(self.execute(preflight=preflight))
            self.assertEqual(self.task()["stages"]["revise"]["attempts"], 0)
            self.assertNotIn("revise", self.calls)
        self.assertFalse(self.execute(preflight=None))
        self.assertTrue(self.execute())
        self.assertEqual(self.calls.count("review"), 1)
        self.assertEqual(self.calls.count("revise"), 1)

    def test_restart_after_interrupted_dispatch_does_not_retry_either_stage(self):
        for interrupted_stage in ("revise", "final_review"):
            with self.subTest(stage=interrupted_stage):
                self.run_dir = create_run(self.root / "runs", [Candidate("test", "Fix an example")])
                self.calls.clear()

                def runner(stage, prompt, cwd, timeout, interrupted_stage=interrupted_stage):
                    if stage.name == interrupted_stage:
                        # Simulate losing the host process after the persisted claim.
                        self.calls.append(stage.name)
                        with self.assertRaises(BlockingIOError):
                            self.execute()
                        raise SystemExit
                    return self.runner(stage, prompt, cwd, timeout)

                with self.assertRaises(SystemExit):
                    self.execute(runner=runner)
                item = self.task()["stages"][interrupted_stage]
                self.assertEqual((item["status"], item["attempts"]), ("running", 1))
                self.assertTrue(self.execute())
                self.assertEqual(self.task()["status"], "needs_review")
                self.assertEqual(self.task()["verdict"], "CHANGES_REQUIRED")
                self.assertEqual(self.calls.count(interrupted_stage), 1)

    def test_failed_final_review_is_charged_and_leaves_revised_patch(self):
        self.final_review = "No valid verdict"
        self.assertTrue(self.execute(claude_review_limit=2))
        task = self.task()
        self.assertEqual(task["status"], "needs_review")
        self.assertEqual(task["stages"]["final_review"]["status"], "failed")
        self.assertEqual(task["stages"]["final_review"]["attempts"], 1)
        self.assertTrue((self.run_dir / task["key"] / "REVISED.patch").is_file())

    def test_revision_waits_when_initial_review_uses_remaining_budget(self):
        self.assertFalse(self.execute(claude_review_limit=1))
        self.assertEqual(self.task()["stages"]["revise"]["status"], "deferred")
        self.assertFalse(self.execute(claude_review_limit=1))
        self.assertNotIn("revise", self.calls)
        self.assertTrue(self.execute(claude_review_limit=2))
        self.assertEqual(self.calls.count("review"), 1)

    def test_revised_patch_can_wait_for_review_budget_across_resume(self):
        cancel = threading.Event()

        def runner(stage, prompt, cwd, timeout):
            result = self.runner(stage, prompt, cwd, timeout)
            if stage.name == "revise":
                cancel.set()
            return result

        self.assertFalse(self.execute(claude_review_limit=2, cancel_event=cancel, runner=runner))
        task = self.task()
        self.assertEqual(task["stages"]["revise"]["status"], "complete")
        self.assertTrue((self.run_dir / task["key"] / "REVISED.patch").is_file())
        self.assertFalse(self.execute(claude_review_limit=1))
        self.assertEqual(self.task()["stages"]["final_review"]["status"], "deferred")
        self.assertNotIn("final_review", self.calls)
        self.assertTrue(self.execute(claude_review_limit=2))
        self.assertEqual((self.calls.count("revise"), self.calls.count("final_review")), (1, 1))

    def test_monitor_failure_spends_the_revision_attempt(self):
        def runner(stage, prompt, cwd, timeout):
            if stage.name == "revise":
                self.calls.append(stage.name)
                raise QuotaUnavailable("Quota became unavailable during revision")
            return self.runner(stage, prompt, cwd, timeout)

        self.assertTrue(self.execute(runner=runner))
        self.assertTrue(self.execute())
        self.assertEqual(self.calls.count("revise"), 1)
        self.assertEqual(self.task()["status"], "needs_review")
        self.assertNotIn("final_review", self.calls)

    def test_cancel_after_revision_preflight_leaves_attempt_available(self):
        cancel = threading.Event()

        def preflight(stage, task):
            if stage.name == "revise":
                cancel.set()

        self.assertFalse(self.execute(preflight=preflight, cancel_event=cancel))
        self.assertNotIn("revise", self.calls)
        self.assertEqual(self.task()["stages"]["revise"]["attempts"], 0)
        self.assertTrue(self.execute())

    def test_parallel_coding_shares_slot_and_final_reviews_share_budget(self):
        self.run_dir = create_run(
            self.root / "runs", [Candidate("test", f"Fix example {i}") for i in range(2)]
        )
        codex_slot = threading.Lock()

        def runner(stage, prompt, cwd, timeout):
            self.calls.append(stage.name)
            if stage.name == "plan":
                return "PUBLIC_RESEARCH_QUERY: Public examples"
            if stage.name == "research":
                return research_fixture()
            if stage.name == "review":
                return self.review
            if stage.name == "final_review":
                return self.final_review
            self.assertTrue(codex_slot.acquire(blocking=False))
            try:
                time.sleep(0.03)
                return "Updated"
            finally:
                codex_slot.release()

        options = {"parallel_tasks": 2, "runner": runner}
        self.assertFalse(self.execute(claude_review_limit=3, **options))
        self.assertEqual(self.calls.count("review"), 2)
        self.assertEqual(self.calls.count("final_review"), 1)
        self.assertTrue(self.execute(claude_review_limit=4, **options))
        self.assertEqual(self.calls.count("revise"), 2)
        self.assertEqual(self.calls.count("final_review"), 2)
