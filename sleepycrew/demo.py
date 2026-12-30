"""Run the real pipeline with a synthetic source and built-in providers."""

import os
import tempfile
import time
from functools import partial
from pathlib import Path

from .core import Candidate
from .evidence import simulated_brief
from .snapshot import git
from .workflow import create_run, execute_run

PROJECT = "demo"
ORIGINAL = "Hello!\n"
UPDATED = "Hello from SleepyCrew!\n"


def demo_provider(stage, prompt, cwd, timeout):
    if stage.name == "plan":
        return (
            "PUBLIC_RESEARCH_QUERY: What makes a command-line greeting clear?\n\n"
            "Add the tool name to the greeting in `message.txt`. Keep the message to one line."
        )
    if stage.name == "research":
        return simulated_brief(
            "Simulated research: a one-line greeting can name the tool without adding instructions."
        )
    if stage.name == "implement":
        message = cwd / "message.txt"
        if message.read_text(encoding="utf-8") != ORIGINAL:
            raise ValueError("The demo snapshot does not contain the expected greeting")
        message.write_text(UPDATED, encoding="utf-8")
        return "Updated the one-line greeting in `message.txt`."
    if stage.name == "review":
        if f"\n-{ORIGINAL}+{UPDATED}" not in prompt:
            raise ValueError("The demo patch does not contain the expected greeting change")
        return "APPROVE\nThe patch updates the greeting in `message.txt` as planned."
    raise ValueError(f"Unknown demo stage: {stage.name}")


def run_demo():
    # Use the system scratch directory even if the caller sets TMPDIR inside a project.
    root = Path(tempfile.mkdtemp(prefix="sleepycrew-demo-", dir="/tmp")).resolve()
    print("SleepyCrew offline demo (simulated providers)", flush=True)
    print(f"Demo directory: {root}", flush=True)
    home = root / "home"
    home.mkdir()
    source = root / "source"
    source.mkdir()

    # Only Git is launched. Ignore ambient Git configuration, templates, and credentials.
    # Drop relative PATH entries so Git lookup cannot use the invoking directory.
    env = {
        "PATH": os.pathsep.join(path for path in os.get_exec_path() if os.path.isabs(path)) or os.defpath,
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "TMPDIR": str(root),
        "LC_ALL": "C",
        "TZ": "UTC",
        "GIT_ALLOW_PROTOCOL": "",
        "GIT_ATTR_NOSYSTEM": "1",
        "GIT_CEILING_DIRECTORIES": str(root),
        "GIT_TEMPLATE_DIR": str(home),
        "GIT_DEFAULT_HASH": "sha1",
        "GIT_AUTHOR_DATE": "2000-01-01T00:00:00Z",
        "GIT_COMMITTER_DATE": "2000-01-01T00:00:00Z",
    }
    run_git = partial(git, env=env)
    run_git(source, "init", "--initial-branch=main")
    (source / "message.txt").write_text(ORIGINAL, encoding="utf-8")
    run_git(source, "add", "message.txt")
    run_git(
        source,
        "-c",
        "user.name=SleepyCrew Demo",
        "-c",
        "user.email=demo@localhost.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-m",
        "Add demo greeting",
    )

    def resolve_source(project):
        if project != PROJECT:
            raise ValueError(f"Unexpected demo project: {project}")
        return source

    run = create_run(
        root / "runs", [Candidate(PROJECT, "Add SleepyCrew to the greeting in message.txt.")], simulated=True
    )
    complete = execute_run(run, resolve_source, demo_provider, time.monotonic() + 60, run_git=run_git)
    print(f"Report: {run / 'REPORT.md'}")
    return 0 if complete else 2
