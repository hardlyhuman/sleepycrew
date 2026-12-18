from contextlib import redirect_stdout, redirect_stderr
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from sleepycrew.cli import main
from sleepycrew.workflow import load_manifest

class CLITests(unittest.TestCase):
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
