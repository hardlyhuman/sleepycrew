# SleepyCrew

**Built on top of [Sleepytoken](https://github.com/erkamyaman/sleepytoken) by Erkam Yaman.** [Upstream credit](ACKNOWLEDGMENTS.md) · [Sleepytoken MIT notice](LICENSE.sleepytoken) · [Security checklist](docs/THREAT_MODEL.md#security-checklist)

SleepyCrew takes ideas from Sleepytoken or a queue you approve, then coordinates your local AI CLIs. It saves the plan, research, proposed changes and review for each task. You decide which patches to integrate. The CLI never pushes or merges a patch.

## Try it offline

Use macOS or Linux with Git and Python 3.9 or later. The demo uses a temporary Git repository and simulated providers. It needs no model accounts, project configuration or network connection.

```sh
git clone https://github.com/hardlyhuman/sleepycrew.git
cd sleepycrew
./crew demo
```

Open the printed report and inspect the greeting change in the task directory. Run an offline benchmark in a new output directory to compare serial and parallel execution, stage latency and cancellation.

```sh
./crew benchmark --tasks 8 --repetitions 3 --output-dir runs/benchmark-example
```

## Run a project

Install [Sleepytoken](https://github.com/erkamyaman/sleepytoken#readme) separately for idea discovery. The native adapter targets Sleepytoken v1.1.0. Install and sign in to the providers you choose.

| Stage | Provider | Saved output |
| --- | --- | --- |
| Plan | Claude Code or read-only Codex | PLAN.md with a public research question |
| Research | Gemini via Antigravity or the supported Gemini CLI | RESEARCH.md with an evidence register |
| Implement | Codex in a snapshot of committed HEAD | IMPLEMENTATION.md, CHANGES.patch and CHANGES.stat |
| Review | Claude Code or approved FreeLLMAPI routes | REVIEW.md and a verdict |

Run `./crew setup --preview` to check settings without saving. Run `./crew setup` to save a private configuration. You can also copy [config.example.json](config.example.json) to `config.local.json` and set the repository paths in both `projects` and `sleepytoken.project_map`. Relative paths start at the config file's parent directory.

```sh
./crew doctor
./crew ideas --project example
./crew run --project example --max-tasks 2 --for 2h --dry-run
./crew quota
```

Check the preview, provider access and [threat model](docs/THREAT_MODEL.md) before live execution. The doctor checks local versions, help flags and authentication indicators. A successful check cannot guarantee model access. The examples below use your configured accounts and can consume quota.

```sh
./crew run --project example --max-tasks 2 --for 2h --execute
./crew resume latest --for 1h --execute
```

The run deadline is an upper bound. Work stops when the selected tasks finish, an error pauses a stage, or the deadline expires. `--until 07:30` means the next occurrence in local time. On macOS, SleepyCrew uses caffeinate when available. Keep the laptop awake.

## Plan the work

- **Research only.** Add `--workflow research-only` to skip implementation. Your configured planner and reviewer still run. A Codex planner uses read-only access and the same quota guard. Resume preserves the saved mode. A research approval leaves the full implementation eligible.
- **One task.** Use `./crew run --project example --task "Add a parser regression test" --dry-run` or select a mined ID with `--idea`.
- **Queue.** Approve tasks with the commands below. The queue is stored under the configured runs directory. A preview never runs a provider. Completed reviews are skipped. Removing a task keeps its history and prevents its queued run from resuming until you approve it again.
- **Priority and dependencies.** Follow the [migration guide](docs/TASKS.md) to add a JSON file alongside existing Markdown ideas. Approval satisfies a scheduling dependency. It never puts the first task’s patch into the next task’s snapshot.

```sh
./crew queue add --project example "Test the empty input case"
./crew queue list --project example
./crew run --queue --project example --max-tasks 1 --dry-run
# Replace TASK_ID with the ID printed by queue list.
./crew queue remove --project example TASK_ID
```

The native adapter reads up to 100 ideas from the shared feed and skips unmapped repositories. Map the paths exactly as Sleepytoken reports them. `sleepytoken.unassigned_project` can route ideas without a repository to a standalone project with a null root. A legacy project launcher can instead be configured with `miner`. It must support `project PROJECT ideas --json --limit N` and `status --json`. Configure one source at a time.

## Inspect the results

```sh
./crew runs
./crew report latest
./crew report latest --html
./crew report latest --replay
./crew inspect-patch latest --json
```

The HTML report is local and uses no remote assets. Its links point to saved artifacts. Replay reads the append-only event log and reports incomplete records. Older runs can render from their manifest without an event log. Treat reports, logs, workspaces and patches as private.

Inspection checks paths and statistics and runs Git’s patch check in a temporary index against the recorded base. For an individual file, use `./crew inspect-patch change.patch --repo /path/to/repo --base FULL_COMMIT_SHA`. Review the full diff and test it in a disposable checkout before integration. A clean patch check only establishes applicability to that base.

The reviewer must return `APPROVE`, `CHANGES_REQUIRED` or `BLOCKED` on the first line. Even an approved patch can contain errors. Use `./crew resume latest --reviews-only --for 2h --execute` to complete unfinished reviews when earlier stages have finished.

## Providers and limits

- The example config stops all Codex stages at **50% weekly quota remaining**. The threshold is `codex_reserve + quota_buffer`. Strict mode checks the live seven-day window before starting and during long calls, and pauses when usage is unavailable. In-flight requests and other activity can reduce the remaining allowance after a check.
- `./crew models` reads the authenticated Codex catalog. `./crew models --configure` writes supported model IDs and reasoning levels. Set `planning_provider` to `codex` for Codex planning. Use `models.codex_plan`, `models.codex_implement` and `codex_reasoning` to select each stage separately.
- Use `research_provider` set to `agy` for [Antigravity](https://antigravity.google/docs/getting-started/) and run `./crew login-gemini` if required. The legacy `gemini` adapter requires a supported authentication method. Only the extracted public query goes to research. Inspect the task for sensitive details before starting.
- The planner, implementer and reviewer can receive project data. The configured providers run under your account. A snapshot isolates edits from your source checkout, but it does not isolate the host or its credentials.
- `parallel_tasks` bounds simultaneous tasks. Gemini has a configurable worker count. Codex stages share one slot. Claude review attempts, including failures, count toward `claude_review_limit` when configured.
- `auto_revision` defaults to false. In a full workflow with Claude review, enabling it permits one Codex correction after `CHANGES_REQUIRED` and one final Claude review. A quota preflight and remaining review budget are required. Interrupted dispatches count as spent. Inspect `REVISED.patch`, `REVISION.md` and `FINAL_REVIEW.md` alongside the original files.

### Optional FreeLLMAPI reviewer

On macOS, set `review_provider` to `freellmapi`. Add only approved project keys to `freellmapi_review_projects`. Every configured route may receive the task, plan, research, implementation report, change summary and diff. Avoid confidential projects. The adapter reads the existing local gateway credential and contacts `127.0.0.1:31415` without tools.

Set `freellmapi_review_routes` to `["nemotron-ultra", "kilo-auto-free"]` for NVIDIA Nemotron 3 Ultra followed by Kilo Auto Free. Older configurations without this field retain Kilo alone. Each route gets up to 180 seconds within the remaining deadline. Kilo responses stream to accommodate longer generations. Upstream first-byte and idle timeouts still apply. A timeout, invalid response or provider error can trigger fallback. Every valid verdict is final. When both routes fail, the patches stay on disk for a later resume.

### Evidence and extensions

A new research brief must include an evidence register. SleepyCrew checks claim references, URL syntax, uncertainty and verification labels offline. A verification label reflects the researcher’s assessment. Check primary sources yourself. [Example register](tests/fixtures/research/mixed.md) · [Provider adapter contract](docs/TASKS.md#provider-adapter-contract)

## Install the CLI and verify a build

The checkout launcher and installed `sleepycrew` command use the same Python package. The wheel bundles the research policy and upstream notice. It has no third-party Python runtime dependencies.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
sleepycrew --version
sleepycrew demo
sleepycrew --config "$PWD/config.local.json" doctor
```

Run the tests with no subscription calls. Building distributions may download build tools.

```sh
python3 scripts/verify.py test
python3 -m pip install build ruff twine
ruff check .
python3 -m build
python3 -m twine check --strict dist/*
python3 -m venv .venv-smoke
.venv-smoke/bin/python -m pip install --no-index --no-deps --force-reinstall dist/*.whl
python3 scripts/verify.py smoke .venv-smoke/bin/sleepycrew
```

See the [changelog](CHANGELOG.md), [completed work](ROADMAP.md) and [threat model](docs/THREAT_MODEL.md).
