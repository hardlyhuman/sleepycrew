import io
import json
import stat
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from sleepycrew.cli import main
from sleepycrew.config import read_config


class SetupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.config = self.root / "config.local.json"
        self.miner = self.root / "example launcher"
        self.miner.write_text("#!/bin/sh\nexit 99\n")
        self.miner.chmod(0o700)
        (self.root / "gemini-research-policy.toml").write_text("# Test policy\n")
        self.repo = self.root / "sample-repo"
        self.repo.mkdir()
        (self.repo / ".git").write_text("gitdir: synthetic-fixture\n")
        self.fresh_paths = [self.miner.name, "new/runs", ""]
        self.defaults = [""] * 9

    def setup_command(self, answers, *flags):
        out, err = io.StringIO(), io.StringIO()
        if not callable(answers):
            answers = iter(answers)

            def read_answer(prompt):
                return next(answers)
        else:
            read_answer = answers
        with (
            patch("builtins.input", side_effect=read_answer),
            patch("subprocess.Popen", side_effect=AssertionError("Setup started a subprocess")),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            status = main(["--config", str(self.config), "setup", *flags])
        return status, out.getvalue(), err.getvalue()

    def tree(self):
        return {
            p.relative_to(self.root): (p.stat().st_mode, p.read_bytes() if p.is_file() else None)
            for p in self.root.rglob("*")
        }

    def test_preview_and_cancellation_leave_fresh_install_untouched(self):
        answers = self.fresh_paths + ["sample", "sample-repo", "scratch", "-", ""] + self.defaults
        before = self.tree()
        status, output, error = self.setup_command(answers, "--preview")
        self.assertEqual((status, error), (0, ""))
        self.assertIn('"sample": "sample-repo"', output)
        self.assertIn('"scratch": null', output)
        self.assertIn("No files written", output)
        self.assertEqual(self.tree(), before)

        status, output, error = self.setup_command(answers + [""])
        self.assertEqual((status, error), (0, ""))
        self.assertIn("Setup cancelled", output)
        self.assertEqual(self.tree(), before)

        for interruption, code in ((EOFError, 0), (KeyboardInterrupt, 130)):

            def interrupt(prompt, interruption=interruption):
                raise interruption

            status, output, error = self.setup_command(interrupt)
            self.assertEqual((status, error), (code, ""))
            self.assertIn("Setup cancelled", output)
            self.assertEqual(self.tree(), before)

    def test_new_config_uses_native_sleepytoken_and_packaged_policy(self):
        native = self.root / "sleepytoken"
        native.write_text("#!/bin/sh\nexit 99\n")
        native.chmod(0o700)
        (self.root / "gemini-research-policy.toml").unlink()
        with patch.dict("os.environ", {"PATH": str(self.root)}):
            status, output, error = self.setup_command(
                ["", "", "", "sample", "sample-repo", ""] + self.defaults + ["yes"]
            )
        self.assertEqual(status, 0, output + error)
        cfg = read_config(self.config)
        self.assertEqual(cfg["sleepytoken"].project_map, {str(self.repo): "sample"})
        self.assertTrue(cfg["policy"].is_file())
        self.assertEqual(cfg["codex_reserve"] + cfg["quota_buffer"], 50)

    def test_confirmed_setup_is_private_and_accepted_by_runtime(self):
        answers = (
            self.fresh_paths
            + ["sample", "sample-repo", "scratch", "-", ""]
            + [
                "gemini",
                "codex",
                "claude",
                "3",
                "yes",
                "35.5",
                "5",
                "4",
                "3",
                "yes",
            ]
        )
        status, output, error = self.setup_command(answers)
        self.assertEqual((status, error), (0, ""))
        self.assertIn("Saved local configuration", output)
        self.assertEqual(stat.S_IMODE(self.config.stat().st_mode), 0o600)
        raw = json.loads(self.config.read_text())
        self.assertEqual(raw["miner"], self.miner.name)
        self.assertEqual(raw["projects"], {"sample": "sample-repo", "scratch": None})
        cfg = read_config(self.config)
        self.assertEqual(cfg["projects"], {"sample": self.repo, "scratch": None})
        self.assertEqual(cfg["planning_provider"], "codex")
        self.assertEqual(cfg["claude_review_limit"], 3)
        self.assertEqual(cfg["codex_reserve"], 35.5)
        self.assertEqual(cfg["parallel_tasks"], 4)
        self.assertEqual(cfg["gemini_workers"], 3)
        self.assertEqual(main(["--config", str(self.config), "runs"]), 0)
        self.assertFalse((self.root / "new").exists())

    def existing_config(self):
        raw = {
            "miner": self.miner.name,
            "runs": "./runs",
            "projects": {"sample": "sample-repo"},
            "models": {"codex": "example-model"},
            "codex_reasoning": {"plan": "high"},
            "extension": {"value": "custom-local-value"},
            "review_provider": "freellmapi",
            "freellmapi_review_projects": ["sample"],
            "claude_review_limit": 2,
        }
        self.config.write_text(json.dumps(raw))
        return raw

    def test_existing_update_keeps_unrelated_settings_and_resets_changed_root_approval(self):
        original = self.existing_config()
        answers = ["", "", "", "-", "scratch", "-", ""] + self.defaults
        before = self.tree()
        status, output, error = self.setup_command(answers, "--preview")
        self.assertEqual((status, error), (0, ""))
        self.assertIn("freellmapi_review_projects = []", output)
        self.assertNotIn("custom-local-value", output)
        self.assertEqual(self.tree(), before)
        self.assertEqual(self.setup_command(answers + ["y"])[0], 0)
        wanted = {**original, "projects": {"sample": None, "scratch": None}, "freellmapi_review_projects": []}
        self.assertEqual(json.loads(self.config.read_text()), wanted)

    def test_freellmapi_approval_requires_selecting_project_keys(self):
        answers = (
            self.fresh_paths
            + ["sample", "sample-repo", "scratch", "-", ""]
            + [
                "",
                "",
                "freellmapi",
                "sample",
                "",
                "",
                "",
                "",
                "",
                "y",
            ]
        )
        self.assertEqual(self.setup_command(answers)[0], 0)
        cfg = read_config(self.config)
        self.assertEqual(cfg["review_provider"], "freellmapi")
        self.assertEqual(cfg["freellmapi_review_projects"], ["sample"])

    def test_no_change_existing_setup_leaves_original_bytes(self):
        self.existing_config()
        before = self.tree()
        status, output, error = self.setup_command([""] * 5 + self.defaults)
        self.assertEqual((status, error), (0, ""))
        self.assertIn("No configuration changes", output)
        self.assertEqual(self.tree(), before)

    def test_external_edit_at_confirmation_is_preserved(self):
        original = self.existing_config()
        updated = {**original, "models": {"codex": "new-example-model"}}
        answers = iter(["", "", "", "", "scratch", "-", ""] + self.defaults)
        before = set(self.tree())

        def answer(prompt):
            if prompt.startswith("Save"):
                self.config.write_text(json.dumps(updated))
                return "y"
            return next(answers)

        status, _, error = self.setup_command(answer)
        self.assertEqual(status, 1)
        self.assertIn("Config changed during setup", error)
        self.assertEqual(json.loads(self.config.read_text()), updated)
        self.assertEqual(set(self.tree()), before)

    def test_failed_replace_preserves_existing_config_and_cleans_temp_file(self):
        self.existing_config()
        before = self.tree()
        answers = ["", "", "", "", "scratch", "-", ""] + self.defaults + ["y"]
        with patch("sleepycrew.setup.os.replace", side_effect=PermissionError("replace failed")):
            status, _, error = self.setup_command(answers)
        self.assertEqual(status, 1)
        self.assertIn("replace failed", error)
        self.assertEqual(self.tree(), before)

    def test_invalid_configuration_does_not_write(self):
        paths = self.fresh_paths
        project = ["scratch", "-", ""]
        before = self.tree()
        cases = (
            (paths + ["all"], "reserved"),
            (paths + ["bad/name"], "Invalid project name"),
            (paths + ["scratch", "-", "scratch"], "already exists"),
            (paths + [""], "at least one project"),
            (["missing", "", ""] + project + self.defaults, "executable Sleepytoken launcher"),
            ([paths[0], "", "missing.toml"] + project + self.defaults, "readable Gemini policy file"),
            ([paths[0], paths[0] + "/runs", ""] + project + self.defaults, "runs must be a directory"),
            (paths + ["sample", ".", ""] + self.defaults, "Git checkout root"),
            (paths + project + ["unknown"] + self.defaults[1:], "research_provider"),
            (paths + project + ["", "unknown"] + self.defaults[2:], "planning_provider"),
            (paths + project + ["", "", "unknown"] + self.defaults[3:], "claude or freellmapi"),
            (
                paths + project + ["", "", "freellmapi", "missing"] + self.defaults[4:],
                "must list configured project keys",
            ),
            (
                paths + project + ["", "", "freellmapi", "scratch,scratch"] + self.defaults[4:],
                "each project only once",
            ),
            (paths + project + ["", "", "", "-1"] + self.defaults[4:], "claude_review_limit"),
            (paths + project + self.defaults[:5] + ["90", "15", "", ""], "100 minus codex_reserve"),
            (paths + project + self.defaults[:7] + ["0", ""], "parallel_tasks"),
            (paths + project + self.defaults[:8] + ["5"], "gemini_workers"),
        )
        for answers, diagnostic in cases:
            with self.subTest(diagnostic=diagnostic):
                status, _, error = self.setup_command(answers, "--preview")
                self.assertEqual(status, 1)
                self.assertIn(diagnostic, error)
                self.assertEqual(self.tree(), before)

    def test_duplicate_config_keys_and_symlink_targets_are_rejected(self):
        self.config.write_text('{"projects":{"sample":null,"sample":"sample-repo"}}')
        self.assertIn("Duplicate configuration key 'sample'", self.setup_command([], "--preview")[2])
        target = self.root / "other.json"
        self.config.rename(target)
        self.config.symlink_to(target)
        before = self.tree()
        self.assertIn("regular configuration file", self.setup_command([], "--preview")[2])
        self.assertTrue(self.config.is_symlink())
        self.assertEqual(self.tree(), before)
