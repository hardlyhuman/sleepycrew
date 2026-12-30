# SleepyCrew threat model

**Applies to SleepyCrew 0.2.0.** Reviewed 2026-12-30. Owner by role is the SleepyCrew maintainer. Review this document at each release and whenever a provider, CLI version, tool policy, workspace or resume behavior, quota protocol, or patch workflow changes.

SleepyCrew runs on a trusted, single-operator machine. It sends selected task data to model providers, lets Codex work on a local snapshot, and saves a patch for manual integration. Protect the source tree and Git history, unrelated host files, CLI credentials, subscription capacity, and the integrity of saved patches and reports. Treat task text, repository files, public pages, generated outputs, and resumed artifacts as untrusted even when the operator selected the task.

## Trust boundaries

| Boundary | What crosses it |
| --- | --- |
| Operator and Sleepytoken → planner | The operator selects a task or enables execution for mined ideas. Claude or optional Codex receives the task text. The task can contain third-party instructions. [cli.py](../sleepycrew/cli.py), [workflow.py](../sleepycrew/workflow.py) |
| Planner → research provider → public web | The orchestrator sends the extracted `PUBLIC_RESEARCH_QUERY` to Gemini via Antigravity or the legacy Gemini CLI. Search and fetch can expose query details and return attacker-controlled text. The supported workflow passes research to the implementer and reviewer. [workflow.py](../sleepycrew/workflow.py), [cli.py](../sleepycrew/cli.py) |
| Source repository and handoffs → implementer | Codex can read the committed snapshot and receives the task, plan, and research. Working on a local snapshot still involves remote model inference. [workflow.py](../sleepycrew/workflow.py) |
| Orchestrator and agent CLIs → host and network | The controller launches CLIs with role-specific arguments and working directories. They use local provider authentication and contact their model services. Codex shell network access is configured off. The installed CLIs, their effective settings, and the host determine enforcement. [core.py](../sleepycrew/core.py), [cli.py](../sleepycrew/cli.py) |
| Implementer → reviewer and operator | Claude or an explicitly enabled FreeLLMAPI provider receives the task, previous handoffs, implementation report, diffstat, and a bounded diff. The operator can read the full saved patch, recorded base, and separate review locally. [workflow.py](../sleepycrew/workflow.py) |

The local controller, configured launcher, installed CLIs, and managed policies must be trusted. The controls below are based on repository code. Provider-side tool enforcement, credential storage, telemetry freshness, and data retention need separate verification in the intended environment. For general guidance on least privilege, untrusted handoffs, and approval, see the [OWASP AI Agent Security Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/AI_Agent_Security_Cheat_Sheet.html).

## Additional boundaries in 0.2.0

- Approve a project for FreeLLMAPI only if the task and all review artifacts can go to every listed provider. The gateway handles provider credentials and may retain traffic. SleepyCrew checks the route and model reported by the gateway. A fallback can send the same data to a second provider.
- The evidence register checks structure and consistency. Factual claims, URLs and verification labels can still be wrong. Public research and reviewer comments are untrusted inputs, including when automatic revision is enabled.
- A Claude change request can trigger a single Codex revision and a final review when the operator opts in. No stage applies a patch to the original repository. Inspect both versions.
- Saved events and HTML reports contain task data. HTML escapes untrusted text, uses a hash for its inline stylesheet and blocks remote loads. Opening a linked artifact can still expose sensitive content. Keep the entire run directory private.
- The provider adapter contract is for trusted Python code. In-process callbacks share the host interpreter and cannot enforce OS isolation.

## Threats and controls

### Prompt injection across handoffs

**Threat (tampering and disclosure).** A task, repo file, public page, or modified run artifact can tell the next agent to expand scope, run a command, disclose data, or approve a bad patch. The planner can put private names, code, or credentials in the public query, and research can relay malicious instructions into implementation or review.

**Current controls.** The prompts label task and agent content as untrusted. The parser selects a single matching query of up to 1,000 characters and sends it in a research-specific prompt. The rest of the plan stays out of that prompt. Artifact excerpts are bounded. Claude is launched with built-in tools disabled and an empty, strict MCP configuration. [workflow.py](../sleepycrew/workflow.py), [core.py](../sleepycrew/core.py)

**Residual risk and mitigation.** Text labels, JSON quoting, and length limits leave agents free to act on injected instructions. The parser validates query shape without checking sensitivity or intent. Saved artifacts lack authentication on resume. Use tasks and snapshots cleared for the participating providers. The live pipeline can dispatch the query automatically. If a query requires confidentiality review before dispatch, keep that task out of the live pipeline. A future gate should approve the exact outbound query or enforce an explicit disclosure policy before calling research.

### Local workspace isolation

**Threat (tampering and privilege escalation).** Crafted archive paths, symlinks, or a modified run directory can redirect access outside the intended workspace. Untrusted project configuration, hooks, or build and test scripts can run code before patch review. Concurrent tasks can still share host configuration and accounts.

**Current controls.** The controller builds a fresh Git repository from an archive of committed `HEAD` with no source remote configured. It rejects absolute paths, `..`, `.git` components, and archive entries other than regular files and directories. Its own Git wrapper disables hooks and filesystem monitoring and suppresses system/global Git config for those calls. Patch export rejects a symlinked or replaced `.git` or config and checks the saved config hash when present. The workflow uses per-task directories, a fresh research directory per invocation, and locks per run and per configured runs root. [snapshot.py](../sleepycrew/snapshot.py), [workflow.py](../sleepycrew/workflow.py), [gemini_setup.py](../sleepycrew/gemini_setup.py), [cli.py](../sleepycrew/cli.py)

Codex is launched with `read-only` for planning or `workspace-write` for implementation, workspace-write shell networking disabled, user config ignored, and escalation requests disabled. Both research adapters request sandboxed plan mode. Antigravity supplies session tool permissions, including denials for shell and file access and preapproval for selected read domains. Legacy Gemini disables extensions, restricts MCP, and uses a policy that denies tools by default and allows web search and fetch. Research workspace settings disable local Gemini hooks and skills. [core.py](../sleepycrew/core.py), [antigravity.py](../sleepycrew/antigravity.py), [gemini-research-policy.toml](../gemini-research-policy.toml), [gemini_setup.py](../sleepycrew/gemini_setup.py)

**Residual risk and mitigation.** Directory separation and archive checks constrain what the controller copies. SleepyCrew itself installs no OS sandbox, creates no separate OS identities, and has no general containment check for all resumed paths and symlink targets. Provider sandbox settings must enforce restrictions on subprocesses. User config flags leave room for managed settings and provider-specific startup behavior. Use a private runs root outside source trees, verify resolved paths before resume, and use an OS-enforced environment with restricted mounts and egress if the project or its executable inputs are untrusted. Keep host secrets and writable source trees outside that environment.

### Credential exposure

**Threat (disclosure and identity misuse).** Agent tools or child processes may reach inherited environment variables, files under the operator’s home directory, or signed-in CLIs. A secret in a task, committed file, or subprocess diagnostic can reach a model provider, public query, report, or patch.

**Current controls.** Prompts forbid credential use and private query content. Antigravity drops four Gemini/Google environment variables and checks for a known paid API-key configuration before checking account sign-in. The FreeLLMAPI child gets a restricted environment with its gateway credential. Other agent launches receive the inherited environment at the SleepyCrew subprocess boundary. Legacy Gemini checks its configured auth method and permits supported environment-based methods. SleepyCrew bounds error text, then saves stage outputs and errors without a secret-redaction pass. [workflow.py](../sleepycrew/workflow.py), [antigravity.py](../sleepycrew/antigravity.py), [gemini_setup.py](../sleepycrew/gemini_setup.py), [cli.py](../sleepycrew/cli.py), [process.py](../sleepycrew/process.py), [freellmapi_review.py](../sleepycrew/freellmapi_review.py)

**Residual risk and mitigation.** Dropping those variables leaves unrelated credentials and provider sign-in state in scope. SleepyCrew has no credential broker, general environment allowlist, or artifact secret scanner. Launch with a minimal environment and scoped provider identities, keep unrelated auth stores and sockets inaccessible, and restrict access to run artifacts. Confirm the installed CLI’s authentication and logging behavior before unattended use. If a real credential reaches a provider, public query, or exposed artifact, revoke or rotate it and assess where the value was copied.

### Quota uncertainty

**Threat (denial of service and unexpected charges).** Delayed or missing quota readings, concurrent account use, in-flight inference, or repeated operator resumes can consume reserved capacity. Claude and Gemini can run while Codex is blocked, subject to their own controls.

**Current controls.** Opt-in `strict_weekly_quota` reads the live app-server before Codex planning, implementation and revision and repeats the check during long-running calls. It requires an unexpired seven-day window with a valid usage percentage and stops at or below `codex_reserve + quota_buffer`. A quota rejection stops the active process group during monitoring, pauses the task, and blocks later Codex work in that invocation. Revisions always require the weekly guard. For other stages outside strict mode the preflight uses Sleepytoken estimates, pauses on missing usage, and has no in-flight quota check. Codex stages share one slot, and stage and run deadlines bound calls. The optional persisted `claude_review_limit` counts review attempts, including failures. A recognized Claude usage-limit error defers further reviews in the current invocation. [cli.py](../sleepycrew/cli.py), [quota.py](../sleepycrew/quota.py), [process.py](../sleepycrew/process.py), [workflow.py](../sleepycrew/workflow.py)

**Residual risk and mitigation.** A valid window can report stale usage, and stopping the local process may leave requests already accepted by the provider. The slot and locks have local scope. The review cap excludes planning, defaults to unlimited, and counts attempts rather than usage. There is no live Gemini or Claude quota meter or account-wide spending cap. Enable strict weekly mode with a buffer for expected latency and concurrent use. Set provider-side billing caps or disable overages where supported, choose an explicit review cap, and resolve the pause reason before resuming.

### Human patch approval

**Threat (tampering and misleading evidence).** An agent can hide unwanted changes in a large diff, omit them from its summary, or claim a test passed. A reviewer can miss a truncated hunk. A human can approve a changed patch, overlook a binary or executable-mode change, or apply it to the wrong base. Tests run by implementation can execute generated or repository code before review.

**Current controls.** SleepyCrew records the source commit and saves `CHANGES.patch` and `CHANGES.stat` before review. Claude receives up to 30,000 characters of patch text. FreeLLMAPI can receive up to 60,000. Longer diffs carry a truncation marker. The controller accepts `APPROVE`, `CHANGES_REQUIRED`, or `BLOCKED` on the first line and records the verdict as workflow state. `APPROVE` sets the task to `complete`. An exhausted review budget leaves a saved patch with review deferred. The CLI has no patch apply, source commit, push, or merge command. Human approval is a manual integration decision outside SleepyCrew. [snapshot.py](../sleepycrew/snapshot.py), [workflow.py](../sleepycrew/workflow.py), [cli.py](../sleepycrew/cli.py)

**Residual risk and mitigation.** The verdict proves only that the reviewer returned an accepted label. There is no enforced human sign-off, binding between approval and patch digest, or independently captured test evidence required by the orchestrator. Patch export stages files in the snapshot before review, and restricting hooks on the controller’s Git calls leaves commands chosen by Codex subject to the provider sandbox. Review the full patch against the recorded base, verify important tests in a disposable environment with no unrelated credentials, and record the reviewed patch digest before integrating. Break up work that is too large to review reliably.

## Security checklist

### Before execution or resume

- [ ] Preview `./crew run --project <project> --dry-run` or `./crew resume <run-id> --dry-run`. Inspect the selected task text, project, provider routing, and stage states. Use a specific run ID for a reviewed resume.
- [ ] Resolve the runs root and source paths with `cd <directory> && pwd -P`. Confirm the runs root is private and outside the source tree. Before resuming, use `find <run-directory> -type l -print` and inspect unexpected links, ownership, or modified manifests and handoffs.
- [ ] Check the configured launcher and CLI paths and versions against the intended installations. Verify effective sandbox, managed settings, hooks, and tool permissions with a disposable, credential-free fixture before unattended use or after upgrades. Check Codex shell write and egress restrictions and research shell and file-tool restrictions.
- [ ] Inspect the selected task and committed input for material that cannot go to the model providers. On resume, read the saved `PLAN.md` before pending research and verify that the extracted query is safe for public search.
- [ ] Check the launch environment for unrelated secrets and credential-store access without printing values. Verify scoped provider identities, absence of publish or push access in the agent environment, and provider billing settings.
- [ ] Check `strict_weekly_quota`, `codex_reserve`, `quota_buffer`, `claude_review_limit`, and the run duration in the effective settings. On an authorized connected host, `./crew quota` checks live Codex headroom without model inference. Stop if the reading is unavailable or at or below the threshold.

### Before sharing artifacts or integrating a patch

- [ ] Scan the task’s artifacts before sharing. From the task directory, run the filename-only check below and inspect matches privately. It looks for common labels and private-key headers. Use a local secret scanner for wider coverage, including the snapshot before execution.

  ```sh
  rg -il --hidden --no-ignore -g '*.md' -g '*.json' -g 'CHANGES.patch' \
    -g '!workspace/**' -g '!role-*/**' \
    -e '-----BEGIN ([A-Z0-9 ]+ )?PRIVATE KEY-----|authorization:[[:space:]]*bearer|api[_-]?key|access[_-]?token|client[_-]?secret' -- .
  ```

- [ ] Read the saved `REVIEW.md` or confirm the deferred/failed state in `REPORT.md`, then inspect the full `CHANGES.patch`. Use `git apply --stat --summary "$patch"` with an absolute patch path to check scope, mode changes, and renames. Inspect binary changes separately and scrutinize dependencies, build scripts, CI, and agent configuration.
- [ ] Match `git rev-parse HEAD` in a clean disposable checkout to the recorded source commit. Run `git apply --check "$patch"` there and verify relevant tests in isolation. For a standalone task, use an empty disposable workspace. Investigate any mismatch or check failure before integration.
- [ ] Record the human decision against the exact bytes using `shasum -a 256 "$patch"` or `sha256sum "$patch"`. Recompute before integration and review again if the digest or intended base changes.

## Non-goals

- Protection against a compromised host, malicious local administrator, tampered CLI or launcher, or malicious model provider.
- A SleepyCrew-managed OS sandbox, multi-user or tenant isolation, or complete separation between concurrent tasks that share a host account.
- Guaranteed resistance to prompt injection, automatic declassification, or protection against provider-side retention of transmitted data.
- Credential vaulting, automatic redaction, or tamper-proof logs and handoffs.
- A hard provider quota or billing cap, or a guarantee that stopping a local process cancels accepted provider requests.
- Enforcement of human approval, test isolation after export, branch protection, or protection from code the operator approves and later executes or integrates.
