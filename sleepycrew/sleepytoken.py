"""Read the native Sleepytoken v1.1 idea feed."""

import json
import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Optional

from .core import Candidate
from .process import run_command

# Upstream limits the shared feed before SleepyCrew can filter by project.
FEED_LIMIT = 100


def _path(cwd, value):
    return os.path.normpath(cwd / value)


def _config_string(value, field):
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ValueError(f"{field} must be a nonempty string")
    return value


def _unique_fields(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("duplicate object field")
        result[name] = value
    return result


def _invalid_constant(_value):
    raise ValueError("nonstandard JSON constant")


def _parse_ideas(raw):
    try:
        records = json.loads(raw, object_pairs_hook=_unique_fields, parse_constant=_invalid_constant)
    except (ValueError, RecursionError) as exc:
        raise ValueError("Invalid JSON from Sleepytoken ideas") from exc
    if not isinstance(records, list):
        raise ValueError("Unexpected Sleepytoken ideas schema. Expected a JSON array")
    for index, record in enumerate(records, 1):
        error = f"Invalid Sleepytoken idea at item {index}"
        if not isinstance(record, dict):
            raise ValueError(f"{error}. Expected an object")
        text = record.get("text")
        mentions = record.get("mentions")
        last_seen = record.get("last_seen")
        locations = record.get("locations")
        repo = record.get("repo")

        if not isinstance(text, str) or not text.strip():
            raise ValueError(f"{error}. Expected nonempty text")
        if (not isinstance(mentions, int) or isinstance(mentions, bool)) or mentions < 1:
            raise ValueError(f"{error}. Expected a positive integer for mentions")
        try:
            if not isinstance(last_seen, str) or date.fromisoformat(last_seen).isoformat() != last_seen:
                raise ValueError
        except ValueError:
            raise ValueError(f"{error}. Expected last_seen in YYYY-MM-DD format") from None
        if not isinstance(locations, list) or not all(isinstance(item, str) for item in locations):
            raise ValueError(f"{error}. Expected locations to be an array of strings")
        if repo is not None and (not isinstance(repo, str) or not repo.strip() or "\0" in repo):
            raise ValueError(f"{error}. Expected repo to be a nonempty path or null")
        try:
            for value in (text, *locations, repo or ""):
                value.encode("utf-8")
        except UnicodeError:
            raise ValueError(f"{error}. Expected valid Unicode in text, locations, and repo") from None
        yield text.strip(), mentions, last_seen, tuple(locations), repo


@dataclass(frozen=True)
class SleepytokenSource:
    executable: str
    cwd: Path
    config_path: Optional[Path]
    project_map: dict[str, str]
    unassigned_project: Optional[str]

    @classmethod
    def from_config(cls, settings, projects, cwd):
        if not isinstance(settings, dict):
            raise ValueError("sleepytoken must be an object")
        cwd = cwd.absolute()
        executable = _config_string(settings.get("executable", "sleepytoken"), "sleepytoken.executable")
        if "/" in executable or executable.startswith("~"):
            executable = _path(cwd, Path(executable).expanduser())
        config_path = None
        if "config" in settings:
            value = _config_string(settings["config"], "sleepytoken.config")
            config_path = cwd / Path(value).expanduser()

        mapping = settings.get("project_map", {})
        if not isinstance(mapping, dict):
            raise ValueError("sleepytoken.project_map must map repository paths to project keys")
        project_map = {}
        for repo, project in mapping.items():
            repo = _path(cwd, Path(_config_string(repo, "sleepytoken.project_map path")).expanduser())
            if not isinstance(project, str) or project not in projects:
                raise ValueError("sleepytoken.project_map must target configured projects")
            if repo in project_map and project_map[repo] != project:
                raise ValueError("Conflicting project mappings for the same Sleepytoken repository path")
            project_map[repo] = project

        unassigned = settings.get("unassigned_project")
        if unassigned is not None and (
            not isinstance(unassigned, str) or unassigned not in projects or projects[unassigned] is not None
        ):
            raise ValueError("sleepytoken.unassigned_project must name a standalone project")
        return cls(executable, cwd, config_path, project_map, unassigned)

    def _command(self, *args, timeout):
        command = [self.executable]
        if self.config_path is not None:
            command.extend(["--config", str(self.config_path)])
        return run_command(command + list(args), "", self.cwd, timeout)

    def ideas(self, project):
        raw = self._command("ideas", "--json", "--limit", str(FEED_LIMIT), timeout=45)
        candidates = []
        for text, mentions, last_seen, locations, repo in _parse_ideas(raw):
            key = self.unassigned_project if repo is None else self.project_map.get(_path(self.cwd, repo))
            if key is not None and (project == "all" or project == key):
                candidates.append(Candidate(key, text, mentions, last_seen, locations))
        return candidates

    def status(self):
        return self._command("status", "--json", timeout=30)
