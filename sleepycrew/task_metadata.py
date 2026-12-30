import json
import re
from dataclasses import replace
from graphlib import CycleError, TopologicalSorter


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key {key!r}")
        result[key] = value
    return result


def validate_fields(key, priority, dependencies):
    if not isinstance(priority, int) or isinstance(priority, bool):
        raise ValueError(f"Task {key}: priority must be an integer")
    if not isinstance(dependencies, (list, tuple)):
        raise ValueError(f"Task {key}: depends_on must be an array of idea IDs")
    seen = set()
    for dependency in dependencies:
        if not isinstance(dependency, str) or not re.fullmatch(r"[0-9a-f]{16}", dependency):
            raise ValueError(f"Task {key}: invalid dependency ID {dependency!r}")
        if dependency in seen:
            raise ValueError(f"Task {key}: duplicate dependency {dependency}")
        seen.add(dependency)


def validate_graph(graph):
    for key, dependencies in graph.items():
        for dependency in dependencies:
            if dependency == key:
                raise ValueError(f"Task {key} depends on itself")
            if dependency not in graph:
                raise ValueError(f"Task {key}: unknown dependency {dependency}")
    try:
        TopologicalSorter(graph).prepare()
    except CycleError as exc:
        # Show the cycle in depends_on order, from each task to its prerequisite.
        raise ValueError("Dependency cycle: " + " -> ".join(reversed(exc.args[1]))) from exc


def apply_metadata(path, candidates):
    try:
        data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_object)
        if (
            not isinstance(data, dict)
            or set(data) != {"version", "tasks"}
            or (not isinstance(data["version"], int) or isinstance(data["version"], bool))
            or data["version"] != 1
            or not isinstance(data["tasks"], dict)
        ):
            raise ValueError("Expected version 1 and a tasks object keyed by idea ID")

        by_key = {candidate.key: candidate for candidate in candidates}
        for key, entry in data["tasks"].items():
            if key not in by_key:
                raise ValueError(f"Unknown idea ID {key!r}")
            if not isinstance(entry, dict) or entry.keys() - {"priority", "depends_on"}:
                raise ValueError(f"Task {key}: expected an object with optional priority and depends_on")
            priority = entry.get("priority", 0)
            dependencies = entry.get("depends_on", [])
            validate_fields(key, priority, dependencies)
            by_key[key] = replace(by_key[key], priority=priority, depends_on=tuple(dependencies))
        validate_graph({key: candidate.depends_on for key, candidate in by_key.items()})
        return list(by_key.values())
    except (OSError, ValueError) as exc:
        raise ValueError(f"Task metadata {path}: {exc}") from exc


def select_for_run(ranked, completed, reviewed, limit, target=None):
    if target is not None:
        by_key = {candidate.key: candidate for candidate in ranked}
        required = set()
        pending = [target]
        while pending:
            key = pending.pop()
            if key not in required and key not in reviewed:
                required.add(key)
                pending.extend(by_key[key].depends_on)
        ranked = [candidate for candidate in ranked if candidate.key in required]

    remaining = [candidate for candidate in ranked if candidate.key not in reviewed]
    available = set(completed)
    selected = []
    for _ in range(limit):
        candidate = next((c for c in remaining if available.issuperset(c.depends_on)), None)
        if candidate is None:
            break
        remaining.remove(candidate)
        remaining_dependencies = tuple(key for key in candidate.depends_on if key not in completed)
        selected.append(replace(candidate, depends_on=remaining_dependencies))
        available.add(candidate.key)
    return selected
