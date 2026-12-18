import argparse
from datetime import datetime, timedelta
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import threading

from . import __version__
from .core import Candidate, STAGES, build_command, parse_duration, select_candidates, workflow_stages
from .process import run_command, ProcessFailure
from .quota import read_live_weekly, enforce_weekly
from .gemini_setup import auth_method,require_auth,prepare_research_workspace
from .antigravity import agy_path, require_agy_auth, build_agy_command, agy_prompt, parse_agy_result, research_env
from .workflow import create_run, execute_run, load_manifest, write_atomic
from .models import catalog, choose
from . import freellmapi_review

ROOT = Path(__file__).resolve().parent.parent

def read_config(path):
    config = json.loads(path.read_text(encoding="utf-8"))
    def resolve(value):
        p = Path(value).expanduser()
        return (p if p.is_absolute() else path.parent/p).resolve()
    config["miner"] = resolve(config["miner"])
    config["runs"] = resolve(config["runs"])
    config["policy"] = resolve(config.get("policy", "gemini-research-policy.toml"))
    config["projects"] = {key: resolve(value) if value else None for key,value in config["projects"].items()}
    if "all" in config["projects"] or not config["projects"]:
        raise ValueError("'all' is reserved; configure individual project keys")
    for key in config["projects"]:
        if not key or not all(c.isalnum() or c in "-_" for c in key):
            raise ValueError("Invalid project key")
    config["research_provider"] = config.get("research_provider","gemini")
    if config["research_provider"] not in ("gemini","agy"):
        raise ValueError("research_provider must be gemini or agy")
    config["planning_provider"] = config.get("planning_provider", "claude")
    config["review_provider"] = config.get("review_provider", "claude")
    workflow_stages(config["planning_provider"],config["review_provider"])
    allowed=config.get("freellmapi_review_projects",[])
    if not isinstance(allowed,list) or any(not isinstance(p,str) or p not in config["projects"] for p in allowed):
        raise ValueError("freellmapi_review_projects must list configured project keys")
    config["freellmapi_review_routes"] = freellmapi_review.validate_routes(
        config.get("freellmapi_review_routes", freellmapi_review.DEFAULT_ROUTES))
    limit = config.get("claude_review_limit")
    if limit is not None and (not isinstance(limit,int) or isinstance(limit,bool) or limit < 0):
        raise ValueError("claude_review_limit must be a nonnegative integer or null")
    for effort in config.get("codex_reasoning", {}).values():
        if effort not in ("minimal", "low", "medium", "high", "xhigh"):
            raise ValueError("Unsupported Codex reasoning setting")
    config["codex_reserve"] = float(config.get("codex_reserve",40))
    if not 0 <= config["codex_reserve"] <= 100:
        raise ValueError("codex_reserve must be 0-100")
    config["strict_weekly_quota"] = bool(config.get("strict_weekly_quota", False))
    config["quota_buffer"] = float(config.get("quota_buffer", 10))
    if not 0 <= config["quota_buffer"] <= 100 - config["codex_reserve"]:
        raise ValueError("Invalid weekly quota buffer")
    config["parallel_tasks"] = int(config.get("parallel_tasks",1))
    config["gemini_workers"] = int(config.get("gemini_workers",2))
    if not 1 <= config["parallel_tasks"] <= 8 or not 1 <= config["gemini_workers"] <= 4:
        raise ValueError("parallel_tasks must be 1..8 and gemini_workers 1..4")
    return config

def mine(cfg, project, count=20):
    keys = list(cfg["projects"]) if project == "all" else [project]
    result = []
    for key in keys:
        if key not in cfg["projects"]:
            raise ValueError(f"Unknown project: {key}")
        raw = run_command([str(cfg["miner"]), "project", key, "ideas", "--json", "--limit", str(count)],
                          "", ROOT, 45)
        for item in json.loads(raw):
            title = item["text"].strip()
            if title:
                result.append(Candidate(key,title,int(item.get("mentions",1)),
                                        item.get("last_seen",""),tuple(item.get("locations",[]))))
    return select_candidates(result,set(),len(result) or 1)

def runs(cfg):
    root = cfg["runs"]
    return sorted((p for p in root.iterdir() if p.is_dir() and (p/"manifest.json").is_file()),
                  key=lambda p:p.name, reverse=True) if root.exists() else []

def completed_keys(cfg):
    return {task["key"] for run in runs(cfg) for task in load_manifest(run)["tasks"]
            if task["status"] in ("complete", "needs_review")}

def find_run(cfg, key):
    all_runs = runs(cfg)
    if key == "latest" and all_runs:
        return all_runs[0]
    for run in all_runs:
        if run.name == key:
            return run
    raise ValueError(f"No such run: {key}")

def budget(args):
    if args.until:
        target_time = datetime.strptime(args.until,"%H:%M").time()
        current = datetime.now()
        end = datetime.combine(current.date(), target_time)
        if end <= current:
            end += timedelta(days=1)
        return (end-current).total_seconds(), end.astimezone().isoformat(timespec="minutes")
    seconds = parse_duration(args.duration or "2h")
    return seconds, (datetime.now().astimezone()+timedelta(seconds=seconds)).isoformat(timespec="minutes")

def show_candidates(items):
    if not items:
        print("No ideas. Add an unchecked item to the project's IDEAS.md or use --task.")
    for item in items:
        print(f"  {item.key}  [{item.project}] {item.text}")

def check_weekly(cfg):
    left = enforce_weekly(read_live_weekly(),cfg["codex_reserve"],cfg["quota_buffer"])
    print(f"  Live weekly quota: {left:g}% left; stop threshold {cfg['codex_reserve']+cfg['quota_buffer']:g}%",flush=True)
    return left

def preflight(cfg, stage, task):
    if stage.agent != "codex":
        return
    if cfg["strict_weekly_quota"]:
        check_weekly(cfg)
        return
    raw = run_command([str(cfg["miner"]), "status", "--json"], "", ROOT, 30)
    entry = next((a for a in json.loads(raw)["agents"] if a["name"] == "codex"),None)
    if not entry or not entry["installed"]:
        raise ValueError("Codex not installed/enabled in Sleepytoken")
    left = [entry.get("left_percent"), entry.get("weekly_left_percent")]
    readable = [float(x) for x in left if x is not None]
    if not readable:
        raise ValueError("Codex usage unknown; paused rather than spend reserved capacity")
    if min(readable) <= cfg["codex_reserve"]:
        raise ValueError(f"Codex is at/below the {cfg['codex_reserve']:g}% reserve")
    if entry.get("blocked_until"):
        blocked = datetime.fromisoformat(entry["blocked_until"])
        if blocked > datetime.now().astimezone():
            raise ValueError(f"Codex rate limited until {blocked.isoformat()}")
    print(f"  Codex reported {min(readable):g}% left (reserve {cfg['codex_reserve']:g}%; estimate)",flush=True)

def require_research_auth(cfg):
    return require_agy_auth(ROOT) if cfg["research_provider"]=="agy" else require_auth()

def run_live(cfg, run, seconds, *, reviews_only=False):
    cfg["runs"].mkdir(parents=True,exist_ok=True)
    if not reviews_only and not cfg["policy"].is_file():
        raise ValueError("Gemini research policy missing; refusing to run")
    if not reviews_only and any(t["stages"]["research"]["status"]!="complete"
           for t in load_manifest(run)["tasks"] if t["status"] not in ("complete","needs_review")):
        require_research_auth(cfg)
    active_stages=workflow_stages(cfg["planning_provider"],cfg["review_provider"])
    required = set() if reviews_only else {"codex","git"}
    if cfg["review_provider"] == "claude" or (not reviews_only and cfg["planning_provider"] == "claude"):
        required.add("claude")
    for name in sorted(required):
        if not shutil.which(name):
            raise ValueError(f"Required executable not on PATH: {name}")
    with (cfg["runs"]/".active.lock").open("a+") as active:
        fcntl.flock(active,fcntl.LOCK_EX|fcntl.LOCK_NB)
        keepawake = None
        try:
            if sys.platform == "darwin" and shutil.which("caffeinate"):
                keepawake=subprocess.Popen(["caffeinate","-i","-w",str(os.getpid())])
            cancel = threading.Event()
            def runner(stage,prompt,cwd,timeout):
                models = cfg.get("models",{})
                model = models.get(f"{stage.agent}_{stage.name}", models.get(stage.agent))
                reasoning = cfg.get("codex_reasoning",{}).get(stage.name) if stage.agent=="codex" else None
                last_quota = time.monotonic()
                def monitor():
                    nonlocal last_quota
                    if cancel.is_set():
                        raise ProcessFailure("Run interrupted")
                    if (stage.agent == "codex" and cfg["strict_weekly_quota"]
                            and time.monotonic()-last_quota >= 10):
                        check_weekly(cfg)
                        last_quota = time.monotonic()
                if stage.agent=="freellmapi":
                    return freellmapi_review.review(prompt,cwd,timeout,monitor,
                                                  routes=cfg["freellmapi_review_routes"])
                if stage.agent=="gemini" and cfg["research_provider"]=="agy":
                    command=build_agy_command(agy_path(),cfg.get("models",{}).get("agy","gemini-4-neon-xhigh"))
                    raw=run_command(command,agy_prompt(prompt),cwd,timeout,env=research_env(),monitor=monitor,poll_interval=2)
                    return parse_agy_result(raw)
                return run_command(build_command(stage,cfg["policy"],model,reasoning),prompt,cwd,timeout,monitor=monitor,poll_interval=2)
            complete = execute_run(run, lambda project: cfg["projects"][project],
                                   runner, time.monotonic()+seconds,
                                   lambda stage,task: preflight(cfg,stage,task),
                                   parallel_tasks=cfg["parallel_tasks"],gemini_workers=cfg["gemini_workers"],
                                   cancel_event=cancel, stages=active_stages,
                                   claude_review_limit=cfg.get("claude_review_limit"),
                                   freellmapi_review_projects=cfg.get("freellmapi_review_projects",[]),
                                   reviews_only=reviews_only)
        finally:
            if keepawake and keepawake.poll() is None:
                keepawake.terminate()
                keepawake.wait()
    print(f"Report: {run/'REPORT.md'}")
    return 0 if complete else 2

def show_routing(cfg, reviews_only=False):
    stages = workflow_stages(cfg["planning_provider"],cfg["review_provider"])
    if reviews_only:
        stages = stages[-1:]
    print(" → ".join(f"{s.agent}:{s.name}" for s in stages))
    for stage in stages:
        if stage.agent == "codex":
            model=cfg.get("models",{}).get(f"codex_{stage.name}",cfg.get("models",{}).get("codex","CLI default"))
            effort=cfg.get("codex_reasoning",{}).get(stage.name,"default")
            print(f"  Codex {stage.name}: {model} · reasoning {effort}")
    if cfg["review_provider"]=="freellmapi":
        routes = " → ".join(freellmapi_review.ROUTES[r][2] for r in cfg["freellmapi_review_routes"])
        print(f"FreeLLMAPI review: {routes} · {freellmapi_review.REQUEST_TIMEOUT}s/attempt · approved projects: {', '.join(cfg.get('freellmapi_review_projects',[])) or 'none'} · no tools")
    elif cfg.get("claude_review_limit") is not None:
        print(f"Claude review budget: {cfg['claude_review_limit']} attempts total per run (unreviewed patches retained)")
    if cfg["strict_weekly_quota"]:
        print(f"Weekly guard: stop all Codex stages at {cfg['codex_reserve']+cfg['quota_buffer']:g}% remaining; fail closed if unavailable")

def add_budget(parser):
    g=parser.add_mutually_exclusive_group()
    g.add_argument("--for",dest="duration",help="Total time, e.g. 2h or 45m")
    g.add_argument("--until",help="Local stop time HH:MM (next occurrence)")
    g=parser.add_mutually_exclusive_group()
    g.add_argument("--execute",action="store_true",help="Explicitly call paid/subscription agents")
    g.add_argument("--dry-run",action="store_true",help="Preview only (default)")

def main(argv=None):
    parser=argparse.ArgumentParser(prog="sleepycrew", description="Role-based project workflow using Sleepytoken ideas")
    parser.add_argument("--version",action="version",version=__version__)
    parser.add_argument("--config",type=Path,default=ROOT/"config.local.json")
    sub=parser.add_subparsers(dest="command",required=True)
    sub.add_parser("doctor",help="Check local dependencies and project sources")
    sub.add_parser("quota",help="Read live Codex seven-day quota without inference")
    p=sub.add_parser("models",help="Inspect the authenticated CLI model catalog without inference")
    p.add_argument("--configure",action="store_true",help="Pin advertised models and supported reasoning in local config; may select CLI default")
    sub.add_parser("login-gemini",help="Open an isolated interactive Gemini CLI for Google sign-in")
    p=sub.add_parser("ideas",help="Read ranked ideas without launching an agent")
    p.add_argument("--project",default="all")
    p.add_argument("--limit",type=int,default=20)
    p=sub.add_parser("run",help="Preview or execute a new run")
    p.add_argument("--project",default="all")
    p.add_argument("--max-tasks",type=int,default=2)
    g=p.add_mutually_exclusive_group()
    g.add_argument("--task",help="Manually approved task (requires one project)")
    g.add_argument("--idea",help="Stable idea ID from ideas")
    p.add_argument("--repeat",action="store_true",help="Allow previously reviewed ideas")
    add_budget(p)
    p=sub.add_parser("resume",help="Resume an interrupted run")
    p.add_argument("run_id",nargs="?",default="latest")
    p.add_argument("--reviews-only",action="store_true",help="Resume only unfinished reviews with complete inputs")
    add_budget(p)
    p=sub.add_parser("report",help="Show saved report")
    p.add_argument("run_id",nargs="?",default="latest")
    sub.add_parser("runs",help="List local run IDs")
    args=parser.parse_args(argv)
    try:
        cfg=read_config(args.config.resolve())
        if args.command=="login-gemini":
            if cfg["research_provider"]=="agy":
                return subprocess.call([agy_path(),"login"],env=research_env())
            if not cfg["policy"].is_file():
                raise ValueError("Gemini research policy missing")
            cwd=prepare_research_workspace(cfg["runs"]/".gemini-login")
            print("Choose Sign in with Google using the account that has your Gemini subscription. Exit Gemini after sign-in.",flush=True)
            return subprocess.call(["gemini","--skip-trust","--extensions","none",
                                    "--approval-mode","plan","--allowed-mcp-server-names","__sleepycrew_no_mcp__",
                                    "--policy",str(cfg["policy"])],cwd=cwd)
        if args.command == "models":
            entries=catalog()
            for entry in entries:
                print(f"  {entry['model']} ({entry['display']}) · {', '.join(entry['efforts'])}" + (" · default" if entry['default'] else ""))
            if args.configure:
                path=args.config.resolve()
                raw=json.loads(path.read_text(encoding="utf-8"))
                models=raw.setdefault("models",{})
                reasoning=raw.setdefault("codex_reasoning",{})
                for stage in ("plan","implement"):
                    if stage=="plan" and cfg["planning_provider"]!="codex":continue
                    wanted=models.get(f"codex_{stage}",models.get("codex"))
                    effort=reasoning.get(stage,"xhigh" if stage=="plan" else "high")
                    selected,actual=choose(entries,stage,wanted,effort)
                    print(f"  {stage}: {wanted or 'CLI default'} → {selected} · {effort} → {actual}")
                    models[f"codex_{stage}"]=selected
                    reasoning[stage]=actual
                write_atomic(path,json.dumps(raw,indent=2)+"\n")
                print("Updated model IDs/effort only. Weekly quota and review settings unchanged.")
            return 0
        if args.command == "quota":
            left=read_live_weekly()
            threshold=cfg["codex_reserve"]+cfg["quota_buffer"]
            print(f"Weekly Codex remaining: {left:g}% · reserve {cfg['codex_reserve']:g}% · stop threshold {threshold:g}%")
            return 0 if left>threshold else 2
        if args.command == "doctor":
            ok=True
            try:
                research_bin=agy_path() if cfg["research_provider"]=="agy" else shutil.which("gemini")
            except ValueError:
                research_bin=None
            for name,path in [(n,shutil.which(n)) for n in ("claude","codex","git")]+[(cfg["research_provider"],research_bin)]+[
                     ("Sleepytoken launcher",cfg["miner"] if cfg["miner"].is_file() and os.access(cfg["miner"],os.X_OK) else None),
                     ("Gemini policy",cfg["policy"] if cfg["policy"].is_file() else None)]:
                print(f"{name}: {path or 'MISSING'}")
                ok=ok and bool(path)
            for key,path in cfg["projects"].items():
                valid=path is None or (path/".git").exists()
                print(f"Project {key}: {path or 'standalone'} {'OK' if valid else 'MISSING'}")
                ok=ok and valid
            try:
                method=require_research_auth(cfg)
                print(f"Research provider: {cfg['research_provider']} · authentication configured")
            except (ValueError,RuntimeError) as exc:
                print(f"Research provider: {cfg['research_provider']} · {exc}")
                ok=False
            print("Doctor checks configuration and sign-in status, not live model inference.")
            return 0 if ok else 1
        if args.command == "ideas":
            if not 1 <= args.limit <= 100:
                raise ValueError("--limit must be 1..100")
            show_candidates(mine(cfg,args.project,args.limit)[:args.limit])
            return 0
        if args.command == "runs":
            for run in runs(cfg):
                print(run.name," ".join(t["status"] for t in load_manifest(run)["tasks"]))
            return 0
        if args.command == "report":
            print((find_run(cfg,args.run_id)/"REPORT.md").read_text())
            return 0
        seconds,end=budget(args)
        deadline=time.monotonic()+seconds
        if args.command == "resume":
            run=find_run(cfg,args.run_id)
            state=load_manifest(run)
            print(f"Resume {run.name} · deadline {end}")
            show_routing(cfg, args.reviews_only)
            for task in state["tasks"]:
                print(f"  [{task['project']}] {task['status']} · " + ", ".join(k+":"+v["status"] for k,v in task["stages"].items()))
            return run_live(cfg,run,max(0,deadline-time.monotonic()),reviews_only=args.reviews_only) if args.execute else 0
        if not 1<=args.max_tasks<=20:
            raise ValueError("--max-tasks must be 1..20")
        if args.task is not None:
            if args.project not in cfg["projects"] or not args.task.strip():
                raise ValueError("--task needs a valid single project and nonempty text")
            candidates=[Candidate(args.project,args.task.strip())]
        else:
            candidates=mine(cfg,args.project)
        if args.idea:
            candidates=[c for c in candidates if c.key==args.idea]
            if not candidates:
                raise ValueError("Idea not found in selected project")
        selected=select_candidates(candidates,set() if args.repeat else completed_keys(cfg),args.max_tasks)
        print(f"SleepyCrew {__version__} · {'LIVE' if args.execute else 'DRY RUN'} · deadline {end}")
        show_routing(cfg)

        print(f"Pipeline: {cfg['parallel_tasks']} task slots · Claude 1 · Gemini via {cfg['research_provider']} {cfg['gemini_workers']} · Codex 1")
        show_candidates(selected)
        if not selected:
            return 0
        if not args.execute:
            print("No agents started. Add --execute to run.")
            return 0
        require_research_auth(cfg)
        run=create_run(cfg["runs"],selected)
        print(f"Run directory: {run}")
        return run_live(cfg,run,max(0,deadline-time.monotonic()))
    except (OSError,ValueError,RuntimeError,KeyError,BlockingIOError) as exc:
        print(f"SleepyCrew: {exc}",file=sys.stderr)
        return 1

if __name__=="__main__":
    raise SystemExit(main())
