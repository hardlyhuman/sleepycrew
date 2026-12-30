"""Run the unit suite or smoke-test an installed SleepyCrew CLI offline."""

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent


def offline_environment(root):
    bin_dir = root / "bin"
    bin_dir.mkdir()
    return {
        "HOME": str(root),
        "TMPDIR": str(root),
        "PATH": str(bin_dir),
        "PYTHONNOUSERSITE": "1",
        "PYTHONPATH": str(SCRIPTS / "offline"),
        "PYTHONUTF8": "1",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_ALLOW_PROTOCOL": "",
    }


def run_tests(root, env):
    # The suite needs local Git fixtures and cat for its fake provider scripts.
    for name in ("git", "cat"):
        executable = shutil.which(name)
        if not executable:
            raise SystemExit(f"Offline tests require {name} on PATH")
        (root / "bin" / name).symlink_to(Path(executable).absolute())
    subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"],
        cwd=SCRIPTS.parent,
        env=env,
        check=True,
    )


def smoke_test(cli, root, env):
    task = "Offline smoke test"
    config = root / "config.json"
    runs = root / "runs"
    config.write_text(
        json.dumps(
            {
                "miner": str(root / "missing-miner"),
                "runs": str(runs),
                "projects": {"smoke": None},
            }
        ),
        encoding="utf-8",
    )
    env["SLEEPYCREW_SMOKE"] = "1"
    subprocess.run([cli, "--version"], cwd=root, env=env, check=True)
    preview = subprocess.check_output(
        [cli, "--config", config, "run", "--project", "smoke", "--task", task, "--dry-run"],
        cwd=root,
        env=env,
        text=True,
    )
    print(preview, end="")
    if task not in preview or "DRY RUN" not in preview or runs.exists():
        raise SystemExit("Smoke test expected a dry-run preview with no saved run")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("test", help="Run the offline unit suite")
    smoke = commands.add_parser("smoke", help="Check the installed console script")
    smoke.add_argument("cli", type=Path, help="Path to the installed sleepycrew executable")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="sleepycrew-verify-") as directory:
        root = Path(directory).resolve()
        env = offline_environment(root)
        if args.command == "test":
            run_tests(root, env)
        else:
            smoke_test(args.cli.absolute(), root, env)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as exc:
        raise SystemExit(exc.returncode) from None
