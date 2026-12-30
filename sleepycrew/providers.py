"""Versioned text-provider contract for code wired in by the host."""

from dataclasses import dataclass
from enum import Enum
from math import isfinite
from pathlib import Path
from time import monotonic
from typing import Callable, Mapping, Optional, Protocol

from .core import Stage
from .process import ProcessFailure

PROVIDER_API_VERSION = 1


class ProviderRole(Enum):
    PLAN = "plan"
    RESEARCH = "research"
    REVIEW = "review"


class ProviderTool(Enum):
    PUBLIC_SEARCH = "public_search"
    PUBLIC_FETCH = "public_fetch"


@dataclass(frozen=True)
class RoleCapability:
    role: ProviderRole
    allowed_tools: frozenset[ProviderTool]


@dataclass(frozen=True)
class ProviderManifest:
    api_version: int
    capabilities: tuple[RoleCapability, ...]


@dataclass(frozen=True)
class ProviderRequest:
    role: ProviderRole
    prompt: str
    timeout: float


class ProviderAdapter(Protocol):
    """Synchronous text adapter that uses host tools only during run."""

    @property
    def manifest(self) -> ProviderManifest: ...

    def run(self, request: ProviderRequest, call_tool: Callable[[ProviderTool, str], str]) -> str: ...


class ProviderCompatibilityError(ValueError):
    """The adapter cannot be used with the requested role or host policy."""


def bind_provider(
    adapter: ProviderAdapter,
    *,
    tools: Optional[Mapping[ProviderTool, Callable[[str], str]]] = None,
) -> Callable[[Stage, str, Path, float], str]:
    """Validate a trusted adapter and return a runner for execute_run."""
    manifest = getattr(adapter, "manifest", None)
    if not isinstance(manifest, ProviderManifest):
        raise ProviderCompatibilityError("Missing provider manifest")
    if (
        not isinstance(manifest.api_version, int) or isinstance(manifest.api_version, bool)
    ) or manifest.api_version != PROVIDER_API_VERSION:
        raise ProviderCompatibilityError("Unsupported provider API version")
    if not isinstance(manifest.capabilities, tuple) or not manifest.capabilities:
        raise ProviderCompatibilityError("Provider must declare at least one role capability")
    run = getattr(adapter, "run", None)
    if not callable(run):
        raise ProviderCompatibilityError("Provider must implement run")

    handlers = {} if tools is None else dict(tools)
    if any(not isinstance(tool, ProviderTool) or not callable(handler) for tool, handler in handlers.items()):
        raise ProviderCompatibilityError("Invalid host tool grant")
    policies = {}
    for capability in manifest.capabilities:
        if not isinstance(capability, RoleCapability) or not isinstance(capability.role, ProviderRole):
            raise ProviderCompatibilityError("Unknown provider role")
        role, allowed = capability.role, capability.allowed_tools
        if role in policies:
            raise ProviderCompatibilityError(f"Duplicate provider capability for {role.value}")
        if not isinstance(allowed, frozenset) or any(not isinstance(tool, ProviderTool) for tool in allowed):
            raise ProviderCompatibilityError(f"Invalid tool policy for {role.value}")
        if allowed and role is not ProviderRole.RESEARCH:
            raise ProviderCompatibilityError(f"Role {role.value} does not permit tools")
        if not allowed <= handlers.keys():
            raise ProviderCompatibilityError(f"Host has not granted all declared tools for {role.value}")
        policies[role] = allowed

    def runner(stage: Stage, prompt: str, _cwd: Path, timeout: float) -> str:
        try:
            role = ProviderRole(stage.name)
            allowed = policies[role]
        except (ValueError, KeyError):
            raise ProviderCompatibilityError(f"Provider does not support stage {stage.name}") from None
        if not isfinite(timeout) or timeout <= 0:
            raise ProcessFailure("Provider deadline reached or invalid")
        deadline = monotonic() + timeout
        active = True

        def call_tool(tool: ProviderTool, argument: str) -> str:
            if not active or monotonic() >= deadline:
                raise PermissionError("Provider tool access has expired")
            if not isinstance(tool, ProviderTool) or tool not in allowed:
                raise PermissionError(f"Tool is not allowed for {role.value}")
            return handlers[tool](argument)

        try:
            output = run(ProviderRequest(role, prompt, timeout), call_tool)
        finally:
            active = False
        if monotonic() >= deadline:
            raise ProcessFailure("Provider deadline reached")
        if not isinstance(output, str) or not output.strip():
            raise ProcessFailure("Provider must return non-empty text")
        return output

    return runner
