import json

from .core import Candidate
from .workflow import write_atomic


def load_queue(root):
    path = root / "queue.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except ValueError as exc:
        raise ValueError(f"Invalid task queue: {path}") from exc

    if (
        not isinstance(data, dict)
        or (not isinstance(data.get("schema"), int) or isinstance(data.get("schema"), bool))
        or data["schema"] != 1
        or not isinstance(data.get("tasks"), list)
    ):
        raise ValueError(f"Unsupported task queue format: {path}")

    candidates = []
    seen = set()
    for record in data["tasks"]:
        if not isinstance(record, dict):
            raise ValueError(f"Invalid task queue record: {path}")
        project, title = record.get("project"), record.get("text")
        if (
            not isinstance(project, str)
            or not project
            or project == "all"
            or not all(c.isalnum() or c in "-_" for c in project)
            or not isinstance(title, str)
            or not title.strip()
        ):
            raise ValueError(f"Invalid task queue record: {path}")
        candidate = Candidate(project, title)
        identity = (project, candidate.key)
        if record.get("key") != candidate.key or identity in seen:
            raise ValueError(f"Invalid or duplicate task queue ID: {path}")
        seen.add(identity)
        candidates.append(candidate)
    return candidates


def save_queue(root, candidates):
    records = [{"project": task.project, "text": task.text, "key": task.key} for task in candidates]
    write_atomic(root / "queue.json", json.dumps({"schema": 1, "tasks": records}, indent=2) + "\n")
