import tempfile
import threading
import time
import unittest
from pathlib import Path

from research_fixtures import research_fixture

from sleepycrew.core import Candidate, workflow_stages
from sleepycrew.events import read_events
from sleepycrew.process import ProcessFailure
from sleepycrew.quota import QuotaUnavailable, enforce_weekly
from sleepycrew.workflow import create_run, execute_run, load_manifest, save


class ParallelTests(unittest.TestCase):
    def test_two_research_lanes_overlap_but_implementation_serializes(self):
        with tempfile.TemporaryDirectory() as d:
            run = create_run(Path(d), [Candidate("personal", "Task A"), Candidate("personal", "Task B")])
            barrier = threading.Barrier(2)
            max_active = {"gemini": 0, "codex": 0}
            active = {"gemini": 0, "codex": 0}
            lock = threading.Lock()

            def runner(stage, prompt, cwd, timeout):
                if stage.name == "plan":
                    return "PUBLIC_RESEARCH_QUERY: Public examples"
                if stage.name == "review":
                    return "APPROVE\nDone"
                with lock:
                    active[stage.agent] += 1
                    max_active[stage.agent] = max(max_active[stage.agent], active[stage.agent])
                if stage.name == "research":
                    barrier.wait(timeout=3)
                    result = research_fixture()
                else:
                    time.sleep(0.05)
                    (cwd / "result.md").write_text("test")
                    result = "Implemented"
                with lock:
                    active[stage.agent] -= 1
                return result

            self.assertTrue(
                execute_run(
                    run, lambda _: None, runner, time.monotonic() + 15, parallel_tasks=4, gemini_workers=2
                )
            )
            self.assertEqual(max_active, {"gemini": 2, "codex": 1})
            self.assertTrue(all(t["status"] == "complete" for t in load_manifest(run)["tasks"]))
            events, warnings, _ = read_events(run)
            self.assertEqual(warnings, [])
            self.assertEqual([event["seq"] for event in events], list(range(1, len(events) + 1)))
            for task in load_manifest(run)["tasks"]:
                for stage in workflow_stages():
                    self.assertEqual(
                        [
                            event["transition"]
                            for event in events
                            if event["task_key"] == task["key"] and event["stage"] == stage.name
                        ],
                        ["started", "snapshot", "completed"]
                        if stage.name == "implement"
                        else ["started", "completed"],
                    )

    def test_quota_stop_blocks_following_coding_but_research_is_preserved(self):
        with tempfile.TemporaryDirectory() as d:
            run = create_run(Path(d), [Candidate("personal", "Task A"), Candidate("personal", "Task B")])
            state = load_manifest(run)
            for task in state["tasks"]:
                task["stages"]["implement"].update(
                    status="failed", started_at="2026-01-01T01:00:00Z", finished_at="2026-01-01T01:00:05Z"
                )
            save(run, state)
            calls = []

            def runner(stage, prompt, cwd, timeout):
                if stage.name == "plan":
                    return "PUBLIC_RESEARCH_QUERY: public topic"
                if stage.name == "research":
                    return research_fixture()
                calls.append(stage.name)
                raise QuotaUnavailable("weekly quota unavailable")

            self.assertFalse(
                execute_run(
                    run, lambda _: None, runner, time.monotonic() + 15, parallel_tasks=3, gemini_workers=2
                )
            )
            self.assertEqual(calls, ["implement"])
            tasks = load_manifest(run)["tasks"]
            self.assertTrue(all(t["stages"]["research"]["status"] == "complete" for t in tasks))
            stages = [task["stages"]["implement"] for task in tasks]
            (attempted,) = (stage for stage in stages if stage["error"] == "weekly quota unavailable")
            (skipped,) = (stage for stage in stages if stage is not attempted)
            self.assertNotEqual(attempted["started_at"], "2026-01-01T01:00:00Z")
            self.assertNotIn("started_at", skipped)

    def test_quota_reserve_and_deadline_have_distinct_pause_reasons(self):
        with tempfile.TemporaryDirectory() as d:
            run = create_run(Path(d), [Candidate("personal", "Task")])

            def runner(*args):
                self.fail("A paused task must not launch an agent")

            stages = workflow_stages("codex")[:1]
            self.assertFalse(execute_run(run, lambda _: None, runner, time.monotonic() - 1, stages=stages))
            self.assertFalse(
                execute_run(
                    run,
                    lambda _: None,
                    runner,
                    time.monotonic() + 10,
                    preflight=lambda *_: enforce_weekly(60, 50, 10),
                    stages=stages,
                )
            )
            events, _, _ = read_events(run)
            self.assertEqual(
                [(e["transition"], e["attempt"], e["reason"]) for e in events if e["reason"]],
                [("paused", None, "deadline"), ("failed", 1, "quota_exhausted")],
            )

    def test_unavailable_codex_model_preserves_research_and_stops_coding(self):
        with tempfile.TemporaryDirectory() as d:
            run = create_run(Path(d), [Candidate("personal", "Task A"), Candidate("personal", "Task B")])
            calls = []

            def runner(stage, prompt, cwd, timeout):
                if stage.name == "plan":
                    return "PUBLIC_RESEARCH_QUERY: public topic"
                if stage.name == "research":
                    return research_fixture()
                calls.append(stage.name)
                raise ProcessFailure(
                    'codex exited 1: {"code":"model_not_found","subreason":"model_not_in_accessible_catalog"}'
                )

            self.assertFalse(
                execute_run(
                    run, lambda _: None, runner, time.monotonic() + 15, parallel_tasks=3, gemini_workers=2
                )
            )
            self.assertEqual(calls, ["implement"])
            tasks = load_manifest(run)["tasks"]
            self.assertTrue(all(t["stages"]["research"]["status"] == "complete" for t in tasks))
            self.assertTrue(any("model compatibility" in t["stages"]["implement"]["error"] for t in tasks))

    def test_codex_planning_uses_same_guard_and_review_cap_persists(self):
        with tempfile.TemporaryDirectory() as d:
            run = create_run(Path(d), [Candidate("personal", "Task A"), Candidate("personal", "Task B")])
            calls = []
            guarded = []

            def preflight(stage, task):
                if stage.agent == "codex":
                    guarded.append(stage.name)

            def runner(stage, prompt, cwd, timeout):
                calls.append((stage.agent, stage.name))
                if stage.name == "plan":
                    return "PUBLIC_RESEARCH_QUERY: public topic"
                if stage.name == "research":
                    return research_fixture()
                if stage.name == "implement":
                    (cwd / "work.txt").write_text("result")
                    return "Implementation"
                return "APPROVE\nReview"

            options = dict(
                parallel_tasks=3, gemini_workers=2, stages=workflow_stages("codex"), preflight=preflight
            )
            self.assertFalse(
                execute_run(
                    run, lambda _: None, runner, time.monotonic() + 15, claude_review_limit=1, **options
                )
            )
            self.assertEqual(guarded.count("plan"), 2)
            self.assertEqual(guarded.count("implement"), 2)
            self.assertEqual(calls.count(("claude", "review")), 1)
            tasks = load_manifest(run)["tasks"]
            self.assertTrue(all(t["stages"]["implement"]["status"] == "complete" for t in tasks))
            self.assertEqual(sorted(t["stages"]["review"]["status"] for t in tasks), ["complete", "deferred"])
            self.assertFalse(
                execute_run(
                    run, lambda _: None, runner, time.monotonic() + 15, claude_review_limit=1, **options
                )
            )
            self.assertTrue(
                execute_run(
                    run, lambda _: None, runner, time.monotonic() + 15, claude_review_limit=2, **options
                )
            )
            self.assertEqual(calls.count(("claude", "review")), 2)
            self.assertEqual(calls.count(("codex", "implement")), 2)
            events, _, _ = read_events(run)
            self.assertEqual(
                [(e["transition"], e["attempt"]) for e in events if e["reason"] == "review_budget"],
                [("deferred", None), ("deferred", None)],
            )

    def test_claude_provider_limit_defers_other_reviews(self):
        with tempfile.TemporaryDirectory() as d:
            run = create_run(Path(d), [Candidate("personal", "Task A"), Candidate("personal", "Task B")])
            calls = []

            def runner(stage, prompt, cwd, timeout):
                if stage.name == "plan":
                    return "PUBLIC_RESEARCH_QUERY: public topic"
                if stage.name == "research":
                    return research_fixture()
                if stage.name == "implement":
                    return "Implemented"
                calls.append(stage.name)
                raise ProcessFailure("Claude usage limit reached")

            self.assertFalse(
                execute_run(
                    run,
                    lambda _: None,
                    runner,
                    time.monotonic() + 15,
                    parallel_tasks=3,
                    stages=workflow_stages("codex"),
                    claude_review_limit=5,
                )
            )
            self.assertEqual(calls, ["review"])
            self.assertTrue(
                all(t["stages"]["implement"]["status"] == "complete" for t in load_manifest(run)["tasks"])
            )
            events, _, _ = read_events(run)
            self.assertEqual(
                [(e["transition"], e["attempt"], e["reason"]) for e in events if e["reason"]],
                [("failed", 1, "provider_limit"), ("deferred", None, "provider_limit")],
            )
