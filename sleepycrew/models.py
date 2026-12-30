"""Discover the current Codex CLI's model catalog without inference."""

from .quota import app_server_request

EFFORTS = ("minimal", "low", "medium", "high", "xhigh")
PREFERRED = {
    "plan": ("gpt-6.3-astra", "gpt-6-astra"),
    "implement": ("gpt-6.2-sol", "gpt-6-sol", "gpt-6.1-sol"),
}


def catalog():
    models = []
    cursor = None
    seen = set()
    for _ in range(10):
        params = {"includeHidden": False, "limit": 100}
        if cursor:
            params["cursor"] = cursor
        result = app_server_request("model/list", params)
        data = result.get("data")
        if not isinstance(data, list):
            raise ValueError("Unexpected Codex model catalog response")
        models.extend(data)
        cursor = result.get("nextCursor")
        if not cursor:
            return eligible(models)
        if not isinstance(cursor, str) or cursor in seen:
            raise ValueError("Invalid model catalog pagination")
        seen.add(cursor)
    raise ValueError("Model catalog exceeded page limit")


def eligible(models):
    result = []
    seen = set()
    for model in models:
        if not isinstance(model, dict) or model.get("hidden"):
            continue
        name = model.get("model")
        if not isinstance(name, str) or not name or name in seen or "auto-review" in name.lower():
            continue
        efforts = [
            e["reasoningEffort"]
            for e in model.get("supportedReasoningEfforts", [])
            if isinstance(e, dict) and e.get("reasoningEffort") in EFFORTS
        ]
        if not efforts:
            continue
        seen.add(name)
        result.append(
            {
                "model": name,
                "display": str(model.get("displayName") or name),
                "efforts": efforts,
                "default": bool(model.get("isDefault")),
            }
        )
    if not result:
        raise ValueError(
            "No selectable coding models in this Codex catalog. Check CLI version and authentication."
        )
    return result


def choose(models, stage, requested_model, wanted_effort):
    # Prefer the requested exact model, then known family aliases; otherwise
    # select the catalog's declared default, never invent a model identifier.
    by_name = {m["model"]: m for m in models}
    chosen = next((by_name[n] for n in (requested_model, *PREFERRED[stage]) if n in by_name), None)
    if chosen is None:
        chosen = next((m for m in models if m["default"]), None)
    if chosen is None:
        raise ValueError(
            f"No requested {stage} model or CLI default found. Choose explicitly from the displayed catalog."
        )
    requested = EFFORTS.index(wanted_effort)
    efforts = [m for m in EFFORTS if m in chosen["efforts"] and EFFORTS.index(m) <= requested]
    if not efforts:
        raise ValueError(f"No supported reasoning effort at or below {wanted_effort} for {chosen['model']}")
    return chosen["model"], efforts[-1]
