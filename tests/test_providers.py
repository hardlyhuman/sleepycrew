import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from time import monotonic
from unittest.mock import Mock, patch

from fake_provider import FakeProvider
from research_fixtures import research_fixture

from sleepycrew.cli import read_config
from sleepycrew.core import STAGES, Candidate
from sleepycrew.process import ProcessFailure
from sleepycrew.providers import (
    ProviderCompatibilityError,
    ProviderRequest,
    ProviderRole,
    ProviderTool,
    RoleCapability,
    bind_provider,
)
from sleepycrew.workflow import create_run, execute_run, load_manifest

PLAN, RESEARCH, IMPLEMENT, REVIEW = STAGES
SEARCH, FETCH = ProviderTool.PUBLIC_SEARCH, ProviderTool.PUBLIC_FETCH


class ProviderCompatibilityTests(unittest.TestCase):
    provider_factory = FakeProvider

    def setUp(self):
        self.provider = self.provider_factory()
        self.search = Mock(return_value="Offline public evidence")
        self.tools = {SEARCH: self.search}

    def test_declares_expected_capabilities_and_tool_policies(self):
        self.assertEqual(self.provider.manifest.api_version, 1)
        self.assertEqual(
            self.provider.manifest.capabilities,
            (
                RoleCapability(ProviderRole.PLAN, frozenset()),
                RoleCapability(ProviderRole.RESEARCH, frozenset({SEARCH})),
            ),
        )

    def test_runner_passes_only_request_text_role_and_budget(self):
        runner = bind_provider(self.provider, tools=self.tools)
        output = runner(RESEARCH, "Public topic", Path("unused-workspace"), 3.0)
        self.assertEqual(output, "Offline public evidence")
        self.assertEqual(
            self.provider.requests, [ProviderRequest(ProviderRole.RESEARCH, "Public topic", 3.0)]
        )
        self.search.assert_called_once_with("Find public adapter examples")

    def test_undeclared_and_workspace_roles_fail_before_adapter_runs(self):
        runner = bind_provider(self.provider, tools=self.tools)
        for stage in (REVIEW, IMPLEMENT):
            with (
                self.subTest(stage=stage.name),
                self.assertRaisesRegex(ProviderCompatibilityError, "support stage"),
            ):
                runner(stage, "prompt", Path("unused-workspace"), 3.0)
        self.assertEqual(self.provider.requests, [])
        self.search.assert_not_called()

    def test_fake_uses_workflow_runner_and_public_query_handoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.search.return_value = research_fixture()
            task = Candidate("local", "Private task text")
            run = create_run(Path(tmp), [task])
            resolve_source = Mock(
                side_effect=AssertionError("Text stages should never resolve a source repository")
            )
            self.assertTrue(
                execute_run(
                    run,
                    resolve_source,
                    bind_provider(self.provider, tools=self.tools),
                    monotonic() + 10,
                    stages=(PLAN, RESEARCH),
                )
            )
            resolve_source.assert_not_called()
            plan, research = self.provider.requests
            self.assertIn(task.text, plan.prompt)
            self.assertNotIn(task.text, research.prompt)
            self.assertIn("Find public adapter examples", research.prompt)
            self.assertEqual((run / task.key / RESEARCH.artifact).read_text(), research_fixture())
            stages = load_manifest(run)["tasks"][0]["stages"]
            self.assertEqual(stages["plan"]["status"], "complete")
            self.assertEqual(stages["research"]["status"], "complete")


class ProviderPolicyTests(unittest.TestCase):
    def setUp(self):
        self.provider = FakeProvider()
        self.search = Mock(return_value="Offline search")
        self.fetch = Mock(return_value="Offline fetch")
        self.tools = {SEARCH: self.search, FETCH: self.fetch}

    def test_rejects_incompatible_manifests_before_execution(self):
        manifest = self.provider.manifest
        invalid = (
            (None, "Missing provider manifest"),
            (replace(manifest, api_version=2), "Unsupported provider API version"),
            (replace(manifest, api_version=True), "Unsupported provider API version"),
            (replace(manifest, capabilities=()), "at least one role capability"),
            (replace(manifest, capabilities=manifest.capabilities * 2), "Duplicate provider capability"),
            (
                replace(manifest, capabilities=(RoleCapability("implement", frozenset()),)),
                "Unknown provider role",
            ),
            (
                replace(manifest, capabilities=(RoleCapability(ProviderRole.RESEARCH, frozenset({"*"})),)),
                "Invalid tool policy",
            ),
            (
                replace(manifest, capabilities=(RoleCapability(ProviderRole.PLAN, frozenset({SEARCH})),)),
                "does not permit tools",
            ),
        )
        for declaration, message in invalid:
            with self.subTest(message=message), patch.object(self.provider, "manifest", declaration):
                with self.assertRaisesRegex(ProviderCompatibilityError, message):
                    bind_provider(self.provider, tools=self.tools)
        self.assertEqual(self.provider.requests, [])

    def test_declared_tool_requires_an_explicit_host_handler(self):
        with self.assertRaisesRegex(ProviderCompatibilityError, "Host has not granted"):
            bind_provider(self.provider)
        self.assertEqual(self.provider.requests, [])

    def test_host_tools_cannot_be_called_outside_the_current_role_policy(self):
        cases = ((PLAN, SEARCH), (RESEARCH, FETCH), (RESEARCH, "shell"))
        for stage, tool in cases:
            with self.subTest(stage=stage.name, tool=tool):
                with patch.object(
                    self.provider, "run", side_effect=lambda request, call, tool=tool: call(tool, "input")
                ):
                    runner = bind_provider(self.provider, tools=self.tools)
                    with self.assertRaisesRegex(PermissionError, "Tool is not allowed"):
                        runner(stage, "prompt", Path("unused-workspace"), 3.0)
        self.search.assert_not_called()
        self.fetch.assert_not_called()

    def test_tool_access_expires_when_the_adapter_returns(self):
        with patch.object(self.provider, "run", return_value="result") as run:
            runner = bind_provider(self.provider, tools=self.tools)
            runner(RESEARCH, "prompt", Path("unused-workspace"), 3.0)
        call_tool = run.call_args.args[1]
        with self.assertRaisesRegex(PermissionError, "expired"):
            call_tool(SEARCH, "late call")
        self.search.assert_not_called()

    def test_tool_access_expires_at_the_deadline(self):
        runner = bind_provider(self.provider, tools=self.tools)
        with patch("sleepycrew.providers.monotonic", side_effect=(1, 2)):
            with self.assertRaisesRegex(PermissionError, "expired"):
                runner(RESEARCH, "prompt", Path("unused-workspace"), 1.0)
        self.search.assert_not_called()

    def test_rejects_malformed_output(self):
        for output in (None, {"text": "result"}, " \n"):
            with self.subTest(output=output), patch.object(self.provider, "run", return_value=output):
                runner = bind_provider(self.provider, tools=self.tools)
                with self.assertRaisesRegex(ProcessFailure, "must return non-empty text"):
                    runner(PLAN, "prompt", Path("unused-workspace"), 3.0)

    def test_live_configuration_rejects_extension_provider_names(self):
        config = {"miner": "miner", "runs": "runs", "projects": {"local": None}}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            for key in ("planning_provider", "research_provider"):
                with self.subTest(key=key), self.assertRaisesRegex(ValueError, f"{key} must be"):
                    path.write_text(
                        json.dumps({**config, key: "fake_provider:FakeProvider"}), encoding="utf-8"
                    )
                    read_config(path)
