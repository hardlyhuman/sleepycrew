"""Build and exercise a local wheel with no index or provider access."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
POLICY = "sleepycrew/gemini-research-policy.toml"


class WheelInstallSmokeTest(unittest.TestCase):
    def test_local_wheel(self):
        with tempfile.TemporaryDirectory(prefix="sleepycrew-wheel-") as tmp:
            root = Path(tmp)
            source = root / "source"
            work = root / "work"
            dist = root / "dist"
            venv = root / "venv"
            source.mkdir()
            work.mkdir()
            for name in (
                "pyproject.toml",
                "README.md",
                "ACKNOWLEDGMENTS.md",
                "LICENSE.sleepytoken",
                "config.example.json",
            ):
                shutil.copy2(ROOT / name, source)
            shutil.copytree(
                ROOT / "sleepycrew", source / "sleepycrew", ignore=shutil.ignore_patterns("__pycache__")
            )
            (source / "config.local.json").write_text("{}", encoding="utf-8")
            (source / "runs").mkdir()
            (source / "runs" / "manifest.json").write_text("{}", encoding="utf-8")

            env = {
                "HOME": str(work),
                "PATH": os.defpath,
                "PIP_CONFIG_FILE": os.devnull,
            }

            def run(*args, expected=0):
                result = subprocess.run(args, cwd=work, env=env, capture_output=True, text=True, timeout=120)
                self.assertEqual(result.returncode, expected, f"{args}\n{result.stdout}\n{result.stderr}")
                return result

            pip = ("-I", "-m", "pip", "--disable-pip-version-check", "--no-cache-dir")
            run(
                sys.executable,
                *pip,
                "wheel",
                "--no-index",
                "--no-deps",
                "--no-build-isolation",
                "--wheel-dir",
                dist,
                source,
            )
            wheels = list(dist.glob("*.whl"))
            self.assertEqual(len(wheels), 1, wheels)
            wheel = wheels[0]
            with ZipFile(wheel) as archive:
                self.assertIsNone(archive.testzip())
                self.assertEqual(archive.read(POLICY), (ROOT / POLICY).read_bytes())
                for notice in ("LICENSE.sleepytoken", "ACKNOWLEDGMENTS.md"):
                    (bundled,) = [name for name in archive.namelist() if name.endswith("/" + notice)]
                    self.assertEqual(archive.read(bundled), (ROOT / notice).read_bytes())
                excluded = {"config.local.json", "config.example.json", "runs", "__pycache__"}
                for name in archive.namelist():
                    self.assertTrue(excluded.isdisjoint(PurePosixPath(name).parts), name)

            run(sys.executable, "-I", "-m", "venv", venv)
            python = venv / "bin" / "python"
            cli = venv / "bin" / "sleepycrew"
            run(python, *pip, "install", "--no-index", wheel)
            run(python, *pip, "check")
            self.assertIn("usage: sleepycrew", run(cli, "--help").stdout)
            version = run(
                python, "-I", "-c", "from importlib.metadata import version; print(version('sleepycrew'))"
            )
            self.assertEqual(run(cli, "--version").stdout.strip(), version.stdout.strip())

            config_dir = work / "settings"
            config_dir.mkdir()
            miner = config_dir / "miner"
            miner.write_text(
                "#!/bin/sh\n"
                '[ "$#" -eq 6 ] && [ "$*" = "project sample ideas --json --limit 20" ] || exit 1\n'
                "printf '%s\\n' '[{\"text\":\"Wheel smoke-test idea\"}]'\n",
                encoding="utf-8",
            )
            miner.chmod(0o755)
            config = config_dir / "config.json"
            settings = {"miner": "./miner", "runs": "./runs", "projects": {"sample": None}}
            config.write_text(json.dumps(settings), encoding="utf-8")
            override = config_dir / "policy.toml"
            override.write_text("# Custom policy\n", encoding="utf-8")
            override_config = config_dir / "override.json"
            override_config.write_text(json.dumps(dict(settings, policy="./policy.toml")), encoding="utf-8")

            run(
                python,
                "-I",
                "-c",
                """
from pathlib import Path
import sys
import sysconfig
import sleepycrew
from sleepycrew.cli import read_config

package = Path(sleepycrew.__file__).resolve().parent
assert package.is_relative_to(Path(sysconfig.get_path("purelib")).resolve()), package
policy = read_config(Path(sys.argv[1]))["policy"]
assert policy == package / "gemini-research-policy.toml", policy
assert policy.read_bytes() == Path(sys.argv[3]).read_bytes()
assert read_config(Path(sys.argv[2]))["policy"] == Path(sys.argv[4]).resolve()
""",
                config,
                override_config,
                ROOT / POLICY,
                override,
            )

            preview = run(cli, "--config", config, "run", "--project", "sample", "--dry-run")
            self.assertIn("DRY RUN", preview.stdout)
            self.assertIn("Wheel smoke-test idea", preview.stdout)
            self.assertFalse((config_dir / "runs").exists())

            override.unlink()
            denied = run(cli, "--config", override_config, "run", "--execute", expected=1)
            self.assertIn("Gemini research policy missing", denied.stderr)
            self.assertIn(str(override.resolve()), denied.stderr)
            self.assertFalse((config_dir / "runs").exists())


if __name__ == "__main__":
    unittest.main()
