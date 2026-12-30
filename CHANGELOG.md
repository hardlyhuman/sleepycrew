# Changelog

## 0.2.0 · 2026-12-30

Built on top of [Sleepytoken](https://github.com/erkamyaman/sleepytoken) by Erkam Yaman. The full [upstream MIT notice](LICENSE.sleepytoken) ships in the source and wheel.

- Added a native Sleepytoken source, setup wizard, provider diagnostics, approved queue and validated priorities and dependencies.
- Added research-only runs, structured evidence checks, a provider adapter contract and an optional single revision after Claude review.
- Added HTML reports, local event replay, temporary-index patch inspection, an offline demo and benchmarks.
- Added the threat model, regression tests, packaged research policy and macOS/Linux distribution checks.
- Hardened review verdicts and public-query parsing. HTML reports use a hashed stylesheet and suppress referrers.

## 0.1.8 — local development

Built on top of [Sleepytoken](https://github.com/erkamyaman/sleepytoken) by erKam Yaman.

- Added opt-in NVIDIA Nemotron 3 Ultra review with Kilo Auto Free fallback, a 180-second limit per attempt and reviewer attribution in the report.
- Added `resume --reviews-only` to finish saved reviews while preserving completed stages. Increased the FreeLLMAPI review input limit to 60,000 characters per artifact.

## 0.1.7 — local development; not yet published

- Added authenticated Codex CLI catalog discovery and explicit model/effort setup to avoid guessing desktop model IDs. Model setup changes no quota or review settings.

## 0.1.6 — local development; not yet published

- Added opt-in, project-scoped direct review via the local FreeLLMAPI Kilo Auto Free route, with a bounded request, strict verdict validation and fail-closed review behavior. Claude is not required in the Codex-led FreeLLMAPI workflow.

## 0.1.5 — local development; not yet published

- Added optional read-only Codex planning, stage-specific models and reasoning, shared weekly quota protection for planner and implementer, and persistent Claude review attempt budgets. Unreviewed patches are explicitly deferred and resumable.

## 0.1.4 — local development; not yet published

- Documented explicit Codex model selection under isolated configuration and prevented repeated coding attempts after a model-catalog rejection. Research and completed stage artifacts remain resumable.

## 0.1.3 — local development; not yet published

- Added an Antigravity CLI adapter for Gemini subscription-based research after the legacy individual Gemini Code Assist authentication shutdown. Preserved resume and weekly quota settings, with scoped role permissions.

## 0.1.2 — local development; not yet published

- Added interactive Gemini onboarding, auth preflight, scoped trust for fresh research directories, and handling for Markdown-formatted plan queries. Resume preserves completed artifacts.

## 0.1.1 — local development; not yet published

**Built on top of [Sleepytoken](https://github.com/erkamyaman/sleepytoken) by erKam Yaman.** SleepyCrew is a standalone role-based orchestration layer using Sleepytoken's idea discovery interface, not an official Sleepytoken release.

- Parallel task pipelines with one Claude supervisor lane, configurable Gemini research lanes, and exactly one Codex implementation lane.
- Weekly Codex quota monitoring, configurable reserve and buffer, and fail-closed behavior on unavailable quota data.
- Research artifacts remain resumable when the quota guard pauses implementation.
- Self-development backlog for testing the product on its own source, plus isolated patches and review reports.
- Tests cover simultaneous research, serialized implementation and quota-triggered pauses.

## 0.1.0 — local MVP

- Initial Claude → Gemini → Codex → Claude workflow with Sleepytoken source discovery.
- Resumable handoffs, local Git snapshots, human-reviewed patches and morning reports.
