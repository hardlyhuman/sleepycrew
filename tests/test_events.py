import io
import json
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from sleepycrew.cli import main
from sleepycrew.core import STAGES, Candidate
from sleepycrew.events import RunEvents, read_events, replay_report
from sleepycrew.workflow import RunPersistenceError, create_run, execute_run, load_manifest


class RunEventTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.run = create_run(self.root / "runs", [Candidate("personal", "Write a résumé")])
        self.log = self.run / "events.jsonl"
        self.config = self.root / "config.json"
        self.config.write_text(
            json.dumps({"miner": "missing-miner", "runs": "runs", "projects": {"personal": None}})
        )

    def execute_plan(self, runner):
        return execute_run(self.run, lambda _: None, runner, time.monotonic() + 30, stages=STAGES[:1])

    def test_replay_cli_from_log_only(self):
        self.execute_plan(lambda *_: "PUBLIC_RESEARCH_QUERY: Public examples")
        args = ["--config", str(self.config), "report"]
        before = io.StringIO()
        with redirect_stdout(before):
            self.assertEqual(main(args), 0)
        self.assertIn("claude / plan: complete", before.getvalue())
        self.assertNotIn("Stage history", before.getvalue())

        (self.run / "REPORT.md").unlink()
        (self.run / "manifest.json").unlink()
        task_directory = next(p for p in self.run.iterdir() if p.is_dir())
        (task_directory / "PLAN.md").unlink()
        (task_directory / "CHANGES.patch").write_text("Unrecorded file")
        captures = []
        with (
            patch("sleepycrew.cli.run_command", side_effect=AssertionError("Provider call")),
            patch("sleepycrew.workflow.now", side_effect=AssertionError("Clock read")),
        ):
            for selector in ([], [self.run.name]):
                output, errors = io.StringIO(), io.StringIO()
                with redirect_stdout(output), redirect_stderr(errors):
                    self.assertEqual(main(args + selector + ["--replay"]), 0)
                self.assertEqual(errors.getvalue(), "")
                captures.append(output.getvalue().encode("utf-8"))
        self.assertEqual(*captures)
        self.assertIn(b"Stage history", captures[0])
        self.assertNotIn(b"Local patch", captures[0])

    def test_incomplete_final_records_keep_valid_prefix(self):
        prefix = self.log.read_bytes()
        report, _ = replay_report(self.run)
        for partial in (b'{"schema":', b'{"text":"\xc3', b'{"schema":1}'):
            with self.subTest(partial=partial):
                self.log.write_bytes(prefix + partial)
                replayed, warnings = replay_report(self.run)
                self.assertEqual(replayed, report)
                self.assertEqual(warnings, ["Ignored incomplete final record in events.jsonl (line 2)."])
                self.assertEqual(self.log.read_bytes(), prefix + partial)
        errors = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(errors):
            self.assertEqual(main(["--config", str(self.config), "report", "--replay"]), 0)
        self.assertIn("Ignored incomplete final record", errors.getvalue())

    def test_invalid_interior_records_fail_explicitly(self):
        self.execute_plan(lambda *_: "PUBLIC_RESEARCH_QUERY: Public examples")
        lines = self.log.read_bytes().splitlines(keepends=True)
        out_of_order = json.loads(lines[1])
        out_of_order["seq"] = 9
        invalid_outcome = json.loads(lines[1])
        del invalid_outcome["outcome"]["stages"]["plan"]
        for bad in (
            b"{not json}\n",
            b"\xc3\n",
            json.dumps(out_of_order).encode() + b"\n",
            json.dumps(invalid_outcome).encode() + b"\n",
        ):
            with self.subTest(bad=bad):
                self.log.write_bytes(lines[0] + bad + b"".join(lines[2:]))
                with self.assertRaisesRegex(ValueError, r"Invalid run event in events.jsonl \(line 2\)"):
                    replay_report(self.run)

    def test_resume_after_torn_event_uses_manifest_and_keeps_original_bytes(self):
        append = RunEvents.append

        def tear_on_completion(events, timestamp, transition, **data):
            if transition == "completed":
                with events.path.open("ab") as file:
                    file.write(b'{"reason":"\xc3')
                raise OSError("simulated interrupted write")
            append(events, timestamp, transition, **data)

        with patch.object(RunEvents, "append", tear_on_completion):
            with self.assertRaises(RunPersistenceError):
                self.execute_plan(lambda *_: "PUBLIC_RESEARCH_QUERY: Public examples")
        self.assertEqual(load_manifest(self.run)["tasks"][0]["stages"]["plan"]["status"], "complete")
        before, warnings = replay_report(self.run)
        self.assertIn("claude / plan: running", before)
        self.assertEqual(len(warnings), 1)
        original = self.log.read_bytes()

        self.assertTrue(self.execute_plan(lambda *_: self.fail("Manifest already completed planning")))
        self.assertEqual(self.log.read_bytes(), original)
        self.assertTrue((self.run / "events.2.jsonl").is_file())
        records, _, _ = read_events(self.run)
        self.assertEqual(
            [e["transition"] for e in records], ["checkpoint", "started", "checkpoint", "finished"]
        )
        report, warnings = replay_report(self.run)
        self.assertIn("claude / plan: complete", report)
        self.assertTrue(any("manifest and event log diverged" in warning for warning in warnings))

    def test_resume_records_interruption_with_unknown_elapsed_time(self):
        class SimulatedCrash(BaseException):
            pass

        def crash(*_):
            raise SimulatedCrash

        with self.assertRaises(SimulatedCrash):
            self.execute_plan(crash)
        self.assertTrue(self.execute_plan(lambda *_: "PUBLIC_RESEARCH_QUERY: Public examples"))
        records, _, _ = read_events(self.run)
        self.assertEqual(
            [(e["transition"], e["attempt"]) for e in records if e["stage"] == "plan"],
            [("started", 1), ("interrupted", 1), ("started", 2), ("completed", 2)],
        )
        self.assertIsNone(next(e["elapsed_ms"] for e in records if e["transition"] == "interrupted"))

    def test_legacy_resume_starts_with_checkpoint(self):
        self.log.unlink()
        state = load_manifest(self.run)
        del state["event_seq"]
        (self.run / "manifest.json").write_text(json.dumps(state))
        with self.assertRaisesRegex(ValueError, "No complete run events to replay"):
            replay_report(self.run)
        self.assertTrue(self.execute_plan(lambda *_: "PUBLIC_RESEARCH_QUERY: Public examples"))
        records, _, _ = read_events(self.run)
        self.assertEqual(records[0]["reason"], "legacy_history")
        self.assertIn("Earlier attempts are unavailable", replay_report(self.run)[1][0])
