"""Local, committed-tree snapshots. Never write to the configured source repository."""

import io
import os
import shutil
import subprocess
import tarfile
from hashlib import sha256
from pathlib import Path, PurePosixPath
from uuid import uuid4


class GitFailure(RuntimeError):
    def __init__(self, command, result):
        self.returncode = result.returncode
        super().__init__(f"git {command} failed: " + result.stderr.decode(errors="replace")[-500:].strip())


def git(cwd, *args, binary=False, offline=False, env=None):
    env = env.copy() if env is not None else {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_CONFIG_GLOBAL="/dev/null",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_TERMINAL_PROMPT="0",
        GIT_OPTIONAL_LOCKS="0",
    )
    if offline:
        env.update(
            GIT_ALLOW_PROTOCOL="",
            GIT_NO_LAZY_FETCH="1",
            GIT_NO_REPLACE_OBJECTS="1",
            GIT_ATTR_NOSYSTEM="1",
            LC_ALL="C",
        )
    try:
        result = subprocess.run(
            [
                "git",
                "-C",
                str(Path(cwd).resolve()),
                "-c",
                "core.hooksPath=/dev/null",
                "-c",
                "core.fsmonitor=false",
                *args,
            ],
            cwd=str(cwd),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=60,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"git {args[0]} timed out after 60s") from exc
    if result.returncode:
        raise GitFailure(args[0], result)
    return result.stdout if binary else result.stdout.decode("utf-8", errors="replace").strip()


def prepare_snapshot(source, workspace, *, recover_interrupted=False, run_git=git):
    temp = workspace.with_name(workspace.name + ".preparing")
    if recover_interrupted:
        for path in (temp, workspace):
            if path.exists() or path.is_symlink():
                path.rename(path.with_name(f"{path.name}.interrupted-{uuid4().hex[:8]}"))
    if workspace.exists():
        raise ValueError("Workspace already exists; resume the existing run instead")
    if temp.exists():
        raise ValueError("Incomplete snapshot exists; inspect and remove it before resuming")
    temp.mkdir(parents=True)
    try:
        source_commit = None
        source_branch = None
        if source is not None:
            source = Path(source).resolve(strict=True)
            source_commit = run_git(source, "rev-parse", "HEAD")
            source_branch = run_git(source, "branch", "--show-current")
            archive = run_git(source, "archive", "--format=tar", source_commit, binary=True)
            if len(archive) > 200 * 1024 * 1024:
                raise ValueError("Snapshot exceeds 200 MB")
            with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as tar:
                for member in tar:
                    name = PurePosixPath(member.name)
                    if name.is_absolute() or ".." in name.parts or ".git" in name.parts:
                        raise ValueError(f"Unsafe archive path: {member.name}")
                    target = temp.joinpath(*name.parts)
                    if member.isdir():
                        target.mkdir(parents=True, exist_ok=True)
                    elif member.isfile():
                        target.parent.mkdir(parents=True, exist_ok=True)
                        with tar.extractfile(member) as src, target.open("wb") as dst:
                            shutil.copyfileobj(src, dst)
                        target.chmod(member.mode & 0o777)
                    else:
                        raise ValueError(f"Unsupported archive member: {member.name}")
        run_git(temp, "init", "--initial-branch=crew-work")
        run_git(temp, "add", "-f", "-A")
        run_git(
            temp,
            "-c",
            "user.name=SleepyCrew",
            "-c",
            "user.email=crew@localhost.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "--allow-empty",
            "-m",
            "Isolated input snapshot",
        )
        snapshot_commit = run_git(temp, "rev-parse", "HEAD")
        temp.rename(workspace)
        return {
            "source_commit": source_commit,
            "source_branch": source_branch,
            "snapshot_commit": snapshot_commit,
            "git_config_sha256": sha256((workspace / ".git/config").read_bytes()).hexdigest(),
        }
    except BaseException:
        shutil.rmtree(temp, ignore_errors=True)
        raise


def export_patch(workspace, baseline, expected_config=None, *, run_git=git):
    metadata = workspace / ".git"
    config = metadata / "config"
    if metadata.is_symlink() or not metadata.is_dir() or config.is_symlink() or not config.is_file():
        raise ValueError("Isolated Git metadata was replaced")
    if expected_config and sha256(config.read_bytes()).hexdigest() != expected_config:
        raise ValueError("Isolated Git config changed; review it before exporting a patch")
    run_git(workspace, "add", "-A")
    patch = run_git(workspace, "diff", "--cached", "--binary", "--no-ext-diff", baseline, binary=True)
    summary = run_git(workspace, "diff", "--cached", "--stat", "--no-ext-diff", baseline)
    return patch.decode("utf-8", errors="replace"), summary
