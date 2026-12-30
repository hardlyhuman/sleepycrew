import argparse
import fcntl
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

from . import __version__, benchmark, freellmapi_review
from .antigravity import (
    agy_path,
    agy_prompt,
    build_agy_command,
    parse_agy_result,
    require_agy_auth,
    research_env,
)
from .config import read_config
from .core import (
    FULL,
    RESEARCH_ONLY,
    WORKFLOWS,
    Candidate,
    build_command,
    parse_duration,
    select_candidates,
    workflow_stages,
)
from .doctor import show_doctor
from .events import replay_report
from .gemini_setup import prepare_research_workspace, require_auth
from .models import catalog, choose
from .patch_inspection import inspect_patch
from .process import ProcessFailure, ProviderLimit, run_command
from .queue import load_queue, save_queue
from .quota import QuotaExhausted, QuotaUnavailable, enforce_weekly, read_live_weekly
from .report import write_html_report
from .setup import run_setup
from .task_metadata import apply_metadata, select_for_run
from .workflow import TERMINAL_STATUSES, create_run, execute_run, load_manifest, write_atomic

ROOT = Path(__file__).resolve().parent.parent


def mine(cfg, project, count=20, *, all_ideas=False):
    if project != "all" and project not in cfg["projects"]:
        raise ValueError(f"Unknown project: {project}")
    if "sleepytoken" in cfg:
        ideas = cfg["sleepytoken"].ideas(project)
        result = []
        for key in cfg["projects"] if project == "all" else [project]:
            group = [item for item in ideas if item.project == key]
            if key in cfg["task_metadata"]:
                group = apply_metadata(cfg["task_metadata"][key], select_candidates(group, set(), len(group)))
            result.extend(group)
        return select_candidates(result, set(), len(result) or 1)
    keys = list(cfg["projects"]) if project == "all" else [project]
    result = []
    for key in keys:
        if key not in cfg["projects"]:
            raise ValueError(f"Unknown project: {key}")
        path = cfg["task_metadata"].get(key)
        limit = count
        while True:
            raw = run_command(
                [str(cfg["miner"]), "project", key, "ideas", "--json", "--limit", str(limit)], "", ROOT, 45
            )
            ideas = json.loads(raw)
            # A full page cannot establish that all referenced ideas were discovered.
            if (path is None and not all_ideas) or len(ideas) < limit:
                break
            if limit >= 10000:
                raise ValueError("Sleepytoken returned too many ideas to verify dependencies")
            limit *= 2
        project_candidates = []
        for item in ideas:
            title = item["text"].strip()
            if title:
                project_candidates.append(
                    Candidate(
                        key,
                        title,
                        int(item.get("mentions", 1)),
                        item.get("last_seen", ""),
                        tuple(item.get("locations", [])),
                    )
                )
        if path is not None:
            project_candidates = select_candidates(project_candidates, set(), len(project_candidates))
            project_candidates = apply_metadata(path, project_candidates)
        result.extend(project_candidates)
    return select_candidates(result, set(), len(result) or 1)


def runs(cfg, include_event_logs=False):
    root = cfg["runs"]
    return (
        sorted(
            (
                p
                for p in root.iterdir()
                if p.is_dir()
                and (
                    (p / "manifest.json").is_file() or (include_event_logs and (p / "events.jsonl").is_file())
                )
            ),
            key=lambda p: p.name,
            reverse=True,
        )
        if root.exists()
        else []
    )


def reviewed_keys(cfg, workflow=FULL):
    completed, reviewed = set(), set()
    for run in runs(cfg):
        state = load_manifest(run)
        if state["workflow"] != workflow or state.get("simulated"):
            continue
        for task in state["tasks"]:
            if task["status"] == "complete":
                completed.add(task["key"])
            if task["status"] in TERMINAL_STATUSES:
                reviewed.add(task["key"])
    return completed, reviewed


def completed_keys(cfg, workflow=FULL):
    return reviewed_keys(cfg, workflow)[1]


@contextmanager
def live_lock(root):
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".active.lock").open("a+") as active:
        try:
            fcntl.flock(active, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("Another live run or queue update is in progress") from exc
        yield


def find_run(cfg, key, include_event_logs=False):
    all_runs = runs(cfg, include_event_logs)
    if key == "latest" and all_runs:
        return all_runs[0]
    for run in all_runs:
        if run.name == key:
            return run
    raise ValueError(f"No such run: {key}")


def patch_inputs(args):
    path = Path(args.target).expanduser()
    if args.repo or path.is_file() or path.suffix in (".patch", ".diff") or len(path.parts) != 1:
        if args.task:
            raise ValueError("--task is only available for a saved run")
        repo = args.repo.expanduser().resolve() if args.repo else Path.cwd()
        return [(repo, path.absolute(), args.base, {})]

    cfg = read_config(args.config.resolve())
    run = find_run(cfg, args.target)
    if run.is_symlink() or (run / "manifest.json").is_symlink():
        raise ValueError("Run and manifest must not be symlinks")
    inputs = []
    for task in load_manifest(run)["tasks"]:
        key = task["key"]
        if args.task and args.task != key:
            continue
        directory = run / key
        patch = directory / "CHANGES.patch"
        if directory.is_symlink():
            raise ValueError(f"Task directory is a symlink for {key}")
        if not patch.exists() and not patch.is_symlink():
            continue
        source = cfg["projects"][task["project"]]
        base = task.get("base") or {}
        repo = source if source is not None else directory / "workspace"
        metadata = repo / ".git"
        if not metadata.exists():
            raise ValueError(f"Missing Git repository for task {key}")
        if source is None and (repo.is_symlink() or metadata.is_symlink() or not metadata.is_dir()):
            raise ValueError(f"Invalid standalone Git workspace for task {key}")
        recorded_sha = base.get("source_commit" if source is not None else "snapshot_commit")
        inputs.append(
            (
                repo,
                patch,
                args.base if args.base is not None else recorded_sha,
                {"run_id": run.name, "task": key},
            )
        )
    if not inputs:
        raise ValueError(
            f"No saved patch for task {args.task}" if args.task else "No saved patches in this run"
        )
    return inputs


def show_patch_inspection(result):
    if "patch" in result:
        print(f"Patch {ascii(result['patch'])}")
    if "error" in result:
        print(f"SleepyCrew: {ascii(result['error'])}", file=sys.stderr)
        return
    print(f"  Base {result['base']} (HEAD {result['head_status']})")
    for row in result["paths"]:
        path = ascii(row["path"])
        if "old_path" in row:
            path = f"{ascii(row['old_path'])} -> {path}"
        change = "binary" if row["added"] is None else f"+{row['added']} -{row['deleted']}"
        print(f"  {change}  {path}")
    stats = result["stats"]
    print(
        f"  {stats['files']} files, {stats['added']} additions, {stats['deleted']} deletions, {stats['binary']} binary"
    )
    for risk in result["risks"]:
        path = f" on {ascii(risk['path'])}" if "path" in risk else ""
        print(f"  Flagged {risk['kind']}{path}")
    check = result["check"]
    detail = f" ({ascii(check['message'])})" if "message" in check else ""
    print(f"  Check {check['status']}{detail}")


def inspect_patches(args):
    results = []
    code = 0
    try:
        for repo, patch, base, context in patch_inputs(args):
            try:
                result = inspect_patch(repo, patch, base)
                if result["check"]["status"] != "passed":
                    code = max(code, 1)
            except (OSError, ValueError, RuntimeError) as exc:
                result = {"patch": str(patch), "error": str(exc)}
                code = max(code, 1 if isinstance(exc, RuntimeError) else 2)
            results.append({**context, **result})
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, AttributeError) as exc:
        results.append({"error": str(exc)})
        code = 2
    except KeyboardInterrupt:
        results.append({"error": "Inspection interrupted"})
        code = 130
    if args.json:
        print(json.dumps({"inspections": results}, indent=2))
    else:
        for result in results:
            show_patch_inspection(result)
    return code


def budget(args):
    if args.until:
        target_time = datetime.strptime(args.until, "%H:%M").time()
        current = datetime.now()
        end = datetime.combine(current.date(), target_time)
        if end <= current:
            end += timedelta(days=1)
        return (end - current).total_seconds(), end.astimezone().isoformat(timespec="minutes")
    seconds = parse_duration(args.duration or "2h")
    return seconds, (datetime.now().astimezone() + timedelta(seconds=seconds)).isoformat(timespec="minutes")


def show_candidates(items):
    for item in items:
        details = f" · priority {item.priority}" if item.priority or item.depends_on else ""
        if item.depends_on:
            details += f" · depends on {', '.join(item.depends_on)}"
        print(f"  {item.key}  [{item.project}] {item.text}{details}")


def check_weekly(cfg):
    left = enforce_weekly(read_live_weekly(), cfg["codex_reserve"], cfg["quota_buffer"])
    print(
        f"  Live weekly quota: {left:g}% left; stop threshold {cfg['codex_reserve'] + cfg['quota_buffer']:g}%",
        flush=True,
    )
    return left


def preflight(cfg, stage, task):
    if stage.agent != "codex":
        return
    if cfg["strict_weekly_quota"] or stage.name == "revise":
        check_weekly(cfg)
        return
    try:
        raw = (
            cfg["sleepytoken"].status()
            if "sleepytoken" in cfg
            else run_command([str(cfg["miner"]), "status", "--json"], "", ROOT, 30)
        )
        entry = next((a for a in json.loads(raw)["agents"] if a["name"] == "codex"), None)
    except (ProcessFailure, ValueError, KeyError, TypeError) as exc:
        raise QuotaUnavailable("Cannot read Codex quota status from Sleepytoken", stop_role=False) from exc
    if not entry or not entry["installed"]:
        raise ValueError("Codex not installed/enabled in Sleepytoken")
    left = [entry.get("left_percent"), entry.get("weekly_left_percent")]
    try:
        readable = [float(x) for x in left if x is not None]
    except (ValueError, TypeError) as exc:
        raise QuotaUnavailable("Invalid Codex quota data from Sleepytoken", stop_role=False) from exc
    if not readable:
        raise QuotaUnavailable(
            "Codex usage unknown; paused rather than spend reserved capacity", stop_role=False
        )
    if min(readable) <= cfg["codex_reserve"]:
        raise QuotaExhausted(f"Codex is at/below the {cfg['codex_reserve']:g}% reserve", stop_role=False)
    if entry.get("blocked_until"):
        blocked = datetime.fromisoformat(entry["blocked_until"])
        if blocked > datetime.now().astimezone():
            raise ProviderLimit(f"Codex rate limited until {blocked.isoformat()}")
    print(
        f"  Codex reported {min(readable):g}% left (reserve {cfg['codex_reserve']:g}%; estimate)", flush=True
    )


def require_research_auth(cfg):
    return require_agy_auth(ROOT) if cfg["research_provider"] == "agy" else require_auth()


def active_roles(cfg, workflow, reviews_only):
    stages = workflow_stages(cfg["planning_provider"], cfg["review_provider"])
    if reviews_only:
        return stages[-1:]
    if workflow == RESEARCH_ONLY:
        return tuple(stage for stage in stages if stage.name != "implement")
    return stages


def run_live(cfg, run, deadline, *, reviews_only=False):
    state = load_manifest(run)
    if state.get("simulated"):
        raise ValueError("Cannot resume simulated runs with live providers")
    if not reviews_only and any(
        t["stages"]["research"]["status"] != "complete"
        for t in state["tasks"]
        if t["status"] not in TERMINAL_STATUSES
    ):
        require_research_auth(cfg)
    active_stages = active_roles(cfg, state["workflow"], reviews_only)
    required = {s.agent for s in active_stages if s.agent in ("codex", "claude")}
    if any(s.name == "implement" for s in active_stages):
        required.add("git")
    for name in sorted(required):
        if not shutil.which(name):
            raise ValueError(f"Required executable not on PATH: {name}")
    keepawake = None
    try:
        if sys.platform == "darwin" and shutil.which("caffeinate"):
            keepawake = subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())])
        cancel = threading.Event()

        def runner(stage, prompt, cwd, timeout):
            models = cfg.get("models", {})
            role = {"revise": "implement", "final_review": "review"}.get(stage.name, stage.name)
            model = models.get(f"{stage.agent}_{role}", models.get(stage.agent))
            reasoning = cfg.get("codex_reasoning", {}).get(role) if stage.agent == "codex" else None
            last_quota = time.monotonic()

            def monitor():
                nonlocal last_quota
                if cancel.is_set():
                    raise ProcessFailure("Run interrupted")
                if (
                    stage.agent == "codex"
                    and (cfg["strict_weekly_quota"] or stage.name == "revise")
                    and time.monotonic() - last_quota >= 10
                ):
                    check_weekly(cfg)
                    last_quota = time.monotonic()

            if stage.agent == "freellmapi":
                return freellmapi_review.review(
                    prompt, cwd, timeout, monitor, routes=cfg["freellmapi_review_routes"]
                )
            if stage.agent == "gemini" and cfg["research_provider"] == "agy":
                command = build_agy_command(
                    agy_path(), cfg.get("models", {}).get("agy", "gemini-4-neon-xhigh")
                )
                raw = run_command(
                    command,
                    agy_prompt(prompt),
                    cwd,
                    timeout,
                    env=research_env(),
                    monitor=monitor,
                    poll_interval=2,
                )
                return parse_agy_result(raw)
            return run_command(
                build_command(stage, cfg["policy"], model, reasoning),
                prompt,
                cwd,
                timeout,
                monitor=monitor,
                poll_interval=2,
            )

        complete = execute_run(
            run,
            lambda project: cfg["projects"][project],
            runner,
            deadline,
            lambda stage, task: preflight(cfg, stage, task),
            parallel_tasks=cfg["parallel_tasks"],
            gemini_workers=cfg["gemini_workers"],
            cancel_event=cancel,
            stages=active_stages,
            claude_review_limit=cfg.get("claude_review_limit"),
            freellmapi_review_projects=cfg.get("freellmapi_review_projects", []),
            auto_revision=cfg["auto_revision"],
            reviews_only=reviews_only,
        )
    finally:
        if keepawake and keepawake.poll() is None:
            keepawake.terminate()
            keepawake.wait()
    print(f"Report: {run / 'REPORT.md'}")
    return 0 if complete else 2


def show_routing(cfg, reviews_only=False, workflow=FULL):
    stages = active_roles(cfg, workflow, reviews_only)
    print(" → ".join(f"{s.agent}:{s.name}" for s in stages))
    if workflow == FULL and not reviews_only and cfg["auto_revision"] and cfg["review_provider"] == "claude":
        print("Auto revision: one Codex fix and one final Claude review after CHANGES_REQUIRED")
    for stage in stages:
        if stage.agent == "codex":
            model = cfg.get("models", {}).get(
                f"codex_{stage.name}", cfg.get("models", {}).get("codex", "CLI default")
            )
            effort = cfg.get("codex_reasoning", {}).get(stage.name, "default")
            print(f"  Codex {stage.name}: {model} · reasoning {effort}")
    if cfg["review_provider"] == "freellmapi":
        routes = " → ".join(freellmapi_review.ROUTES[r][2] for r in cfg["freellmapi_review_routes"])
        print(
            f"FreeLLMAPI review: {routes} · {freellmapi_review.REQUEST_TIMEOUT}s/attempt · approved projects: {', '.join(cfg.get('freellmapi_review_projects', [])) or 'none'} · no tools"
        )
    elif cfg.get("claude_review_limit") is not None:
        print(
            f"Claude review budget: {cfg['claude_review_limit']} attempts total per run (unreviewed patches retained)"
        )
    if cfg["strict_weekly_quota"] and (workflow == FULL or any(s.agent == "codex" for s in stages)):
        print(
            f"Weekly guard: stop all Codex stages at {cfg['codex_reserve'] + cfg['quota_buffer']:g}% remaining; fail closed if unavailable"
        )


def add_run_options(parser):
    parser.add_argument(
        "--workflow",
        choices=WORKFLOWS,
        help="Workflow for a new run (default: full) or confirmation of the saved workflow on resume",
    )
    g = parser.add_mutually_exclusive_group()
    g.add_argument("--for", dest="duration", help="Total time, e.g. 2h or 45m")
    g.add_argument("--until", help="Local stop time HH:MM (next occurrence)")
    g = parser.add_mutually_exclusive_group()
    g.add_argument("--execute", action="store_true", help="Explicitly call paid/subscription agents")
    g.add_argument("--dry-run", action="store_true", help="Preview only (default)")


def queue_entries(cfg, project, workflow=FULL):
    candidates = [task for task in load_queue(cfg["runs"]) if project == "all" or task.project == project]
    if not candidates:
        return []

    wanted = {(task.project, task.key) for task in candidates}
    finished = {}
    unfinished = {}
    for run in runs(cfg):
        state = load_manifest(run)
        if state["workflow"] != workflow or state.get("simulated"):
            continue
        for task in state["tasks"]:
            identity = task["project"], task["key"]
            if identity not in wanted:
                continue
            if task["status"] in TERMINAL_STATUSES:
                finished.setdefault(identity, (task["status"], run))
            elif state.get("queued") is True:
                unfinished.setdefault(identity, (task["status"], run))

    entries = []
    for task in candidates:
        identity = task.project, task.key
        status, run = finished.get(identity) or unfinished.get(identity, ("pending", None))
        entries.append((task, status, run))
    return entries


def show_queue(entries):
    for task, status, run in entries:
        saved = f" · {run.name}" if run else ""
        print(f"  {task.key}  [{task.project}] {status} · {task.text}{saved}")


def queue_command(cfg, args):
    project = args.project
    if args.queue_command == "list":
        entries = queue_entries(cfg, project)
        if entries:
            show_queue(entries)
        else:
            print("No tasks in the selected queue.")
        return 0

    if project == "all":
        raise ValueError("Queue additions and removals require a single project")
    root = cfg["runs"]
    if args.queue_command == "add" and (project not in cfg["projects"] or not args.text.strip()):
        raise ValueError("Queue additions require a configured project and nonempty text")
    with live_lock(root):
        candidates = load_queue(root)
        if args.queue_command == "add":
            task = Candidate(project, args.text.strip())
            if any(item.project == project and item.key == task.key for item in candidates):
                print(f"Already queued: {task.key} [{project}]")
                return 0
            save_queue(root, [*candidates, task])
            print(f"Queued: {task.key} [{project}]")
        else:
            remaining = [task for task in candidates if (task.project, task.key) != (project, args.id)]
            if len(remaining) == len(candidates):
                raise ValueError(f"No queued task {args.id} in project {project}")
            save_queue(root, remaining)
            print(f"Removed: {args.id} [{project}]")
    return 0


def run_queued(cfg, args, deadline, end):
    workflow = args.workflow or FULL
    if args.repeat:
        raise ValueError("--repeat cannot be used with --queue")
    if args.project != "all" and args.project not in cfg["projects"]:
        raise ValueError(f"Unknown project: {args.project}")
    entries = [
        (task, status, run)
        for task, status, run in queue_entries(cfg, args.project, workflow)
        if task.project in cfg["projects"] and status not in TERMINAL_STATUSES
    ][: args.max_tasks]
    print(f"Queue · {'LIVE' if args.execute else 'DRY RUN'} · deadline {end}")
    if not entries:
        print("No eligible queued tasks.")
        return 0
    show_routing(cfg, workflow=workflow)
    show_queue(entries)
    if not args.execute:
        print("No agents started. Add --execute to run.")
        return 0
    for task, _, run in entries:
        if time.monotonic() >= deadline:
            return 2
        if run is None:
            run = create_run(cfg["runs"], [task], workflow, queued=True)
        print(f"Run directory: {run}")
        result = run_live(cfg, run, deadline)
        if result:
            return result
    return 0


def dispatch_run(cfg, args, deadline, end):
    if args.command == "resume":
        run = find_run(cfg, args.run_id)
        state = load_manifest(run)
        workflow = state["workflow"]
        if args.workflow is not None and args.workflow != workflow:
            raise ValueError(f"Cannot resume {workflow} run with --workflow {args.workflow}")
        if args.execute and state.get("queued") is True:
            task = state["tasks"][0]
            if task["status"] in TERMINAL_STATUSES:
                print(f"Queued task {task['key']} is {task['status']}.")
                return 0
            if task["project"] not in cfg["projects"]:
                raise ValueError(f"Unknown project: {task['project']}")
            entry = next(
                (
                    item
                    for item in queue_entries(cfg, task["project"], workflow)
                    if item[0].key == task["key"]
                ),
                None,
            )
            if entry is None:
                raise ValueError(f"Task {task['key']} has been removed from the queue")
            _, status, saved_run = entry
            if status in TERMINAL_STATUSES:
                print(f"Queued task {task['key']} is {status}.")
                return 0
            if saved_run != run:
                raise ValueError("Use run --queue to resume the approved task")
        print(f"Resume {run.name} · workflow {workflow} · deadline {end}")
        show_routing(cfg, args.reviews_only, workflow)
        for task in state["tasks"]:
            print(
                f"  [{task['project']}] {task['status']} · "
                + ", ".join(k + ":" + v["status"] for k, v in task["stages"].items())
            )
        return run_live(cfg, run, deadline, reviews_only=args.reviews_only) if args.execute else 0

    if not 1 <= args.max_tasks <= 20:
        raise ValueError("--max-tasks must be 1..20")
    if args.queue:
        return run_queued(cfg, args, deadline, end)
    workflow = args.workflow or FULL
    if args.task is not None:
        if args.project not in cfg["projects"] or not args.task.strip():
            raise ValueError("--task needs a valid single project and nonempty text")
        manual = Candidate(args.project, args.task.strip())
        candidates = mine(cfg, args.project) if args.project in cfg["task_metadata"] else []
        target = manual.key
        for index, candidate in enumerate(candidates):
            if candidate.key == target:
                candidates[index] = replace(candidate, text=manual.text)
                break
        else:
            candidates = [manual]
    else:
        candidates = mine(cfg, args.project)
        target = args.idea or None
        if target and not any(c.key == target for c in candidates):
            raise ValueError("Idea not found in selected project")
    completed, reviewed = (set(), set()) if args.repeat else reviewed_keys(cfg, workflow)
    selected = select_for_run(candidates, completed, reviewed, args.max_tasks, target)
    print(
        f"SleepyCrew {__version__} · {'LIVE' if args.execute else 'DRY RUN'} · workflow {workflow} · deadline {end}"
    )
    show_routing(cfg, workflow=workflow)

    if workflow == FULL:
        print(f"Pipeline: {cfg['parallel_tasks']} task slots · Gemini {cfg['gemini_workers']} · Codex 1")
    show_candidates(selected)
    if not selected:
        print(
            "No eligible ideas."
            if candidates
            else "No ideas. Add an unchecked item to the project's IDEAS.md or use --task."
        )
        return 0
    if target and all(c.key != target for c in selected):
        print(f"Requested idea {target} is waiting for prerequisites outside this selection.")
    if not args.execute:
        print("No agents started. Add --execute to run.")
        return 0
    with live_lock(cfg["runs"]):
        if not args.repeat:
            _, already_reviewed = reviewed_keys(cfg, workflow)
            if any(item.key in already_reviewed for item in selected):
                raise ValueError("Task completion changed during preview. Run selection again.")
        require_research_auth(cfg)
        run = create_run(cfg["runs"], selected, workflow)
        print(f"Run directory: {run}")
        return run_live(cfg, run, deadline)


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="sleepycrew", description="Role-based project workflow using Sleepytoken ideas"
    )
    parser.add_argument("--version", action="version", version=__version__)
    # A wheel installation must never write local settings into site-packages.
    config_root = ROOT if (ROOT / "crew").is_file() and (ROOT / "pyproject.toml").is_file() else Path.cwd()
    parser.add_argument("--config", type=Path, default=config_root / "config.local.json")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("demo", help="Run the pipeline offline with simulated providers")
    p = sub.add_parser("setup", help="Set up local configuration and projects")
    p.add_argument("--preview", action="store_true", help="Review the proposed configuration without saving")
    sub.add_parser("doctor", help="Check local dependencies and project sources")
    sub.add_parser("quota", help="Read live Codex seven-day quota without inference")
    p = sub.add_parser("models", help="Inspect the authenticated CLI model catalog without inference")
    p.add_argument(
        "--configure",
        action="store_true",
        help="Pin advertised models and supported reasoning in local config; may select CLI default",
    )
    sub.add_parser("login-gemini", help="Open an isolated interactive Gemini CLI for Google sign-in")
    p = sub.add_parser("ideas", help="Read ranked ideas without launching an agent")
    p.add_argument("--project", default="all")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--limit", type=int, default=20)
    g.add_argument("--all", dest="all_ideas", action="store_true", help="List all matching ideas")
    p = sub.add_parser("queue", help="Manage locally approved tasks")
    queue_sub = p.add_subparsers(dest="queue_command", required=True)
    p = queue_sub.add_parser("add", help="Approve a task for one project")
    p.add_argument("--project", required=True)
    p.add_argument("text", help="Task text")
    p = queue_sub.add_parser("list", help="List queued tasks and their saved status")
    p.add_argument("--project", default="all")
    p = queue_sub.add_parser("remove", help="Remove a task by ID and keep its run history")
    p.add_argument("--project", required=True)
    p.add_argument("id", help="Stable task ID from queue list")
    p = sub.add_parser("run", help="Preview or execute selected tasks")
    p.add_argument("--project", default="all")
    p.add_argument("--max-tasks", type=int, default=2)
    g = p.add_mutually_exclusive_group()
    g.add_argument("--task", help="Manually approved task (requires one project)")
    g.add_argument("--idea", help="Stable idea ID from ideas")
    g.add_argument("--queue", action="store_true", help="Use the approved task queue")
    p.add_argument("--repeat", action="store_true", help="Allow previously reviewed ideas")
    add_run_options(p)
    p = sub.add_parser("resume", help="Resume an interrupted run")
    p.add_argument("run_id", nargs="?", default="latest")
    p.add_argument(
        "--reviews-only", action="store_true", help="Resume only unfinished reviews with complete inputs"
    )
    add_run_options(p)
    p = sub.add_parser("report", help="Show saved report")
    p.add_argument("run_id", nargs="?", default="latest")
    group = p.add_mutually_exclusive_group()
    group.add_argument(
        "--replay", action="store_true", help="Rebuild the report from the local run event log"
    )
    group.add_argument("--html", action="store_true", help="Write an offline REPORT.html for the saved run")
    sub.add_parser("runs", help="List local run IDs")
    p = sub.add_parser("inspect-patch", help="Check saved patches against a committed base")
    p.add_argument("target", metavar="RUN_ID_OR_PATCH", help="Run ID, latest, or a patch file")
    p.add_argument("--task", help="Inspect one task key from a saved run")
    p.add_argument(
        "--repo", type=Path, help="Git repository for a patch file (defaults to the current directory)"
    )
    p.add_argument("--base", help="Full commit SHA (required for a patch file, overrides a saved base)")
    p.add_argument("--json", action="store_true", help="Print inspection results as JSON")
    benchmark.add_arguments(
        sub.add_parser("benchmark", help="Measure the workflow with offline fake providers")
    )
    args = parser.parse_args(argv)
    if args.command == "inspect-patch":
        return inspect_patches(args)
    try:
        if args.command == "benchmark":
            return benchmark.run_benchmark(args)
        if args.command == "demo":
            from .demo import run_demo

            return run_demo()
        args.config = args.config.expanduser()
        if args.command == "setup":
            return run_setup(args.config, args.preview)
        cfg = read_config(args.config.resolve())
        if (
            args.command in ("run", "resume")
            and args.execute
            and not getattr(args, "reviews_only", False)
            and not cfg["policy"].is_file()
        ):
            raise ValueError(f"Gemini research policy missing; refusing to run: {cfg['policy']}")
        if args.command == "login-gemini":
            if cfg["research_provider"] == "agy":
                return subprocess.call([agy_path(), "login"], env=research_env())
            if not cfg["policy"].is_file():
                raise ValueError("Gemini research policy missing")
            cwd = prepare_research_workspace(cfg["runs"] / ".gemini-login")
            print(
                "Choose Sign in with Google using the account that has your Gemini subscription. Exit Gemini after sign-in.",
                flush=True,
            )
            return subprocess.call(
                [
                    "gemini",
                    "--skip-trust",
                    "--extensions",
                    "none",
                    "--approval-mode",
                    "plan",
                    "--allowed-mcp-server-names",
                    "__sleepycrew_no_mcp__",
                    "--policy",
                    str(cfg["policy"]),
                ],
                cwd=cwd,
            )
        if args.command == "models":
            entries = catalog()
            for entry in entries:
                print(
                    f"  {entry['model']} ({entry['display']}) · {', '.join(entry['efforts'])}"
                    + (" · default" if entry["default"] else "")
                )
            if args.configure:
                path = args.config.resolve()
                raw = json.loads(path.read_text(encoding="utf-8"))
                models = raw.setdefault("models", {})
                reasoning = raw.setdefault("codex_reasoning", {})
                for stage in ("plan", "implement"):
                    if stage == "plan" and cfg["planning_provider"] != "codex":
                        continue
                    wanted = models.get(f"codex_{stage}", models.get("codex"))
                    effort = reasoning.get(stage, "xhigh" if stage == "plan" else "high")
                    selected, actual = choose(entries, stage, wanted, effort)
                    print(f"  {stage}: {wanted or 'CLI default'} → {selected} · {effort} → {actual}")
                    models[f"codex_{stage}"] = selected
                    reasoning[stage] = actual
                write_atomic(path, json.dumps(raw, indent=2) + "\n")
                print("Updated model IDs/effort only. Weekly quota and review settings unchanged.")
            return 0
        if args.command == "quota":
            left = read_live_weekly()
            threshold = cfg["codex_reserve"] + cfg["quota_buffer"]
            print(
                f"Weekly Codex remaining: {left:g}% · reserve {cfg['codex_reserve']:g}% · stop threshold {threshold:g}%"
            )
            return 0 if left > threshold else 2
        if args.command == "doctor":
            return show_doctor(cfg, ROOT)
        if args.command == "ideas":
            if not 1 <= args.limit <= 100:
                raise ValueError("--limit must be 1..100")
            candidates = mine(cfg, args.project, args.limit, all_ideas=args.all_ideas)
            if not args.all_ideas:
                candidates = candidates[: args.limit]
            if not candidates:
                print("No ideas. Add an unchecked item to the project's IDEAS.md or use --task.")
            show_candidates(candidates)
            return 0
        if args.command == "queue":
            return queue_command(cfg, args)
        if args.command == "runs":
            for run in runs(cfg):
                print(run.name, " ".join(t["status"] for t in load_manifest(run)["tasks"]))
            return 0
        if args.command == "report":
            run = find_run(cfg, args.run_id, include_event_logs=args.replay)
            if args.html:
                print(write_html_report(run))
            elif args.replay:
                report, warnings = replay_report(run)
                for warning in warnings:
                    print(f"SleepyCrew: {warning}", file=sys.stderr)
                print(report, end="")
            else:
                print((run / "REPORT.md").read_text())
            return 0
        seconds, end = budget(args)
        deadline = time.monotonic() + seconds
        needs_lock = args.execute and (args.command == "resume" or args.queue)
        with live_lock(cfg["runs"]) if needs_lock else nullcontext():
            return dispatch_run(cfg, args, deadline, end)
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        print(f"SleepyCrew: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
