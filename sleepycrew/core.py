import re
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
from pathlib import Path


@dataclass(frozen=True)
class Candidate:
    project: str
    text: str
    mentions: int = 1
    last_seen: str = ""
    locations: tuple = ()
    priority: int = 0
    depends_on: tuple = ()

    @property
    def key(self):
        return sha256((self.project + "\0" + " ".join(self.text.split())).encode()).hexdigest()[:16]

    def record(self):
        return {**asdict(self), "key": self.key}


@dataclass(frozen=True)
class Stage:
    name: str
    agent: str
    minutes: int
    artifact: str


STAGES = (
    Stage("plan", "claude", 8, "PLAN.md"),
    Stage("research", "gemini", 35, "RESEARCH.md"),
    Stage("implement", "codex", 45, "IMPLEMENTATION.md"),
    Stage("review", "claude", 8, "REVIEW.md"),
)

REVISION_STAGES = (
    Stage("revise", "codex", STAGES[2].minutes, "REVISION.md"),
    Stage("final_review", "claude", STAGES[3].minutes, "FINAL_REVIEW.md"),
)

FULL = "full"
RESEARCH_ONLY = "research-only"
WORKFLOWS = (FULL, RESEARCH_ONLY)


def stages_for(workflow):
    if workflow == FULL:
        return STAGES
    if workflow == RESEARCH_ONLY:
        return tuple(stage for stage in STAGES if stage.name != "implement")
    raise ValueError(f"Unknown workflow: {workflow}")


def workflow_stages(planning_provider="claude", review_provider="claude"):
    if planning_provider not in ("claude", "codex"):
        raise ValueError("planning_provider must be claude or codex")
    if review_provider not in ("claude", "freellmapi"):
        raise ValueError("review_provider must be claude or freellmapi")
    return (
        replace(STAGES[0], agent=planning_provider),
        *STAGES[1:3],
        replace(STAGES[3], agent=review_provider),
    )


def build_command(stage, policy: Path, model=None, reasoning=None):
    if stage.agent == "claude":
        result = [
            "claude",
            "--restricted",
            "--strict-mcp-config",
            "--mcp-config",
            '{"mcpServers":{}}',
            "--disable-slash-commands",
            "--tools",
            "",
            "--no-session-persistence",
            "--output-format",
            "text",
            "--print",
        ]
        if model:
            result[1:1] = ["--model", model]
        return result
    if stage.agent == "gemini":
        result = [
            "gemini",
            "--sandbox",
            "--skip-trust",
            "--approval-mode",
            "plan",
            "--extensions",
            "none",
            "--allowed-mcp-server-names",
            "__sleepycrew_no_mcp__",
            "--policy",
            str(policy),
            "--output-format",
            "text",
            "--prompt",
            "Follow the research brief on stdin.",
        ]
        if model:
            result[1:1] = ["--model", model]
        return result
    if stage.agent == "codex":
        result = [
            "codex",
            "--ask-for-approval",
            "never",
            "exec",
            "--ignore-user-config",
            "--sandbox",
            "read-only" if stage.name == "plan" else "workspace-write",
            "-c",
            "sandbox_workspace_write.network_access=false",
            "--skip-git-repo-check",
            "--color",
            "never",
        ]
        if model:
            result += ["--model", model]
        if reasoning:
            result += ["-c", f"model_reasoning_effort={reasoning}"]
        return result + ["-"]
    raise ValueError("unknown agent")


def select_candidates(candidates, completed, limit):
    seen = set(completed)
    selected = []
    for candidate in sorted(candidates, key=lambda c: (c.priority, c.mentions, c.last_seen), reverse=True):
        if candidate.key not in seen:
            seen.add(candidate.key)
            selected.append(candidate)
            if len(selected) >= limit:
                break
    return selected


def parse_duration(value):
    match = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?", value)
    if not match or not any(match.groups()):
        raise ValueError("Use a duration like 30m or 2h30m")
    seconds = int(match.group(1) or 0) * 3600 + int(match.group(2) or 0) * 60
    if not 60 <= seconds <= 24 * 3600:
        raise ValueError("Duration must be between 1m and 24h")
    return seconds
