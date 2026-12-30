# SleepyCrew 0.2.0 · completed work

SleepyCrew generated the original 18 patches in isolated workspaces. Integration included manual checks, fixes and offline testing.

- [x] Add an explicit research-only workflow option so Gemini can spend unused research capacity without triggering a Codex implementation stage. Preserve reports, resume, and role restrictions; add focused CLI and workflow tests.
- [x] Build a dependency-free local HTML morning report from saved manifests, with task status, stage durations, review verdicts and links to local artifacts. Escape untrusted task and agent text, use no network resources, and test rendering with adversarial text.
- [x] Implement a structured evidence register for research briefs with URLs, evidence type, claim, uncertainty and verification status; validate it offline and ensure unsupported claims are flagged rather than fabricated. Add fixtures and tests.
- [x] Add a resumable user-approved task queue with stable task identifiers, project scoping, preview and explicit removal; preserve existing idea mining and avoid re-running completed tasks. Include persistence and CLI tests.
- [x] Write a release-quality threat model covering prompt injection across handoffs, local workspace isolation, credential exposure, quota uncertainty and human patch approval. Add a practical security checklist and document non-goals accurately.
- [x] Add a portable offline demo command with deterministic fake providers that exercises the pipeline on a synthetic repository and renders a demo run report. Keep live tokens and real user projects inaccessible, and add end-to-end tests.
- [x] Build a standalone native Sleepytoken source adapter using its JSON idea output and a configurable project mapping, so installation is not tied to this Mac's custom launcher. Validate unexpected schemas and include tests for project attribution.
- [x] Add a safe patch-inspection command that verifies base commit, lists changed paths, shows diff statistics and runs git apply --check against a temporary copy. Never apply changes to the original project or publish.
- [x] Add an offline benchmark harness measuring task throughput, stage latency, cancellation and completed work with deterministic fake providers. Produce JSON and Markdown metrics with reproducible parameters.
- [x] Build a local configuration setup wizard with validation, project onboarding, configurable policies and a non-mutating preview; keep credentials and absolute personal paths out of tracked repository files.
- [x] Add a release CI workflow for Python 3.9+ and macOS/Linux offline tests, lint/build verification where feasible, and a smoke-test command that does not call subscription APIs.
- [x] Implement a provider health-check report with executable versions, compatible flags, explicit auth/availability states, and actionable diagnostics without displaying credentials or starting model inference.
- [x] Introduce an append-only local run event log for stage transitions, elapsed times, failures and quota pause reasons, with deterministic replay into a report and tests for incomplete final records.
- [x] Add a machine-readable task priority and dependency schema, validated before execution, including a cycle check and a documented migration path from existing Markdown ideas. Do not alter any active run state.
- [x] Design an extension adapter interface for future provider roles with explicit capability and tool-policy declarations; build a fake provider fixture and compatibility tests without enabling third-party unrestricted execution.
- [x] Add a regression test suite for untrusted research handoffs, malformed reviewer verdicts, missing artifacts and subprocess cancellation. Verify fail-closed behavior with synthetic fixtures.
- [x] Add a bounded revision-loop design and testable implementation that can request one Codex fix after Claude's CHANGES_REQUIRED verdict without unbounded retries or bypassing quota; include an opt-in configuration.
- [x] Build release packaging and an installation smoke-test that installs the CLI from a local wheel, bundles necessary policy assets, and documents Sleepytoken as the required upstream dependency and attribution.
