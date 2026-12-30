import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from sleepycrew.cli import main
from sleepycrew.core import Candidate
from sleepycrew.patch_inspection import local_git
from sleepycrew.snapshot import git
from sleepycrew.workflow import create_run, load_manifest, save


class PatchInspectionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.repo = self.root / "project"
        self.repo.mkdir()
        self.scratch = self.root / "scratch"
        self.scratch.mkdir()
        self.patch = self.root / "input.patch"
        git(self.repo, "init", "--quiet", "--template=")
        (self.repo / "tracked.txt").write_text("original\n")
        git(self.repo, "add", "-A")
        self.base = self.commit()

    def commit(self):
        git(
            self.repo,
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "fixture",
        )
        return git(self.repo, "rev-parse", "HEAD")

    def export(self):
        self.patch.write_bytes(git(self.repo, "diff", "--cached", "--binary", "HEAD", binary=True))

    def patch_edit(self):
        (self.repo / "tracked.txt").write_text("changed\n")
        git(self.repo, "add", "-A")
        self.export()

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(tempfile, "tempdir", str(self.scratch)), redirect_stdout(out), redirect_stderr(err):
            code = main(args)
        self.assertEqual(list(self.scratch.iterdir()), [])
        self.assertEqual(err.getvalue(), "")
        return code, json.loads(out.getvalue())["inspections"]

    def inspect(self, base=None):
        args = ["inspect-patch", str(self.patch), "--repo", str(self.repo), "--json"]
        return self.run_cli(*args, *(["--base", base] if base is not None else []))

    def snapshot(self):
        status = local_git(self.repo, "status", "--porcelain=v1", "-z", binary=True)
        files = {
            str(p.relative_to(self.repo)): (p.read_bytes(), p.stat().st_mtime_ns)
            for p in self.repo.rglob("*")
            if p.is_file()
        }
        return status, files, (self.repo / ".git/worktrees").exists()

    def test_clean_base_check_preserves_dirty_project_and_git_metadata(self):
        self.patch_edit()
        (self.repo / "tracked.txt").write_text("unstaged too\n")
        (self.repo / "untracked").write_text("untracked\n")
        before = self.snapshot()
        commands = []
        run = subprocess.run

        def guard(argv, *args, **kwargs):
            command = argv[7:]
            commands.append(command)
            if argv[2] == str(self.repo):
                self.assertIn(command[0], {"rev-parse", "cat-file", "merge-base"})
            else:
                self.assertTrue(Path(argv[2]).is_relative_to(self.scratch))
                self.assertIn(command[0], {"init", "apply", "read-tree", "ls-files"})
                if command[0] == "apply":
                    self.assertNotIn("--apply", command)
                    self.assertTrue({"--check", "--numstat", "--summary"}.intersection(command))
            self.assertEqual(kwargs["env"]["GIT_ALLOW_PROTOCOL"], "")
            return run(argv, *args, **kwargs)

        with patch("sleepycrew.snapshot.subprocess.run", side_effect=guard):
            code, (result,) = self.inspect(self.base)
        self.assertEqual(code, 0)
        self.assertEqual(result["base"], self.base)
        self.assertEqual(result["head_status"], "equal")
        self.assertEqual(result["paths"], [{"path": "tracked.txt", "added": 1, "deleted": 1}])
        self.assertEqual(result["stats"], {"files": 1, "added": 1, "deleted": 1, "binary": 0})
        self.assertEqual(result["check"]["status"], "passed")
        self.assertTrue(any("--check" in command for command in commands))
        self.assertEqual(self.snapshot(), before)

    def test_conflict_keeps_stats_and_reports_head_relative_to_base(self):
        self.patch_edit()
        head = self.commit()
        before = self.snapshot()
        code, (result,) = self.inspect(self.base)
        self.assertEqual((code, result["head"], result["head_status"]), (0, head, "ahead"))
        code, (result,) = self.inspect(head)
        self.assertEqual(code, 1)
        self.assertEqual(result["check"]["status"], "failed")
        self.assertIn("patch does not apply", result["check"]["message"])
        self.assertEqual(result["paths"][0]["path"], "tracked.txt")
        self.assertEqual(self.snapshot(), before)

    def test_missing_and_unknown_base_fail_before_creating_temp_copy(self):
        self.patch_edit()
        with patch("sleepycrew.patch_inspection.tempfile.TemporaryDirectory") as make_temp:
            for base, message in (
                (None, "Pass --base"),
                ("0" * 40, "unavailable"),
                ("HEAD", "full commit SHA"),
            ):
                with self.subTest(base=base):
                    code, (result,) = self.inspect(base)
                    self.assertEqual(code, 2)
                    self.assertIn(message, result["error"])
            make_temp.assert_not_called()

    def test_binary_rename_and_mode_statistics(self):
        old, new = "old\tname", "new\nname"
        (self.repo / old).write_text("rename me\n")
        git(self.repo, "add", "-A")
        base = self.commit()
        (self.repo / "blob.bin").write_bytes(b"\0\xff\x01")
        git(self.repo, "mv", "--", old, new)
        git(self.repo, "add", "-A")
        git(self.repo, "update-index", "--chmod=+x", "tracked.txt")
        self.export()
        code, (result,) = self.inspect(base)
        self.assertEqual(code, 0)
        self.assertEqual(result["stats"], {"files": 3, "added": 0, "deleted": 0, "binary": 1})
        self.assertIn({"path": new, "old_path": old, "added": 0, "deleted": 0}, result["paths"])
        self.assertIn({"path": "blob.bin", "added": None, "deleted": None}, result["paths"])
        self.assertEqual({risk["kind"] for risk in result["risks"]}, {"binary", "mode-change"})

    def test_unsafe_paths_and_symlink_change_are_blocked(self):
        for path, mode, risk in (
            ("b/../outside.txt", "100644", "path-traversal"),
            ("b/.git/config", "100644", "git-metadata"),
            ("/outside.txt", "100644", "absolute-path"),
            ("b/link", "120000", "symlink"),
        ):
            with self.subTest(path=path, mode=mode):
                self.patch.write_text(
                    f"diff --git a/input {path}\nnew file mode {mode}\n"
                    f"--- /dev/null\n+++ {path}\n@@ -0,0 +1 @@\n+tracked.txt\n"
                )
                code, (result,) = self.inspect(self.base)
                self.assertEqual(code, 1)
                self.assertEqual(result["check"]["status"], "failed")
                self.assertIn(risk, {entry["kind"] for entry in result["risks"]})

    def test_path_below_base_symlink_and_unsafe_rename_source_are_blocked(self):
        (self.repo / "link").symlink_to("tracked.txt")
        git(self.repo, "add", "-A")
        base = self.commit()
        self.patch.write_text(
            "diff --git a/link/new b/link/new\nnew file mode 100644\n"
            "--- /dev/null\n+++ b/link/new\n@@ -0,0 +1 @@\n+content\n"
        )
        code, (result,) = self.inspect(base)
        self.assertEqual(code, 1)
        self.assertIn({"kind": "symlink", "path": "link/new"}, result["risks"])
        self.patch.write_text(
            "diff --git a/../outside b/dest\nsimilarity index 100%\nrename from ../outside\nrename to dest\n"
        )
        code, (result,) = self.inspect(base)
        self.assertEqual(code, 1)
        self.assertEqual(result["paths"][0]["old_path"], "../outside")
        self.assertIn({"kind": "path-traversal", "path": "../outside"}, result["risks"])

    def test_run_uses_recorded_source_commit_with_optional_override(self):
        self.patch_edit()
        head = self.commit()
        run = create_run(self.root / "runs", [Candidate("project", "first"), Candidate("project", "second")])
        manifest = load_manifest(run)
        for task in manifest["tasks"]:
            task["base"] = {"source_commit": self.base, "snapshot_commit": "0" * 40}
            (run / task["key"] / "CHANGES.patch").write_bytes(self.patch.read_bytes())
        save(run, manifest)
        config = self.root / "config.json"
        config.write_text(json.dumps({"miner": "unused", "runs": "runs", "projects": {"project": "project"}}))
        args = ["--config", str(config), "inspect-patch", "latest", "--json"]
        code, results = self.run_cli(*args)
        self.assertEqual(code, 0)
        self.assertEqual([item["base"] for item in results], [self.base, self.base])
        key = manifest["tasks"][1]["key"]
        code, (result,) = self.run_cli(*args, "--task", key, "--base", head)
        self.assertEqual((code, result["task"], result["base"]), (1, key, head))

    def test_invalid_patch_and_interruption_clean_up(self):
        self.patch.write_text("not a patch")
        code, (result,) = self.inspect(self.base)
        self.assertEqual(code, 2)
        self.assertIn("Invalid patch", result["error"])
        self.patch_edit()

        def interrupt(cwd, *args, **kwargs):
            if args[0] == "read-tree":
                self.assertTrue(Path(cwd).is_relative_to(self.scratch))
                raise KeyboardInterrupt
            return local_git(cwd, *args, **kwargs)

        before = self.snapshot()
        with patch("sleepycrew.patch_inspection.local_git", side_effect=interrupt):
            code, (result,) = self.inspect(self.base)
        self.assertEqual((code, result["error"]), (130, "Inspection interrupted"))
        self.assertEqual(self.snapshot(), before)


if __name__ == "__main__":
    unittest.main()
