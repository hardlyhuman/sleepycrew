from contextlib import redirect_stdout, redirect_stderr
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from sleepycrew.cli import main
from sleepycrew.core import Candidate, STAGES
from sleepycrew.process import ProcessFailure
from sleepycrew.workflow import create_run, load_manifest, save

class CLITests(unittest.TestCase):
    def test_reviews_only_cli_preserves_guard_and_skips_other_providers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = root / "config.json"
            config.write_text(json.dumps({
                "miner": "./missing", "runs": "./runs", "projects": {"sample": None},
                "planning_provider": "codex", "strict_weekly_quota": True,
                "codex_reserve": 50, "quota_buffer": 0, "review_provider": "freellmapi",
                "freellmapi_review_projects": ["sample"],
                "freellmapi_review_routes": ["nemotron-ultra", "kilo-auto-free"],
            }))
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
            with redirect_stdout(output), patch.dict(os.environ, {"PATH": ""}), \
                    patch("sleepycrew.cli.check_weekly") as quota, \
                    patch("sleepycrew.cli.require_research_auth") as auth, \
                    patch("sleepycrew.freellmapi_review.gateway_key", return_value="fake") as key, \
                    patch("sleepycrew.process.run_command", side_effect=[
                        ProcessFailure("review: rate limited"), "CHANGES_REQUIRED\nFix sample"]) as calls:
                self.assertEqual(main(args), 0)
                key.assert_not_called()
                self.assertEqual(load_manifest(run), state)
                self.assertIn("NVIDIA Nemotron 3 Ultra → Kilo Auto Free · 180s/attempt", output.getvalue())
                self.assertIn("stop all Codex stages at 50%", output.getvalue())
                self.assertEqual(main(args + ["--execute"]), 0)
                self.assertEqual(main(args + ["--execute"]), 0)
                self.assertEqual([c.args[0][-1] for c in calls.call_args_list],
                                 ["nemotron-ultra", "kilo-auto-free"])
                quota.assert_not_called()
                auth.assert_not_called()
            result = load_manifest(run)["tasks"][0]
            self.assertEqual(result["verdict"], "CHANGES_REQUIRED")
            self.assertEqual(result["stages"]["review"]["fallback_reasons"],
                             ["nemotron-ultra: rate limited"])

    def test_dry_run_and_full_pipeline_with_stub_executables(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); bin_dir=root/"bin"; bin_dir.mkdir()
            def executable(name,body):
                file=bin_dir/name
                file.write_text("#!/bin/sh\nset -eu\n"+body)
                file.chmod(0o755)
                return file
            miner=executable("miner", """if [ "$1" = status ]; then
  printf '%s\\n' '{"agents":[{"name":"codex","installed":true,"left_percent":90}]}'
else
  printf '%s\\n' '[{"text":"Write public example","mentions":1,"last_seen":"2026-12-18"}]'
fi
""")
            executable("claude", """prompt=$(cat)
case "$prompt" in
  *"supervising reviewer"*) printf 'APPROVE\\nReviewed.\\n' ;;
  *) printf 'PUBLIC_RESEARCH_QUERY: Find public examples\\nAcceptance criteria\\n' ;;
esac
""")
            executable("gemini","cat >/dev/null\nprintf 'Public research results.\\n'\n")
            executable("codex","cat >/dev/null\nprintf 'Artifact\\n' > result.md\nprintf 'Created result.md.\\n'\n")
            executable("caffeinate","exit 0\n")
            policy=root/"policy.toml"; policy.write_text("")
            config=root/"config.json"
            config.write_text(json.dumps({"miner":str(miner),"runs":str(root/"runs"),"policy":str(policy),
                                          "projects":{"personal":None},"codex_reserve":40}))
            args=["--config",str(config),"run","--project","personal","--for","5m"]
            with patch.dict(os.environ,{"PATH":str(bin_dir)+os.pathsep+os.environ["PATH"],"GEMINI_API_KEY":"test-only-no-network"}):
                with redirect_stdout(io.StringIO()),redirect_stderr(io.StringIO()):
                    self.assertEqual(main(args),0)
                    self.assertFalse((root/"runs").exists())
                    result=main(args+["--execute"])
                    self.assertEqual(result,0)
            run=next(p for p in (root/"runs").iterdir() if p.is_dir())
            task=load_manifest(run)["tasks"][0]
            self.assertEqual(task["status"],"complete")
            self.assertIn("+Artifact",(run/task["key"]/"CHANGES.patch").read_text())
            self.assertIn("APPROVE",(run/"REPORT.md").read_text())

if __name__=="__main__":
    unittest.main()
