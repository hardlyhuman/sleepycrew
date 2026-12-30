import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from sleepycrew.benchmark import latency_summary, workload
from sleepycrew.cli import main


class BenchmarkTests(unittest.TestCase):
    def test_latency_uses_median_and_nearest_rank_p95(self):
        samples = [100_000_000, *(number * 1_000_000 for number in range(1, 20))]
        self.assertEqual(latency_summary(samples), {"samples": 20, "median_ms": 10.5, "p95_ms": 19.0})
        self.assertEqual(latency_summary([2_000_000]), {"samples": 1, "median_ms": 2.0, "p95_ms": 2.0})
        self.assertEqual(latency_summary([]), {"samples": 0, "median_ms": None, "p95_ms": None})

    def test_workload_keys_are_stable_and_seeded(self):
        tasks = workload(5, 42)
        self.assertEqual(tasks, workload(5, 42))
        self.assertEqual(len({task.key for task in tasks}), 5)
        self.assertNotEqual([task.key for task in tasks], [task.key for task in workload(5, 43)])

    def test_cli_reports_reconcile_across_scenarios_and_repetitions(self):
        with TemporaryDirectory() as directory:
            output = Path(directory) / "reports"
            args = [
                "benchmark",
                "--output-dir",
                str(output),
                "--tasks",
                "6",
                "--seed",
                "42",
                "--parallel-tasks",
                "3",
                "--gemini-workers",
                "1",
                "--repetitions",
                "2",
                "--cancel-after-tasks",
                "4",
                "--cancel-stage",
                "plan",
                "--plan-ms",
                "1",
                "--research-ms",
                "0",
                "--implement-ms",
                "0",
                "--review-ms",
                "0",
            ]
            with (
                patch("sleepycrew.cli.read_config", side_effect=AssertionError("Read live config")),
                patch("sleepycrew.snapshot.git", side_effect=AssertionError("Called Git")),
                patch("sleepycrew.cli.run_command", side_effect=AssertionError("Started a live provider")),
                redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(main(args), 0)
            self.assertEqual(
                sorted(path.name for path in output.iterdir()), ["benchmark.json", "benchmark.md"]
            )
            report = json.loads((output / "benchmark.json").read_text(encoding="utf-8"))
            markdown = (output / "benchmark.md").read_text(encoding="utf-8")

        params = report["parameters"]
        self.assertEqual(params["cancellation"], {"after_tasks": 4, "stage": "plan"})
        self.assertEqual(params["stage_delays_ms"], {"plan": 1, "research": 0, "implement": 0, "review": 0})
        self.assertEqual(params["seed"], 42)
        self.assertIn(f"| Workload SHA-256 | `{report['workload_sha256']}` |", markdown)
        self.assertIn(f"| Python | {report['runtime']['python']} |", markdown)
        self.assertEqual(
            [(t["scenario"], t["repetition"]) for t in report["trials"]],
            [
                (scenario, repeat)
                for repeat in (1, 2)
                for scenario in ("sequential", "parallel", "cancellation")
            ],
        )

        for trial in report["trials"]:
            scenario = trial["scenario"]
            with self.subTest(scenario=scenario, repetition=trial["repetition"]):
                counts = trial["task_counts"]
                self.assertEqual(sum(counts.values()), params["tasks"])
                self.assertEqual(
                    trial["completed_tasks_per_second"], counts["complete"] / trial["elapsed_seconds"]
                )
                self.assertEqual(trial["parallel_tasks"], 3 if scenario == "parallel" else 1)
                response = trial["cancellation_response_ms"]
                stages = trial["stage_latency"]
                if scenario == "cancellation":
                    self.assertEqual(counts, {"complete": 3, "needs_review": 1, "paused": 1, "pending": 1})
                    self.assertGreaterEqual(response, 0)
                    self.assertLessEqual(response, trial["elapsed_seconds"] * 1000)
                    self.assertEqual([stage["samples"] for stage in stages.values()], [5, 4, 4, 4])
                else:
                    self.assertEqual(counts, {"complete": 5, "needs_review": 1, "paused": 0, "pending": 0})
                    self.assertIsNone(response)
                    self.assertTrue(all(stage["samples"] == 6 for stage in stages.values()))

                self.assertIn(
                    f"| {scenario} | {trial['repetition']} | {trial['parallel_tasks']} | {trial['elapsed_seconds']} | "
                    f"{trial['completed_tasks_per_second']} | {counts['complete']} | {counts['needs_review']} | "
                    f"{counts['paused']} | {counts['pending']} | {response if response is not None else '—'} |",
                    markdown,
                )
                for name, metrics in stages.items():
                    self.assertIn(
                        f"| {scenario} | {trial['repetition']} | {name} | {metrics['samples']} | "
                        f"{metrics['median_ms']} | {metrics['p95_ms']} |",
                        markdown,
                    )

    def test_invalid_cancellation_trigger_does_not_create_output(self):
        with TemporaryDirectory() as directory, redirect_stderr(io.StringIO()) as stderr:
            output = Path(directory) / "reports"
            self.assertEqual(
                main(["benchmark", "--output-dir", str(output), "--tasks", "2", "--cancel-after-tasks", "2"]),
                1,
            )
            self.assertFalse(output.exists())
            self.assertIn("--cancel-after-tasks", stderr.getvalue())
