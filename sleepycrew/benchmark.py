"""Run the task pipeline with deterministic local providers."""

import json
import math
import platform
from difflib import unified_diff
from hashlib import sha256
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from threading import Event, Lock
from time import perf_counter_ns, sleep

from . import __version__
from .core import STAGES, Candidate
from .evidence import simulated_brief
from .workflow import create_run, execute_run, load_manifest, write_atomic

STAGE_NAMES = tuple(stage.name for stage in STAGES)
TASK_STATUSES = ("complete", "needs_review", "paused", "pending")
REVIEW_REQUIRED_EVERY = 4


def add_arguments(parser):
    parser.add_argument("--output-dir", type=Path, required=True, help="New directory for both reports")
    parser.add_argument("--tasks", type=int, default=8, help="Tasks per trial (at least 2)")
    parser.add_argument("--seed", type=int, default=0, help="Synthetic workload seed")
    parser.add_argument("--parallel-tasks", type=int, default=4, choices=range(2, 9))
    parser.add_argument("--gemini-workers", type=int, default=2, choices=range(1, 5))
    parser.add_argument("--repetitions", type=int, default=3, help="Trials per scenario")
    parser.add_argument(
        "--cancel-after-tasks",
        type=int,
        default=1,
        help="Number of tasks to finish before reaching the cancellation stage on the next task",
    )
    parser.add_argument(
        "--cancel-stage",
        choices=STAGE_NAMES[:-1],
        default="research",
        help="Stage to save before requesting cancellation",
    )
    for stage, delay in zip(STAGE_NAMES, (5, 20, 10, 5)):
        parser.add_argument(
            f"--{stage}-ms",
            type=int,
            default=delay,
            help=f"Fake provider delay for {stage} in milliseconds (default {delay})",
        )


def workload(size, seed):
    return [Candidate("benchmark", f"Synthetic task {index} (seed {seed})") for index in range(1, size + 1)]


def latency_summary(samples_ns):
    ordered = sorted(samples_ns)
    count = len(ordered)
    return {
        "samples": count,
        "median_ms": median(ordered) / 1_000_000 if count else None,
        "p95_ms": ordered[math.ceil(0.95 * count) - 1] / 1_000_000 if count else None,
    }


def _prepare_workspace(_source, workspace):
    workspace.mkdir()
    return {"snapshot_commit": None}


def _collect_changes(workspace, _baseline, _expected_config):
    lines = (workspace / "result.txt").read_text(encoding="utf-8").splitlines(keepends=True)
    patch = "".join(unified_diff([], lines, fromfile="/dev/null", tofile="b/result.txt"))
    return patch, "result.txt | 1 +\n"


def _measure_trial(root, candidates, params, scenario, repetition):
    run = create_run(root, candidates)
    task_numbers = {candidate.key: index for index, candidate in enumerate(candidates, 1)}
    cancel = Event()
    cancel_ns = None
    samples = {name: [] for name in STAGE_NAMES}
    samples_lock = Lock()
    trigger = params["cancellation"]
    cancel_index = trigger["after_tasks"] + 1
    cancel_trial = scenario == "cancellation"
    parallel_tasks = params["parallel_tasks"] if scenario == "parallel" else 1
    gemini_workers = params["gemini_workers"]

    def runner(stage, _prompt, cwd, _timeout):
        if cancel.is_set():
            raise RuntimeError("Fake provider started after cancellation")
        delay = params["stage_delays_ms"][stage.name]
        if delay:
            sleep(delay / 1000)
        key = cwd.parent.name
        if stage.name == "plan":
            return f"PUBLIC_RESEARCH_QUERY: Synthetic benchmark task {key}"
        if stage.name == "research":
            return simulated_brief(f"Synthetic research result for {key}.")
        if stage.name == "implement":
            (cwd / "result.txt").write_text(f"Synthetic result for {key}\n", encoding="utf-8")
        if stage.name == "review":
            verdict = "APPROVE" if task_numbers[key] % REVIEW_REQUIRED_EVERY else "CHANGES_REQUIRED"
            return f"{verdict}\nSynthetic review for {key}."
        return f"Synthetic {stage.name} result for {key}."

    def stage_complete(stage, key, elapsed_ns):
        nonlocal cancel_ns
        with samples_lock:
            samples[stage.name].append(elapsed_ns)
        if cancel_trial and task_numbers[key] == cancel_index and stage.name == trigger["stage"]:
            cancel_ns = perf_counter_ns()
            cancel.set()

    started_ns = perf_counter_ns()
    finished = execute_run(
        run,
        lambda _project: None,
        runner,
        math.inf,
        parallel_tasks=parallel_tasks,
        gemini_workers=gemini_workers,
        cancel_event=cancel,
        prepare_workspace=_prepare_workspace,
        collect_changes=_collect_changes,
        on_stage_complete=stage_complete,
    )
    finished_ns = perf_counter_ns()
    elapsed_seconds = (finished_ns - started_ns) / 1_000_000_000
    counts = dict.fromkeys(TASK_STATUSES, 0)
    saved_stages = dict.fromkeys(STAGE_NAMES, 0)
    tasks = load_manifest(run)["tasks"]
    if len(tasks) != len(candidates) or finished == cancel_trial or (cancel_ns is not None) != cancel_trial:
        raise RuntimeError(f"Unexpected workflow result in {scenario} trial {repetition}")
    for index, (task, candidate) in enumerate(zip(tasks, candidates), 1):
        expected_status = "complete" if index % REVIEW_REQUIRED_EVERY else "needs_review"
        stages_completed = len(STAGES)
        if cancel_trial and index >= cancel_index:
            expected_status = "paused" if index == cancel_index else "pending"
            stages_completed = STAGE_NAMES.index(trigger["stage"]) + 1 if index == cancel_index else 0
        if task["key"] != candidate.key or task["status"] != expected_status:
            raise RuntimeError(f"Unexpected task outcome in {scenario} trial {repetition} for task {index}")
        counts[task["status"]] += 1
        for stage_index, stage in enumerate(STAGES):
            completed = stage_index < stages_completed
            expected_stage = "complete" if completed else "pending"
            has_artifact = (run / task["key"] / stage.artifact).is_file()
            if task["stages"][stage.name]["status"] != expected_stage or has_artifact != completed:
                raise RuntimeError(
                    f"Unexpected {stage.name} state in {scenario} trial {repetition} for task {index}"
                )
            saved_stages[stage.name] += int(completed)
    if any(len(samples[name]) != saved_stages[name] for name in STAGE_NAMES):
        raise RuntimeError(f"Stage samples do not match saved work in {scenario} trial {repetition}")

    return {
        "scenario": scenario,
        "repetition": repetition,
        "parallel_tasks": parallel_tasks,
        "elapsed_seconds": elapsed_seconds,
        "completed_tasks_per_second": counts["complete"] / elapsed_seconds,
        "task_counts": counts,
        "cancellation_response_ms": (finished_ns - cancel_ns) / 1_000_000 if cancel_ns is not None else None,
        "stage_latency": {name: latency_summary(values) for name, values in samples.items()},
    }


def render_markdown(report):
    params = report["parameters"]
    trigger = params["cancellation"]
    lines = ["# SleepyCrew offline benchmark", "", "| Parameter | Value |", "| --- | --- |"]
    settings = {
        "SleepyCrew": report["runtime"]["sleepycrew"],
        "Python": report["runtime"]["python"],
        "Platform": report["runtime"]["platform"],
        "Tasks per trial": params["tasks"],
        "Seed": params["seed"],
        "Workload SHA-256": f"`{report['workload_sha256']}`",
        "Parallel task slots": params["parallel_tasks"],
        "Gemini slots": params["gemini_workers"],
        "Trials per scenario": params["repetitions"],
        "Review required": f"Every {params['review_required_every']}th task",
        "Cancellation": f"After {trigger['stage']} is saved on task {trigger['after_tasks'] + 1} (one task slot)",
        **{f"{stage} delay (ms)": delay for stage, delay in params["stage_delays_ms"].items()},
    }
    lines.extend(f"| {key} | {value} |" for key, value in settings.items())
    lines.extend(
        [
            "",
            "## Trial metrics",
            "",
            "Throughput divides complete tasks by elapsed workflow seconds. Cancellation response runs from "
            "setting the cancellation event to the workflow returning.",
            "",
            "| Scenario | Trial | Task slots | Elapsed (s) | Complete tasks/s | Complete | Needs review | Paused | Pending | Cancellation (ms) |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
    )
    for trial in report["trials"]:
        values = [
            trial["scenario"],
            trial["repetition"],
            trial["parallel_tasks"],
            trial["elapsed_seconds"],
            trial["completed_tasks_per_second"],
            *(trial["task_counts"][status] for status in TASK_STATUSES),
            trial["cancellation_response_ms"],
        ]
        lines.append("| " + " | ".join(str(value) if value is not None else "—" for value in values) + " |")
    lines.extend(
        [
            "",
            "## Stage latency",
            "",
            "Timing starts after the workflow acquires a role slot and ends after it saves the completed stage. "
            "Samples include workspace setup and the simulated provider delay. The p95 uses the nearest-rank method.",
            "",
            "| Scenario | Trial | Stage | Samples | Median (ms) | p95 (ms) |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
    )
    for trial in report["trials"]:
        for stage, summary in trial["stage_latency"].items():
            values = [
                trial["scenario"],
                trial["repetition"],
                stage,
                summary["samples"],
                summary["median_ms"],
                summary["p95_ms"],
            ]
            lines.append(
                "| " + " | ".join(str(value) if value is not None else "—" for value in values) + " |"
            )
    lines.extend(
        [
            "",
            "These timings reflect local scheduling and file I/O with fake providers and a file-only workspace. "
            "The seed reproduces the inputs and expected outcomes. Timings vary between trials.",
            "",
        ]
    )
    return "\n".join(lines)


def run_benchmark(args):
    if args.tasks < 2 or not 1 <= args.cancel_after_tasks < args.tasks:
        raise ValueError(
            "Use at least two tasks and set --cancel-after-tasks between 1 and one less than --tasks"
        )
    if args.repetitions < 1:
        raise ValueError("--repetitions must be positive")
    delays = {name: getattr(args, f"{name}_ms") for name in STAGE_NAMES}
    for stage in STAGES:
        if not 0 <= delays[stage.name] < stage.minutes * 60_000:
            raise ValueError(f"--{stage.name}-ms must be nonnegative and below the stage timeout")
    params = {
        "tasks": args.tasks,
        "seed": args.seed,
        "parallel_tasks": args.parallel_tasks,
        "gemini_workers": args.gemini_workers,
        "repetitions": args.repetitions,
        "stage_delays_ms": delays,
        "cancellation": {"after_tasks": args.cancel_after_tasks, "stage": args.cancel_stage},
        "review_required_every": REVIEW_REQUIRED_EVERY,
    }
    candidates = workload(args.tasks, args.seed)
    report = {
        "schema": 1,
        "parameters": params,
        "runtime": {
            "sleepycrew": __version__,
            "python": platform.python_version(),
            "platform": platform.platform(),
        },
        "workload_sha256": sha256("\n".join(candidate.key for candidate in candidates).encode()).hexdigest(),
        "trials": [],
    }
    args.output_dir.mkdir(parents=True)
    for repetition in range(1, args.repetitions + 1):
        for scenario in ("sequential", "parallel", "cancellation"):
            with TemporaryDirectory(dir=args.output_dir) as directory:
                report["trials"].append(
                    _measure_trial(Path(directory), candidates, params, scenario, repetition)
                )
    write_atomic(args.output_dir / "benchmark.json", json.dumps(report, indent=2, allow_nan=False) + "\n")
    write_atomic(args.output_dir / "benchmark.md", render_markdown(report))
    print(f"Benchmark reports saved in {args.output_dir}")
    return 0
