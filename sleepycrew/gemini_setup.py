"""Local Gemini onboarding and per-invocation research workspaces."""

import json
import os
import tempfile
from pathlib import Path


def auth_method(settings=None, env=None):
    settings = settings or Path.home() / ".gemini/settings.json"
    env = os.environ if env is None else env
    try:
        data = json.loads(settings.read_text(encoding="utf-8"))
        selected = data.get("security", {}).get("auth", {}).get("selectedType") or data.get(
            "selectedAuthType"
        )
        if isinstance(selected, str) and selected:
            return selected
    except (OSError, ValueError, AttributeError):
        pass
    for key in ("GEMINI_API_KEY", "GOOGLE_GENAI_USE_VERTEXAI", "GOOGLE_GENAI_USE_GCA"):
        if env.get(key):
            return key
    return None


def prepare_research_workspace(parent):
    parent.mkdir(parents=True, exist_ok=True)
    # Only trust a fresh role directory created by the controller, never a source repo.
    path = Path(tempfile.mkdtemp(prefix="role-research-", dir=parent))
    (path / ".gemini").mkdir()
    (path / ".gemini/settings.json").write_text(
        json.dumps(
            {
                "hooksConfig": {"enabled": False},
                "skills": {"enabled": False},
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return path


def require_auth():
    method = auth_method()
    if not method:
        raise ValueError(
            "Gemini CLI has no auth method. Run ./crew login-gemini and choose Sign in with Google, then resume."
        )
    return method


def is_auth_failure(error):
    message = str(error).lower()
    return (
        "auth method" in message
        or "authentication required" in message
        or "not authenticated" in message
        or "not signed in" in message
        or "failed to sign in" in message
        or "please login" in message
        or "please sign in" in message
        or "please log in" in message
        or "gemini exited 41" in message
    )
