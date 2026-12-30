"""Antigravity CLI adapter for the public-research role (account login only)."""

import json
import os
import shutil
from pathlib import Path

from .process import ProcessFailure, run_command


def agy_path(path=None):
    found = shutil.which("agy", path=path)
    fallback = Path.home() / ".local/bin/agy"
    if found:
        return found
    if fallback.is_file() and os.access(fallback, os.X_OK):
        return str(fallback)
    raise ValueError("Antigravity CLI not installed. Install it and run agy login.")


def research_env():
    # Do not select a paid API credential instead of the account subscription.
    env = dict(os.environ)
    for name in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GENAI_USE_VERTEXAI", "GOOGLE_GENAI_USE_GCA"):
        env.pop(name, None)
    return env


def account_provider_only():
    path = Path.home() / ".gemini/antigravity-cli/settings.json"
    if path.exists():
        try:
            config = json.loads(path.read_text())
        except (OSError, ValueError) as exc:
            raise ValueError("Cannot validate Antigravity account configuration") from exc
        if not isinstance(config, dict):
            raise ValueError("Cannot validate Antigravity account configuration")
        if config.get("modelProvider") == "gemini":
            raise ValueError("Antigravity is configured for paid API-key use; select account login instead")


def require_agy_auth(cwd):
    path = agy_path()
    account_provider_only()
    try:
        run_command([path, "login", "--status"], "", cwd, 20, env=research_env())
    except ProcessFailure as exc:
        raise ValueError("Antigravity authentication unavailable; run agy login first") from exc
    return path


def build_agy_command(binary, model="gemini-4-neon-xhigh"):
    # Explicit session settings, not modifications to the user's global settings.
    # Only public reads of vetted research domains are preapproved; all dangerous
    # action namespaces are denied independently of the agent's plan mode.
    allowed = (
        "github.com",
        "raw.githubusercontent.com",
        "arxiv.org",
        "doi.org",
        "acm.org",
        "ieee.org",
        "docs.python.org",
        "python.org",
        "pypi.org",
        "developers.google.com",
        "antigravity.google",
        "developers.openai.com",
        "docs.anthropic.com",
        "owasp.org",
        "nist.gov",
        "rust-lang.org",
        "docs.rs",
        "nodejs.org",
        "npmjs.com",
    )
    settings = {
        "enableTerminalSandbox": True,
        "toolPermission": "request-review",
        "allowNonWorkspaceAccess": False,
        "artifactReviewPolicy": "always-proceed",
        "permissions": {
            "allow": [f"read_url({domain})" for domain in allowed],
            "deny": [
                "command(*)",
                "read_file(*)",
                "write_file(*)",
                "mcp(*)",
                "execute_url(*)",
                "download_url(*)",
                "unsandboxed(*)",
            ],
        },
    }
    if not model.startswith("gemini-"):
        raise ValueError("Antigravity research requires a Gemini model ID")
    return [
        binary,
        "--mode",
        "plan",
        "--sandbox",
        "--disable-slash-commands",
        "--model",
        model,
        "--settings",
        json.dumps(settings, separators=(",", ":")),
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
    ]


def agy_prompt(prompt):
    return json.dumps({"event": "user", "message": {"content": prompt}}, ensure_ascii=False) + "\n"


def parse_agy_result(raw):
    responses = []
    for line in raw.splitlines():
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if not isinstance(value, dict) or value.get("event") != "result":
            continue
        result = value.get("result")
        if not isinstance(result, dict) or result.get("is_error") or result.get("error"):
            raise ProcessFailure("Antigravity reported a research error")
        response = result.get("response")
        if isinstance(response, str) and response.strip():
            responses.append(response.strip())
    if len(responses) != 1:
        raise ProcessFailure("Antigravity did not return one complete research response")
    return responses[0]
