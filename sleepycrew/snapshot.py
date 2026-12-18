"""Local, committed-tree snapshots. Never write to the configured source repository."""
import io
import os
from pathlib import Path, PurePosixPath
from hashlib import sha256
import shutil
import subprocess
import tarfile

def git(cwd, *args, binary=False):
    env = {k:v for k,v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0",
               GIT_OPTIONAL_LOCKS="0")
    result = subprocess.run(["git", "-C", str(cwd), "-c", "core.hooksPath=/dev/null",
                             "-c", "core.fsmonitor=false", *args], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    if result.returncode:
        raise RuntimeError("git " + args[0] + " failed: " + result.stderr.decode(errors="replace")[-500:])
    return result.stdout if binary else result.stdout.decode("utf-8", errors="replace").strip()

def prepare_snapshot(source, workspace):
    if workspace.exists():
        raise ValueError("Workspace already exists; resume the existing run instead")
    temp = workspace.with_name(workspace.name + ".preparing")
    if temp.exists():
        raise ValueError("Incomplete snapshot exists; inspect and remove it before resuming")
    temp.mkdir(parents=True)
    try:
        source_commit = None
        source_branch = None
        if source is not None:
            source = Path(source).resolve(strict=True)
            source_commit = git(source, "rev-parse", "HEAD")
            source_branch = git(source, "branch", "--show-current")
            archive = git(source, "archive", "--format=tar", source_commit, binary=True)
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
        git(temp, "init", "--initial-branch=crew-work")
        git(temp, "add", "-f", "-A")
        git(temp, "-c", "user.name=SleepyCrew", "-c", "user.email=crew@localhost.invalid",
            "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-m", "Isolated input snapshot")
        snapshot_commit = git(temp, "rev-parse", "HEAD")
        temp.rename(workspace)
        return {"source_commit": source_commit, "source_branch": source_branch,
                "snapshot_commit": snapshot_commit,
                "git_config_sha256": sha256((workspace/".git/config").read_bytes()).hexdigest()}
    except BaseException:
        shutil.rmtree(temp, ignore_errors=True)
        raise

def export_patch(workspace, baseline, expected_config=None):
    metadata = workspace / ".git"
    config = metadata / "config"
    if metadata.is_symlink() or not metadata.is_dir() or config.is_symlink() or not config.is_file():
        raise ValueError("Isolated Git metadata was replaced")
    if expected_config and sha256(config.read_bytes()).hexdigest() != expected_config:
        raise ValueError("Isolated Git config changed; review it before exporting a patch")
    git(workspace, "add", "-A")
    patch = git(workspace, "diff", "--cached", "--binary", "--no-ext-diff", baseline, binary=True)
    summary = git(workspace, "diff", "--cached", "--stat", "--no-ext-diff", baseline)
    return patch.decode("utf-8", errors="replace"), summary
