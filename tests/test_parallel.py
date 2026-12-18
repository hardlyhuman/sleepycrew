import threading
import time
import tempfile
import unittest
from pathlib import Path

from sleepycrew.core import Candidate
from sleepycrew.workflow import create_run,execute_run,load_manifest
from sleepycrew.quota import QuotaUnavailable
from sleepycrew.process import ProcessFailure

class ParallelTests(unittest.TestCase):
    def test_two_research_lanes_overlap_but_implementation_serializes(self):
        with tempfile.TemporaryDirectory() as d:
            run=create_run(Path(d),[Candidate("personal","Task A"),Candidate("personal","Task B")])
            barrier=threading.Barrier(2)
            max_active={"gemini":0,"codex":0}
            active={"gemini":0,"codex":0}
            lock=threading.Lock()
            def runner(stage,prompt,cwd,timeout):
                if stage.name=="plan": return "PUBLIC_RESEARCH_QUERY: Public examples"
                if stage.name=="review": return "APPROVE\nDone"
                with lock:
                    active[stage.agent]+=1
                    max_active[stage.agent]=max(max_active[stage.agent],active[stage.agent])
                if stage.name=="research":
                    barrier.wait(timeout=3)
                    result="Research evidence"
                else:
                    time.sleep(.05)
                    (cwd/"result.md").write_text("test")
                    result="Implemented"
                with lock: active[stage.agent]-=1
                return result
            self.assertTrue(execute_run(run,lambda _:None,runner,time.monotonic()+15,
                                        parallel_tasks=4,gemini_workers=2))
            self.assertEqual(max_active,{"gemini":2,"codex":1})
            self.assertTrue(all(t["status"]=="complete" for t in load_manifest(run)["tasks"]))

    def test_quota_stop_blocks_following_coding_but_research_is_preserved(self):
        with tempfile.TemporaryDirectory() as d:
            run=create_run(Path(d),[Candidate("personal","Task A"),Candidate("personal","Task B")])
            calls=[]
            def runner(stage,prompt,cwd,timeout):
                if stage.name=="plan":return "PUBLIC_RESEARCH_QUERY: public topic"
                if stage.name=="research":return "Research"
                calls.append(stage.name)
                raise QuotaUnavailable("weekly limit reached")
            self.assertFalse(execute_run(run,lambda _:None,runner,time.monotonic()+15,
                                         parallel_tasks=3,gemini_workers=2))
            self.assertEqual(calls,["implement"])
            self.assertTrue(all(t["stages"]["research"]["status"]=="complete" for t in load_manifest(run)["tasks"]))

    def test_unavailable_codex_model_preserves_research_and_stops_coding(self):
        with tempfile.TemporaryDirectory() as d:
            run=create_run(Path(d),[Candidate("personal","Task A"),Candidate("personal","Task B")])
            calls=[]
            def runner(stage,prompt,cwd,timeout):
                if stage.name=="plan":return "PUBLIC_RESEARCH_QUERY: public topic"
                if stage.name=="research":return "Research"
                calls.append(stage.name)
                raise ProcessFailure('codex exited 1: {"code":"model_not_found","subreason":"model_not_in_accessible_catalog"}')
            self.assertFalse(execute_run(run,lambda _:None,runner,time.monotonic()+15,
                                         parallel_tasks=3,gemini_workers=2))
            self.assertEqual(calls,["implement"])
            tasks=load_manifest(run)["tasks"]
            self.assertTrue(all(t["stages"]["research"]["status"]=="complete" for t in tasks))
            self.assertTrue(any("model compatibility" in t["stages"]["implement"]["error"] for t in tasks))
