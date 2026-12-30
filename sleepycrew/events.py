"""Append-only run history and the report reconstructed from it."""

import json
import os
import re

from .core import REVISION_STAGES, STAGES

REASONS = {
    "auth_failure": "Research provider authentication failed",
    "cancelled": "Run cancelled",
    "deadline": "Run deadline reached",
    "failure": "Stage failed",
    "history_gap": "The manifest and event log diverged. Some transitions may be missing.",
    "interrupted": "An earlier invocation ended before recording the outcome",
    "invalid_data": "Stage rejected invalid data",
    "legacy_history": "Event recording started on resume. Earlier attempts are unavailable.",
    "local_io": "Local file operation failed",
    "missing_artifact": "A completed stage artifact is missing",
    "model_unavailable": "Codex model unavailable",
    "process_failure": "Agent process failed",
    "provider_limit": "Provider usage or rate limit reached",
    "quota_exhausted": "Codex quota reserve threshold reached",
    "quota_unavailable": "Codex quota data unavailable",
    "review_budget": "Claude review attempt limit reached",
    "review_unapproved": "Project is outside the FreeLLMAPI review allowlist",
    "review_unavailable": "Free review unavailable",
}


def render_report(run_name, timestamp, tasks, stage_specs, simulated=False):
    title = "SleepyCrew offline demo report" if simulated else "SleepyCrew morning report"
    research = not any(stage["name"] == "implement" for stage in stage_specs)
    report = [
        f"# {title}",
        "",
        f"Run: {run_name}",
        "Workflow: " + ("research-only" if research else "full"),
        f"Updated: {timestamp}",
        "",
    ]
    if simulated:
        report.extend(["This run uses simulated providers and a synthetic repository.", ""])
    statuses = {t["key"]: t["status"] for t in tasks}
    for task in tasks:
        report.extend(
            [
                f"## {task['project']} — {task['status']}",
                "",
                task["text"],
                "",
                f"Task directory: {task['key']}",
                "",
            ]
        )
        if task.get("base"):
            report.append(f"Source commit: {task['base'].get('source_commit') or 'standalone'}")
        for dep in task.get("depends_on", ()):
            report.append(f"- Prerequisite: {dep} ({statuses[dep]})")
        for stage in stage_specs + REVISION_SPECS:
            item = task["stages"].get(stage["name"])
            if item is None:
                continue
            report.append(
                f"- {item.get('agent', stage['agent'])} / {stage['name']}: {item['status']}"
                + (f" — {stage['artifact']}" if item["status"] == "complete" else "")
            )
            if item.get("verdict"):
                report.append(f"  - Verdict: {item['verdict']}")
            if "attempts" in item:
                report.append(f"  - Attempts: {item['attempts']}")
            if item.get("route"):
                report.append(f"  - Reviewer route: {item['route']}")
                for reason in item.get("fallback_reasons", []):
                    report.append(f"  - Fallback after {reason}")
            if item.get("error"):
                report.append(f"  - Error: {item['error']}")
        if task.get("verdict"):
            report.append(f"- Supervisor verdict: {task['verdict']}")
        if research:
            report.append("- codex / implement: not run (research-only)")
        if task["stages"].get("revise", {}).get("status") == "complete":
            report.append("- Revised patch: REVISED.patch (manual integration)")
        if not research and task["patch"]:
            report.append("- Local patch: CHANGES.patch (not applied to source)")
        report.append("")
    return "\n".join(report) + "\n"


STAGE_SPECS = [{"name": s.name, "agent": s.agent, "artifact": s.artifact} for s in STAGES]
REVISION_SPECS = [{"name": s.name, "agent": s.agent, "artifact": s.artifact} for s in REVISION_STAGES]


def task_outcome(run, task):
    return {
        "status": task["status"],
        "depends_on": task.get("depends_on", []),
        "base": {"source_commit": task["base"].get("source_commit")} if task.get("base") else None,
        "stages": {
            name: {
                key: item[key]
                for key in ("status", "agent", "attempts", "verdict", "route", "fallback_reasons")
                if key in item
            }
            for name, item in task["stages"].items()
        },
        "verdict": task.get("verdict"),
        "patch": (run / task["key"] / "CHANGES.patch").exists(),
    }


def log_segments(run):
    paths = {1: run / "events.jsonl"} if (run / "events.jsonl").exists() else {}
    for path in run.glob("events.*.jsonl"):
        match = re.fullmatch(r"events\.([1-9][0-9]*)\.jsonl", path.name)
        if match and int(match[1]) >= 2:
            paths[int(match[1])] = path
    segments = sorted(paths.items())
    if any(index != expected for expected, (index, _) in enumerate(segments, 1)):
        raise ValueError("Missing run event log segment")
    return segments


def reject_constant(value):
    raise ValueError(f"Invalid JSON constant {value}")


def read_events(run):
    records, warnings = [], []
    task_keys = set()
    stage_specs = []
    segments = log_segments(run)
    next_path = segments[-1][1] if segments else run / "events.jsonl"
    for index, path in segments:
        with path.open("rb") as stream:
            for line_number, line in enumerate(stream, 1):
                if not line.endswith(b"\n"):
                    warnings.append(f"Ignored incomplete final record in {path.name} (line {line_number}).")
                    if path == next_path:
                        next_path = run / f"events.{index + 1}.jsonl"
                    break
                try:
                    record = json.loads(line.decode("utf-8"), parse_constant=reject_constant)
                    if (
                        not isinstance(record, dict)
                        or (
                            not isinstance(record.get("schema"), int)
                            or isinstance(record.get("schema"), bool)
                        )
                        or record["schema"] != 1
                    ):
                        raise ValueError("unsupported event schema")
                    if (
                        not isinstance(record.get("seq"), int) or isinstance(record.get("seq"), bool)
                    ) or record["seq"] != len(records) + 1:
                        raise ValueError("nonconsecutive event sequence")
                    validate_event(record, stage_specs)
                    if record["transition"] == "checkpoint":
                        stage_specs = record["stage_specs"]
                        task_keys = {task["key"] for task in record["tasks"]}
                        if len(task_keys) != len(record["tasks"]):
                            raise ValueError("duplicate checkpoint task key")
                    elif record["task_key"] not in task_keys:
                        raise ValueError("event has no matching checkpoint task")
                except (ValueError, KeyError, TypeError) as exc:
                    raise ValueError(f"Invalid run event in {path.name} (line {line_number}): {exc}") from exc
                records.append(record)
    return records, warnings, next_path


def validate_outcome(task, stage_specs):
    if (
        not isinstance(task["status"], str)
        or not isinstance(task["patch"], bool)
        or not isinstance(task["stages"], dict)
    ):
        raise ValueError("invalid task outcome")
    if task["base"] is not None and not isinstance(task["base"], dict):
        raise ValueError("invalid source snapshot")
    if task["verdict"] not in (None, "APPROVE", "CHANGES_REQUIRED", "BLOCKED"):
        raise ValueError("invalid review verdict")
    for stage in stage_specs:
        item = task["stages"][stage["name"]]
        if not isinstance(item["status"], str) or ("agent" in item and not isinstance(item["agent"], str)):
            raise ValueError("invalid stage outcome")


def validate_event(record, stage_specs):
    """Check the fields used by the version 1 report."""
    transition = record["transition"]
    reason = record["reason"]
    if not isinstance(record["timestamp"], str) or (reason is not None and reason not in REASONS):
        raise ValueError("invalid event metadata")
    for key in ("attempt", "elapsed_ms"):
        value = record[key]
        if value is not None and (
            (not isinstance(value, int) or isinstance(value, bool)) or value < (1 if key == "attempt" else 0)
        ):
            raise ValueError(f"invalid {key}")
    if transition == "checkpoint":
        if not isinstance(record["run"], str) or not isinstance(record["tasks"], list):
            raise ValueError("invalid checkpoint")
        stage_specs = record["stage_specs"]
        if (
            not isinstance(stage_specs, list)
            or not stage_specs
            or any(
                not isinstance(stage[key], str)
                for stage in stage_specs
                for key in ("name", "agent", "artifact")
            )
        ):
            raise ValueError("invalid stage specifications")
        for task in record["tasks"]:
            if any(not isinstance(task[key], str) for key in ("key", "project", "text")):
                raise ValueError("invalid checkpoint task")
            validate_outcome(task, stage_specs)
    elif transition in (
        "started",
        "paused",
        "failed",
        "completed",
        "deferred",
        "snapshot",
        "finished",
        "interrupted",
    ):
        if not isinstance(record["task_key"], str) or not isinstance(record["outcome"], dict):
            raise ValueError("invalid task outcome")
        validate_outcome(record["outcome"], stage_specs)
        for key in ("stage", "agent"):
            if record[key] is not None and not isinstance(record[key], str):
                raise ValueError(f"invalid {key}")
    else:
        raise ValueError("unknown event transition")


class RunEvents:
    def __init__(self, run):
        records, _, self.path = read_events(run)
        self.seq = len(records)

    def append(
        self,
        timestamp,
        transition,
        *,
        task_key=None,
        stage=None,
        agent=None,
        attempt=None,
        elapsed_ms=None,
        reason=None,
        **data,
    ):
        record = {
            "schema": 1,
            "seq": self.seq + 1,
            "timestamp": timestamp,
            "transition": transition,
            "task_key": task_key,
            "stage": stage,
            "agent": agent,
            "attempt": attempt,
            "elapsed_ms": elapsed_ms,
            "reason": reason,
            **data,
        }
        line = json.dumps(record, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode() + b"\n"
        with self.path.open("ab") as stream:
            stream.write(line)
            stream.flush()
            os.fsync(stream.fileno())
        self.seq += 1


def replay_report(run):
    records, warnings, _ = read_events(run)
    if not records:
        detail = " " + " ".join(warnings) if warnings else ""
        raise ValueError(f"No complete run events to replay.{detail}")
    tasks = {}
    history = []
    try:
        for event in records:
            transition = event["transition"]
            reason = event["reason"]
            if transition == "checkpoint":
                tasks = {task["key"]: task.copy() for task in event["tasks"]}
                if reason:
                    warnings.append(REASONS[reason])
                simulated = event.get("simulated", False)
                run_name, stage_specs = event["run"], event["stage_specs"]
                continue
            task = tasks[event["task_key"]]
            task.update(event["outcome"])
            if transition in ("snapshot", "finished"):
                continue
            line = f"- {task['project']} / {event['task_key']} / {event['agent']} / {event['stage']}"
            if event["attempt"] is not None:
                line += f" (attempt {event['attempt']})"
            line += f" · {transition}"
            if event["elapsed_ms"] is not None:
                line += f" · {event['elapsed_ms']} ms"
            if reason:
                line += f" · {REASONS[reason]}"
            history.append(line)
        report = render_report(run_name, records[-1]["timestamp"], tasks.values(), stage_specs, simulated)
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"Invalid run history: {exc}") from exc
    if history:
        report += "\n## Stage history\n\n" + "\n".join(history) + "\n"
    return report, warnings
