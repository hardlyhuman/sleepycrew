"""Interactive local configuration setup. Only a confirmed save writes a file."""

import fcntl
import json
import os
import stat
import tempfile
from pathlib import Path

from .config import (
    DEFAULTS,
    parse_config,
    validate_config,
    validate_project_name,
    validate_setup_paths,
)


def config_bytes(path):
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(mode):
        raise ValueError(f"Choose a regular configuration file, without a symlink: {path}")
    return path.read_bytes()


def yes_no(answer):
    if answer.lower() in ("yes", "y", "true"):
        return True
    if answer.lower() in ("no", "n", "false"):
        return False
    raise ValueError("Enter yes or no")


def whole_number(answer):
    try:
        return int(answer)
    except ValueError as exc:
        raise ValueError("Enter a whole number") from exc


def decimal_number(answer):
    try:
        return float(answer)
    except ValueError as exc:
        raise ValueError("Enter a number") from exc


def prompt_setting(config, key, label, parse=str):
    default = config.get(key, DEFAULTS.get(key))
    answer = input(f"{label} [{json.dumps(default)}]: ").strip()
    if answer:
        try:
            config[key] = parse(answer)
        except ValueError as exc:
            raise ValueError(f"{key}. {exc}") from exc


def collect_projects(config):
    projects = config.get("projects", {})
    if not isinstance(projects, dict):
        raise ValueError("projects must be a JSON object")
    projects = projects.copy()
    changed_roots = set()
    for name, root in projects.items():
        validate_project_name(name)
        answer = input(f"{name} root (Enter to keep, '-' for standalone) [{json.dumps(root)}]: ").strip()
        if answer:
            updated_root = None if answer == "-" else answer
            if updated_root != root:
                projects[name] = updated_root
                changed_roots.add(name)
    while True:
        name = input("New project key (Enter to finish adding projects): ").strip()
        if not name:
            break
        validate_project_name(name)
        if name in projects:
            raise ValueError(f"Project {name!r} already exists; choose a different key")
        root = input(f"{name} Git checkout root ('-' for standalone): ").strip()
        if not root:
            raise ValueError(f"Enter a Git checkout root for {name!r}, or '-' for standalone")
        projects[name] = None if root == "-" else root
    config["projects"] = projects

    allowed = config.get("freellmapi_review_projects")
    if changed_roots and isinstance(allowed, list):
        config["freellmapi_review_projects"] = [
            name for name in allowed if not isinstance(name, str) or name not in changed_roots
        ]
    if not projects:
        raise ValueError("Add at least one project")


def collect_settings(current):
    config = (
        current.copy()
        if current is not None
        else {
            **DEFAULTS,
            "miner": "",
            "codex_reserve": 50,
            "quota_buffer": 0,
            "runs": "./runs",
            "research_provider": "agy",
            "strict_weekly_quota": True,
        }
    )
    print("Press Enter to keep the value in brackets. Relative paths start at the config directory.")
    if "sleepytoken" not in config:
        prompt_setting(config, "miner", "Custom project launcher (leave blank for native sleepytoken)")
    prompt_setting(config, "runs", "Run output directory")
    if current is None:
        config.pop("policy", None)
    prompt_setting(config, "policy", "Gemini research policy override (blank for bundled policy)")
    collect_projects(config)
    if current is None and not config.get("miner"):
        config.pop("miner", None)
        config["sleepytoken"] = {
            "project_map": {root: key for key, root in config["projects"].items() if root}
        }
    prompt_setting(config, "research_provider", "Research provider (agy or gemini)")
    prompt_setting(config, "planning_provider", "Planning provider (claude or codex)")
    prompt_setting(config, "review_provider", "Review provider (claude or freellmapi)")
    if config.get("review_provider", DEFAULTS["review_provider"]) == "freellmapi":
        config.setdefault("freellmapi_review_projects", [])
        prompt_setting(
            config,
            "freellmapi_review_projects",
            "Projects approved to send patches to FreeLLMAPI (comma-separated, '-' for none)",
            lambda value: [] if value == "-" else [name.strip() for name in value.split(",")],
        )
    else:
        prompt_setting(
            config,
            "claude_review_limit",
            "Claude review attempts per run (number or null)",
            lambda value: None if value == "null" else whole_number(value),
        )
    prompt_setting(config, "strict_weekly_quota", "Require live weekly Codex quota (yes/no)", yes_no)
    prompt_setting(config, "codex_reserve", "Codex reserve percent", decimal_number)
    prompt_setting(config, "quota_buffer", "Weekly quota buffer percent", decimal_number)
    prompt_setting(config, "parallel_tasks", "Concurrent tasks (1–8)", whole_number)
    prompt_setting(config, "gemini_workers", "Concurrent research workers (1–4)", whole_number)
    return config


def save_config(path, baseline, content):
    # Serialize setup saves in the same directory without creating a lock file.
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        try:
            fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError(
                "Another setup is saving a config here. Rerun setup to review the latest values."
            ) from exc
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete=False
        ) as handle:
            temporary = Path(handle.name)
            try:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
                if config_bytes(path) != baseline:
                    raise ValueError("Config changed during setup. Rerun setup to review the latest values.")
                if baseline is None:
                    os.link(temporary, path)
                else:
                    os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
    finally:
        os.close(directory)


def run_setup(path, preview):
    path = path.parent.resolve() / path.name
    if path.name == "config.example.json":
        raise ValueError("Use config.local.json or another private config path")
    if not path.parent.is_dir():
        raise ValueError(f"Create the configuration directory before running setup: {path.parent}")
    baseline = config_bytes(path)
    current = None if baseline is None else parse_config(baseline)
    try:
        proposed = collect_settings(current)
        validate_setup_paths(validate_config(proposed, path))
        before = current or {}
        changes = {
            key: value
            for key, value in proposed.items()
            if key not in before or json.dumps(before[key]) != json.dumps(value)
        }
        if not changes:
            print(f"No configuration changes for {path}.")
            return 0
        print(f"Proposed {'new configuration' if current is None else 'configuration changes'} for {path}")
        for key, value in changes.items():
            print(f"  {key} = {json.dumps(value)}")
        if preview:
            print("Preview complete. No files written.")
            return 0
        if input("Save this local configuration? [y/N]: ").strip().lower() not in ("y", "yes"):
            print("Setup cancelled.")
            return 0
    except EOFError:
        print("Setup cancelled.")
        return 0
    except KeyboardInterrupt:
        print("\nSetup cancelled.")
        return 130

    save_config(path, baseline, json.dumps(proposed, indent=2) + "\n")
    print(f"Saved local configuration to {path}")
    return 0
