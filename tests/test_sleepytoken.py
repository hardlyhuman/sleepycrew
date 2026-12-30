import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from sleepycrew.cli import main, mine, preflight, read_config
from sleepycrew.core import STAGES, Candidate
from sleepycrew.sleepytoken import SleepytokenSource


def idea(text="Add a search field", **fields):
    return {
        "id": 1,
        "text": text,
        "mentions": 2,
        "last_seen": "2026-12-18",
        "sources": ["markdown"],
        "locations": ["IDEAS.md:3"],
        **fields,
    }


class SleepytokenTests(unittest.TestCase):
    def test_native_cli_attribution_and_quota_preflight(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            bin_dir = root / "bin"
            bin_dir.mkdir()
            cli = bin_dir / "sleepytoken"
            cli.write_text("""#!/bin/sh
set -eu
test "$1" = --config
test "$2" = "$PWD/local sources.toml"
test -f "$2"
shift 2
case "$*" in
  'ideas --json --limit 100') cat feed.json ;;
  'status --json') printf '%s\\n' '{"agents":[{"name":"codex","installed":true,"left_percent":90}]}' ;;
  *) exit 3 ;;
esac
""")
            cli.chmod(0o755)
            (root / "local sources.toml").write_text("")
            (root / "feed.json").write_text(
                json.dumps(
                    [
                        idea("Unmapped repository idea", repo="unmapped/app", project="personal", mentions=9),
                        idea("Unmapped lookalike", repo="work/app-extra", mentions=8),
                        idea(repo=str(root / "work/app"), last_seen="2026-12-17"),
                        idea(repo="other/./app", extra_field="ignored"),
                        idea("Write a standalone note", locations=[str(root / "work/app/IDEAS.md")]),
                        idea(repo="work/app", mentions=1),
                    ]
                )
            )
            config = root / "crew.json"
            config.write_text(
                json.dumps(
                    {
                        "runs": "runs",
                        "projects": {"work": "snapshot", "other": "other-root", "personal": None},
                        "sleepytoken": {
                            "config": "local sources.toml",
                            "unassigned_project": "personal",
                            "project_map": {"work/app": "work", "other/app": "other"},
                        },
                    }
                )
            )
            args = ["--config", str(config)]
            with patch.dict(os.environ, {"PATH": f"{bin_dir}{os.pathsep}{os.defpath}"}):
                cfg = read_config(config)
                candidates = mine(cfg, "all")
                self.assertEqual([c.project for c in candidates], ["other", "personal", "work"])
                other, _, work = candidates
                self.assertEqual(
                    work, Candidate("work", "Add a search field", 2, "2026-12-17", ("IDEAS.md:3",))
                )
                self.assertNotEqual(other.key, work.key)
                self.assertEqual(cfg["projects"][work.project], root / "snapshot")

                with redirect_stdout(io.StringIO()) as stdout:
                    self.assertEqual(main(args + ["ideas", "--project", "work", "--limit", "1"]), 0)
                self.assertEqual(stdout.getvalue().strip(), f"{work.key}  [work] {work.text}")
                with redirect_stdout(io.StringIO()) as stdout:
                    self.assertEqual(main(args + ["run", "--idea", other.key, "--dry-run"]), 0)
                self.assertIn(f"{other.key}  [other] {other.text}", stdout.getvalue())
                self.assertFalse((root / "runs").exists())

                with redirect_stdout(io.StringIO()) as stdout:
                    preflight(cfg, STAGES[2], {})
                self.assertIn("Codex reported 90% left", stdout.getvalue())

                # A malformed record in any project must fail the request before display.
                (root / "feed.json").write_text(json.dumps([idea(repo="work/app"), idea(repo=False)]))
                with redirect_stdout(io.StringIO()) as stdout, redirect_stderr(io.StringIO()) as stderr:
                    self.assertEqual(main(args + ["ideas", "--project", "work"]), 1)
                self.assertEqual(stdout.getvalue(), "")
                self.assertIn("item 2", stderr.getvalue())

    def test_invalid_native_payloads(self):
        source = SleepytokenSource.from_config({}, {"local": None}, Path.cwd())
        for payload, error in [
            ("[", "Invalid JSON"),
            ('{"ideas": []}', "Expected a JSON array"),
            ("[null]", "Expected an object"),
            ('[{"text": "a", "text": "b"}]', "Invalid JSON"),
            (json.dumps([idea(mentions=float("nan"))]), "Invalid JSON"),
            (json.dumps([idea(text="  ")]), "text"),
            (json.dumps([idea(text="\ud800")]), "Unicode"),
            (json.dumps([idea(mentions=True)]), "mentions"),
            (json.dumps([idea(mentions="2")]), "mentions"),
            (json.dumps([idea(mentions=0)]), "mentions"),
            (json.dumps([idea(last_seen="2026-02-30")]), "last_seen"),
            (json.dumps([idea(locations="notes.md")]), "locations"),
            (json.dumps([idea(locations=[7])]), "locations"),
            (json.dumps([idea(repo={})]), "repo"),
            (json.dumps([idea(repo="")]), "repo"),
        ]:
            with (
                self.subTest(payload=payload),
                patch("sleepycrew.sleepytoken.run_command", return_value=payload),
            ):
                with self.assertRaisesRegex(ValueError, error):
                    source.ideas("all")

    def test_empty_feed_and_unconfigured_attribution(self):
        source = SleepytokenSource.from_config({}, {"local": None}, Path.cwd())
        for records in ([], [idea(), idea(repo=None), idea(repo="unmapped")]):
            with patch("sleepycrew.sleepytoken.run_command", return_value=json.dumps(records)) as command:
                self.assertEqual(source.ideas("all"), [])
                command.assert_called_once_with(
                    ["sleepytoken", "ideas", "--json", "--limit", "100"], "", Path.cwd(), 45
                )

    def test_mapping_configuration_rejects_invalid_targets_and_conflicts(self):
        projects = {"work": Path("work"), "personal": None}
        for settings in (
            {"project_map": []},
            {"project_map": {"repo": "unknown"}},
            {"project_map": {"repo": ["work"]}},
            {"project_map": {"repo": "work", "./repo": "personal"}},
            {"unassigned_project": "unknown"},
            {"unassigned_project": "work"},
        ):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                SleepytokenSource.from_config(settings, projects, Path.cwd())

    def test_existing_launcher_config_uses_project_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            config = root / "crew.json"
            config.write_text(json.dumps({"miner": "launcher", "runs": "runs", "projects": {"local": None}}))
            cfg = read_config(config)
            with patch("sleepycrew.cli.run_command", return_value='[{"text": "Legacy idea"}]') as command:
                self.assertEqual(mine(cfg, "local", 3), [Candidate("local", "Legacy idea")])
                self.assertEqual(
                    command.call_args.args[0],
                    [str(root / "launcher"), "project", "local", "ideas", "--json", "--limit", "3"],
                )


if __name__ == "__main__":
    unittest.main()
