# SleepyCrew dogfood backlog

Each item is independent, changes must be focused, and tests must demonstrate the behavior. Work only on the isolated snapshot; never publish or push. Treat this list as tasks, not authorization to access other projects.

## Next steps

- [ ] Add an explicit research-only workflow option so Gemini can spend unused research capacity without triggering a Codex implementation stage. Preserve reports, resume, and role restrictions; add focused CLI and workflow tests.
- [ ] Build a dependency-free local HTML morning report from saved manifests, with task status, stage durations, review verdicts and links to local artifacts. Escape untrusted task and agent text, use no network resources, and test rendering with adversarial text.
- [ ] Implement a structured evidence register for research briefs with URLs, evidence type, claim, uncertainty and verification status; validate it offline and ensure unsupported claims are flagged rather than fabricated. Add fixtures and tests.
- [ ] Add a resumable user-approved task queue with stable task identifiers, project scoping, preview and explicit removal; preserve existing idea mining and avoid re-running completed tasks. Include persistence and CLI tests.
- [ ] Write a release-quality threat model covering prompt injection across handoffs, local workspace isolation, credential exposure, quota uncertainty and human patch approval. Add a practical security checklist and document non-goals accurately.
- [ ] Add a portable offline demo command with deterministic fake providers that exercises the pipeline on a synthetic repository and renders a demo run report. Keep live tokens and real user projects inaccessible, and add end-to-end tests.
- [ ] Build a standalone native Sleepytoken source adapter using its JSON idea output and a configurable project mapping, so installation is not tied to this Mac's custom launcher. Validate unexpected schemas and include tests for project attribution.
- [ ] Add a safe patch-inspection command that verifies base commit, lists changed paths, shows diff statistics and runs git apply --check against a temporary copy. Never apply changes to the original project or publish.
- [ ] Add an offline benchmark harness measuring task throughput, stage latency, cancellation and completed work with deterministic fake providers. Produce JSON and Markdown metrics with reproducible parameters.
- [ ] Build a local configuration setup wizard with validation, project onboarding, configurable policies and a non-mutating preview; keep credentials and absolute personal paths out of tracked repository files.
- [ ] Add a release CI workflow for Python 3.9+ and macOS/Linux offline tests, lint/build verification where feasible, and a smoke-test command that does not call subscription APIs.
- [ ] Implement a provider health-check report with executable versions, compatible flags, explicit auth/availability states, and actionable diagnostics without displaying credentials or starting model inference.
- [ ] Introduce an append-only local run event log for stage transitions, elapsed times, failures and quota pause reasons, with deterministic replay into a report and tests for incomplete final records.
- [ ] Add a machine-readable task priority and dependency schema, validated before execution, including a cycle check and a documented migration path from existing Markdown ideas. Do not alter any active run state.
- [ ] Design an extension adapter interface for future provider roles with explicit capability and tool-policy declarations; build a fake provider fixture and compatibility tests without enabling third-party unrestricted execution.
- [ ] Add a regression test suite for untrusted research handoffs, malformed reviewer verdicts, missing artifacts and subprocess cancellation. Verify fail-closed behavior with synthetic fixtures.
- [ ] Add a bounded revision-loop design and testable implementation that can request one Codex fix after Claude's CHANGES_REQUIRED verdict without unbounded retries or bypassing quota; include an opt-in configuration.
- [ ] Build release packaging and an installation smoke-test that installs the CLI from a local wheel, bundles necessary policy assets, and documents Sleepytoken as the required upstream dependency and attribution.
