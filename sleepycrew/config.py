"""Load raw configuration separately from runtime path and policy validation."""

import json
import os
import shutil
from pathlib import Path

from .core import workflow_stages
from .freellmapi_review import DEFAULT_ROUTES, validate_routes
from .models import EFFORTS
from .sleepytoken import SleepytokenSource

DEFAULT_POLICY = Path(__file__).resolve().parent / "gemini-research-policy.toml"


DEFAULTS = {
    "policy": "gemini-research-policy.toml",
    "research_provider": "gemini",
    "planning_provider": "claude",
    "review_provider": "claude",
    "claude_review_limit": None,
    "codex_reserve": 40,
    "strict_weekly_quota": False,
    "quota_buffer": 10,
    "parallel_tasks": 1,
    "gemini_workers": 2,
}


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate configuration key {key!r}; use each key once")
        result[key] = value
    return result


def parse_config(content):
    config = json.loads(content.decode("utf-8"), object_pairs_hook=unique_keys)
    if not isinstance(config, dict):
        raise ValueError("Configuration must be a JSON object")
    return config


def validate_project_name(name):
    if name == "all":
        raise ValueError("Project name 'all' is reserved; choose a different name")
    if not name or not all(char.isalnum() or char in "-_" for char in name):
        raise ValueError(f"Invalid project name {name!r}; use letters, digits, '-' or '_'")


def resolve_path(value, directory, key):
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ValueError(f"{key} must be a nonempty path")
    return (directory / Path(value).expanduser()).resolve()


def percentage(value, key, maximum):
    error = f"{key} must be a percentage from 0 to {maximum:g}"
    try:
        if isinstance(value, bool):
            raise ValueError
        number = float(value)
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError(error) from exc
    if not 0 <= number <= maximum:
        raise ValueError(error)
    return number


def worker_count(value, key, maximum):
    error = f"{key} must be an integer from 1 to {maximum}"
    try:
        count = int(value)
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError(error) from exc
    if isinstance(value, bool) or not 1 <= count <= maximum or isinstance(value, float) and value != count:
        raise ValueError(error)
    return count


def validate_config(raw, path):
    config = {**DEFAULTS, **raw}
    config["policy"] = (
        resolve_path(raw["policy"], path.parent, "policy") if "policy" in raw else DEFAULT_POLICY
    )
    config["runs"] = resolve_path(config.get("runs"), path.parent, "runs")
    projects = config.get("projects")
    if not isinstance(projects, dict) or not projects:
        raise ValueError("Configure at least one project in the projects object")
    config["projects"] = {}
    for name, root in projects.items():
        validate_project_name(name)
        config["projects"][name] = (
            None if root in (None, "") else resolve_path(root, path.parent, f"Project {name!r} root")
        )

    if "miner" in config:
        if "sleepytoken" in config:
            raise ValueError("Configure either miner or sleepytoken")
        config["miner"] = resolve_path(config["miner"], path.parent, "miner")
    else:
        config["sleepytoken"] = SleepytokenSource.from_config(
            config.get("sleepytoken", {}), config["projects"], path.parent
        )
    config["freellmapi_review_routes"] = validate_routes(
        config.get("freellmapi_review_routes", DEFAULT_ROUTES)
    )
    config["auto_revision"] = config.get("auto_revision", False)
    if not isinstance(config["auto_revision"], bool):
        raise ValueError("auto_revision must be a boolean")
    metadata = config.get("task_metadata", {})
    if not isinstance(metadata, dict) or any(
        key not in projects or not isinstance(value, str) or not value.strip()
        for key, value in metadata.items()
    ):
        raise ValueError("task_metadata must map configured project keys to file paths")
    config["task_metadata"] = {
        key: resolve_path(value, path.parent, "task_metadata") for key, value in metadata.items()
    }

    if config["research_provider"] not in ("gemini", "agy"):
        raise ValueError("research_provider must be gemini or agy")
    workflow_stages(config["planning_provider"], config["review_provider"])
    allowed = config.get("freellmapi_review_projects", [])
    if not isinstance(allowed, list) or any(not isinstance(p, str) or p not in projects for p in allowed):
        raise ValueError("freellmapi_review_projects must list configured project keys")
    if len(set(allowed)) != len(allowed):
        raise ValueError("freellmapi_review_projects must list each project only once")
    limit = config["claude_review_limit"]
    if limit is not None and ((not isinstance(limit, int) or isinstance(limit, bool)) or limit < 0):
        raise ValueError("claude_review_limit must be a nonnegative integer or null")
    reasoning = config.get("codex_reasoning", {})
    if not isinstance(reasoning, dict) or any(effort not in EFFORTS for effort in reasoning.values()):
        raise ValueError("codex_reasoning must map stages to " + ", ".join(EFFORTS))
    if not isinstance(config.get("models", {}), dict):
        raise ValueError("models must be an object")
    if not isinstance(config["strict_weekly_quota"], bool):
        raise ValueError("strict_weekly_quota must be true or false")
    config["codex_reserve"] = percentage(config["codex_reserve"], "codex_reserve", 100)
    buffer_limit = 100 - config["codex_reserve"]
    config["quota_buffer"] = percentage(
        config["quota_buffer"], "quota_buffer (100 minus codex_reserve)", buffer_limit
    )
    config["parallel_tasks"] = worker_count(config["parallel_tasks"], "parallel_tasks", 8)
    config["gemini_workers"] = worker_count(config["gemini_workers"], "gemini_workers", 4)
    return config


def read_config(path):
    return validate_config(parse_config(path.read_bytes()), path)


def validate_setup_paths(config):
    miner = str(config["miner"]) if "miner" in config else config["sleepytoken"].executable
    if not shutil.which(miner):
        raise ValueError(f"miner must point to an executable Sleepytoken launcher: {miner}")
    policy = config["policy"]
    if not policy.is_file() or not os.access(policy, os.R_OK):
        raise ValueError(f"policy must point to a readable Gemini policy file: {policy}")
    runs = config["runs"]
    anchor = next((path for path in (runs, *runs.parents) if path.exists()), runs)
    if not anchor.is_dir():
        raise ValueError(f"runs must be a directory or a new path under a directory: {runs}")
    for name, root in config["projects"].items():
        if root is not None:
            marker = root / ".git"
            if not root.is_dir() or not (marker.is_dir() or marker.is_file()):
                raise ValueError(
                    f"Project {name!r} must point to a Git checkout root (with .git) or use '-' for standalone: {root}"
                )
