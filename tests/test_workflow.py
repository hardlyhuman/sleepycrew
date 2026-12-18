from pathlib import Path
import subprocess
import tempfile
import time
import unittest

from sleepycrew.core import Candidate
from sleepycrew.snapshot import prepare_snapshot, export_patch
from sleepycrew.workflow import create_run, execute_run, load_manifest, public_query
from sleepycrew.process import ProcessFailure

def git(cwd, *args):
    return subprocess.check_output(["git", "-C", str(cwd), *args], text=True).strip()

def make_repo(path):
    path.mkdir()
    git(path, "init")
    (path/"tracked.txt").write_text("original\n")
    git(path, "add", "tracked.txt")
    git(path, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false", "commit", "-m", "fixture")

class SnapshotTests(unittest.TestCase):
    def test_snapshot_uses_committed_content_and_patch_preserves_original(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root/"source"
            make_repo(source)
            (source/"tracked.txt").write_text("dirty source\n")
            workspace = root/"workspace"
            base = prepare_snapshot(source, workspace)
            self.assertEqual((workspace/"tracked.txt").read_text(), "original\n")
            (workspace/"tracked.txt").write_text("new version\n")
            (workspace/"new.txt").write_text("another file\n")
            patch, summary = export_patch(workspace, base["snapshot_commit"])
            self.assertIn("+new version", patch)
            self.assertIn("new.txt", summary)
            self.assertEqual((source/"tracked.txt").read_text(), "dirty source\n")

class WorkflowTests(unittest.TestCase):
    def test_research_requires_explicit_public_query(self):
        self.assertEqual(public_query("Plan\nPUBLIC_RESEARCH_QUERY: public citations\n"), "public citations")
        with self.assertRaises(ValueError):
            public_query("No explicit research query")

    def test_failure_resumes_at_failed_stage_and_uses_real_patch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root/"source"
            make_repo(source)
            run = create_run(root/"runs", [Candidate("sealed","Test an idea")])
            calls = []
            def fake(stage, prompt, cwd, timeout):
                calls.append(stage.name)
                if stage.name == "plan":
                    return "PUBLIC_RESEARCH_QUERY: Find public examples\nAcceptance: test changes"
                if stage.name == "research" and calls.count("research") == 1:
                    raise ProcessFailure("simulated quota")
                if stage.name == "research":
                    self.assertNotIn("Test an idea", prompt)
                    return "Sources: public example"
                if stage.name == "implement":
                    (cwd/"tracked.txt").write_text("implemented\n")
                    return "Updated tracked.txt"
                if stage.name == "review":
                    self.assertIn("+implemented", prompt)
                    return "APPROVE\nReview notes"
                self.fail("unknown stage")
            resolve = lambda project: source
            self.assertFalse(execute_run(run, resolve, fake, time.monotonic()+30))
            state = load_manifest(run)
            self.assertEqual(state["tasks"][0]["stages"]["plan"]["status"], "complete")
            self.assertEqual(state["tasks"][0]["stages"]["research"]["status"], "failed")
            self.assertTrue(execute_run(run, resolve, fake, time.monotonic()+30))
            state = load_manifest(run)
            self.assertEqual(calls, ["plan", "research", "research", "implement", "review"])
            self.assertEqual(state["tasks"][0]["status"], "complete")
            self.assertTrue((run/state["tasks"][0]["key"]/"CHANGES.patch").is_file())
            self.assertEqual((source/"tracked.txt").read_text(), "original\n")

if __name__ == "__main__":
    unittest.main()
