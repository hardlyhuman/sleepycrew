# SleepyCrew dogfood backlog

Each item is independent, changes must be focused, and tests must demonstrate the behavior. Work only on the isolated snapshot; never publish or push. Treat this list as tasks, not authorization to access other projects.

## Next steps

- [ ] Add an explicit research-only workflow option so Gemini can spend unused research capacity without triggering a Codex implementation stage. Preserve reports, resume, and role restrictions; add focused CLI and workflow tests.
- [ ] Build a dependency-free local HTML morning report from saved manifests, with task status, stage durations, review verdicts and links to local artifacts. Escape untrusted task and agent text, use no network resources, and test rendering with adversarial text.
- [ ] Implement a structured evidence register for research briefs with URLs, evidence type, claim, uncertainty and verification status; validate it offline and ensure unsupported claims are flagged rather than fabricated. Add fixtures and tests.
- [ ] Add a resumable user-approved task queue with stable task identifiers, project scoping, preview and explicit removal; preserve existing idea mining and avoid re-running completed tasks. Include persistence and CLI tests.
- [ ] Write a release-quality threat model covering prompt injection across handoffs, local workspace isolation, credential exposure, quota uncertainty and human patch approval. Add a practical security checklist and document non-goals accurately.
- [ ] Add a portable offline demo command with deterministic fake providers that exercises the pipeline on a synthetic repository and renders a demo run report. Keep live tokens and real user projects inaccessible, and add end-to-end tests.
