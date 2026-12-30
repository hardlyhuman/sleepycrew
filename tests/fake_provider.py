from sleepycrew.providers import (
    ProviderManifest,
    ProviderRole,
    ProviderTool,
    RoleCapability,
)


class FakeProvider:
    query = "Find public adapter examples"
    manifest = ProviderManifest(
        1,
        (
            RoleCapability(ProviderRole.PLAN, frozenset()),
            RoleCapability(ProviderRole.RESEARCH, frozenset({ProviderTool.PUBLIC_SEARCH})),
        ),
    )

    def __init__(self):
        self.requests = []

    def run(self, request, call_tool):
        self.requests.append(request)
        if request.role is ProviderRole.PLAN:
            return f"PUBLIC_RESEARCH_QUERY: {self.query}"
        if request.role is ProviderRole.RESEARCH:
            return call_tool(ProviderTool.PUBLIC_SEARCH, self.query)
        raise ValueError("Unsupported fake provider role")
