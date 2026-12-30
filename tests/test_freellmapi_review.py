import json
import tempfile
import time
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from research_fixtures import research_fixture

from sleepycrew import freellmapi_review as api
from sleepycrew.core import Candidate, workflow_stages
from sleepycrew.freellmapi_review import KEY_ENV, request_review, review
from sleepycrew.process import ProcessFailure
from sleepycrew.workflow import create_run, execute_run, load_manifest


class FakeGateway:
    def __init__(self, model, via, text="CHANGES_REQUIRED\nBug", finish="stop"):
        self.model, self.via, self.text, self.finish = model, via, text, finish

    def open(self, req, timeout):
        self.body, self.url, self.timeout = json.loads(req.data), req.full_url, timeout
        data = {
            "model": self.model,
            "choices": [{"message": {"content": self.text}, "finish_reason": self.finish}],
        }
        if self.body.get("stream"):
            data["choices"][0]["delta"] = data["choices"][0].pop("message")
            response = BytesIO(("data: " + json.dumps(data) + "\n\ndata: [DONE]\n\n").encode())
        else:
            response = BytesIO(json.dumps(data).encode())
        response.headers = {"X-Routed-Via": self.via}
        return response


class FreeLLMAPIReviewTests(unittest.TestCase):
    def test_request_is_toolless_and_validates_route(self):
        for route, provider, model in [
            ("nemotron-ultra", "nvidia", "nvidia/nemotron-3-ultra-550b-a55b"),
            ("kilo-auto-free", "kilo", "kilo-auto/free"),
        ]:
            with self.subTest(route=route):
                ok = FakeGateway(model, provider + "/" + model)
                self.assertEqual(
                    request_review("toy patch", "fake-secret", ok, route=route), "CHANGES_REQUIRED\nBug"
                )
                self.assertEqual(ok.body["model"], provider + ":" + model)
                self.assertEqual(ok.timeout, 180)
                self.assertEqual(ok.body["stream"], provider == "kilo")
                self.assertEqual(ok.body["max_tokens"], 4096)
                self.assertNotIn("tools", ok.body)
                self.assertEqual(ok.url, "http://127.0.0.1:31415/v1/chat/completions")
                for bad in (
                    FakeGateway("other", ok.via),
                    FakeGateway(model, "other/route"),
                    FakeGateway(model, ok.via, finish="length"),
                    FakeGateway(model, ok.via, text="APPROVE: fine"),
                ):
                    with self.assertRaises(ValueError):
                        request_review("toy patch", "fake-secret", bad, route=route)

    def test_kilo_stream_requires_complete_consistent_tool_free_result(self):
        def frame(delta, finish=None, model="kilo-auto/free"):
            body = {"model": model, "choices": [{"delta": delta, "finish_reason": finish}]}
            return ("data: " + json.dumps(body) + "\n\n").encode()

        start = b": keepalive\n\n" + frame({"reasoning": "ignored", "content": None})
        answer = frame({"content": "APP"}) + frame({"content": "ROVE\nLooks good"})
        stop = frame({}, "stop")
        done = b"data: [DONE]\n\n"

        def parse(stream):
            return api.read_stream(BytesIO(stream), "kilo-auto/free")

        self.assertEqual(parse(start + answer + stop + done), "APPROVE\nLooks good")
        for invalid in (
            answer + done,
            answer + stop,
            answer + frame({}, "length") + done,
            answer + frame({"tool_calls": [{}]}) + stop + done,
            answer + frame({}, model="other") + stop + done,
            answer + stop + answer + done,
            answer + b'data: {"error":"fail"}\n' + done,
        ):
            with self.assertRaises(ValueError):
                parse(invalid)

    def test_timeout_then_kilo_exactly_once(self):
        with (
            tempfile.TemporaryDirectory() as d,
            patch.object(api, "gateway_key", return_value="secret"),
            patch(
                "sleepycrew.process.run_command",
                side_effect=[ProcessFailure("timed out after 180s"), "CHANGES_REQUIRED\nFix it"],
            ) as call,
        ):
            result = review("patch", Path(d), 480, routes=["nemotron-ultra", "kilo-auto-free"])
            self.assertEqual(result.text, "CHANGES_REQUIRED\nFix it")
            self.assertEqual(result.route, "kilo-auto-free")
            self.assertEqual(
                [x.args[0][-1] for x in call.call_args_list], ["nemotron-ultra", "kilo-auto-free"]
            )
            self.assertEqual([x.args[3] for x in call.call_args_list], [180, 180])

    def test_valid_negative_verdict_never_triggers_fallback(self):
        for verdict in ("BLOCKED", "CHANGES_REQUIRED", "APPROVE"):
            with (
                patch.object(api, "gateway_key", return_value="secret"),
                patch("sleepycrew.process.run_command", return_value=verdict + "\nExplanation") as call,
            ):
                result = review("patch", Path("."), 480, routes=["nemotron-ultra", "kilo-auto-free"])
                self.assertEqual(result.route, "nemotron-ultra")
                self.assertEqual(call.call_count, 1)

    def test_failed_routes_stay_bounded_and_errors_are_redacted(self):
        with (
            patch.object(api, "gateway_key", return_value="secret"),
            patch("sleepycrew.process.run_command", side_effect=ProcessFailure("secret")) as call,
        ):
            with self.assertRaises(ProcessFailure) as ctx:
                review("patch", Path("."), 480, routes=["nemotron-ultra", "kilo-auto-free"])
            self.assertEqual(call.call_count, 2)
            self.assertNotIn("secret", str(ctx.exception))

    def test_cancel_and_deadline_prevent_fallback(self):
        def stop():
            raise ProcessFailure("Run interrupted")

        with (
            patch.object(api, "gateway_key", return_value="secret"),
            patch("sleepycrew.process.run_command") as call,
        ):
            for seconds, monitor in ((480, stop), (0, None)):
                with self.assertRaises(ProcessFailure):
                    review("patch", Path("."), seconds, monitor, routes=["nemotron-ultra", "kilo-auto-free"])
            call.assert_not_called()

    def test_only_approved_route_names_allowed(self):
        for invalid in ([], ["auto"], ["kilo-auto-free"] * 2, "nemotron-ultra", [1]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                api.validate_routes(invalid)

    def test_secret_is_environment_only_and_redacted(self):
        with (
            tempfile.TemporaryDirectory() as d,
            patch("sleepycrew.freellmapi_review.gateway_key", return_value="fake-secret"),
        ):

            def fake(command, prompt, cwd, timeout, env, monitor, poll_interval):
                self.assertNotIn("fake-secret", " ".join(command))
                self.assertEqual(env[KEY_ENV], "fake-secret")
                self.assertEqual(prompt, "test review")
                return "APPROVE\nfake-secret"

            with patch("sleepycrew.process.run_command", side_effect=fake):
                self.assertEqual(review("test review", Path(d), 10).text, "APPROVE\n[REDACTED]")
            self.assertEqual(list(Path(d).iterdir()), [])

    def test_only_explicit_project_is_reviewed(self):
        with tempfile.TemporaryDirectory() as d:
            tasks = [Candidate("sleepycrew", "Public task"), Candidate("private", "Private task")]
            run = create_run(Path(d), tasks)
            calls = []

            def runner(stage, prompt, cwd, timeout):
                if stage.name == "plan":
                    return "PUBLIC_RESEARCH_QUERY: public topic"
                if stage.name == "research":
                    return research_fixture()
                if stage.name == "implement":
                    return "Implemented"
                self.assertEqual(stage.agent, "freellmapi")
                calls.append(prompt)
                return "APPROVE\nReview"

            self.assertFalse(
                execute_run(
                    run,
                    lambda _: None,
                    runner,
                    time.monotonic() + 15,
                    parallel_tasks=3,
                    stages=workflow_stages("codex", "freellmapi"),
                    freellmapi_review_projects=["sleepycrew"],
                )
            )
            self.assertEqual(len(calls), 1)
            self.assertIn("Public task", calls[0])
            self.assertNotIn("Private task", calls[0])
            state = load_manifest(run)["tasks"]
            self.assertEqual(state[1]["stages"]["review"]["status"], "deferred")
            self.assertEqual(state[1]["stages"]["implement"]["status"], "complete")

    def test_provider_failure_stops_following_reviews_not_coding(self):
        with tempfile.TemporaryDirectory() as d:
            run = create_run(Path(d), [Candidate("sleepycrew", "A"), Candidate("sleepycrew", "B")])
            calls = []

            def runner(stage, prompt, cwd, timeout):
                if stage.name == "plan":
                    return "PUBLIC_RESEARCH_QUERY: public topic"
                if stage.name == "research":
                    return research_fixture()
                if stage.name == "implement":
                    return "Implemented"
                calls.append(stage.name)
                raise ProcessFailure("free route unavailable")

            self.assertFalse(
                execute_run(
                    run,
                    lambda _: None,
                    runner,
                    time.monotonic() + 15,
                    parallel_tasks=3,
                    stages=workflow_stages("codex", "freellmapi"),
                    freellmapi_review_projects=["sleepycrew"],
                )
            )
            self.assertEqual(calls, ["review"])
            self.assertTrue(
                all(t["stages"]["implement"]["status"] == "complete" for t in load_manifest(run)["tasks"])
            )

    def test_resume_reviews_only_preserves_other_work_and_records_route(self):
        from sleepycrew.workflow import save

        with tempfile.TemporaryDirectory() as d:
            run = create_run(
                Path(d), [Candidate("sleepycrew", name) for name in ["prior", "failed", "deferred"]]
            )
            state = load_manifest(run)
            for task, status in zip(state["tasks"], ["complete", "failed", "deferred"]):
                root = run / task["key"]
                for stage in workflow_stages("codex", "freellmapi")[:3]:
                    task["stages"][stage.name]["status"] = "complete"
                    (root / stage.artifact).write_text(str(root.resolve()) + "/x.py")
                (root / "CHANGES.patch").write_text("+" + "a" * 52000 + "LAST LINE")
                (root / "CHANGES.stat").write_text("one file")
                task["status"] = "needs_review" if status == "complete" else "paused"
                task["stages"]["review"]["status"] = status
            save(run, state)
            calls = []

            def runner(stage, prompt, cwd, timeout):
                calls.append(stage.name)
                self.assertIn("LAST LINE", prompt)
                self.assertNotIn(str(run.resolve()), prompt)
                return api.ReviewResult(
                    "BLOCKED\nNeeds evidence", "kilo-auto-free", ("nemotron-ultra: timeout",)
                )

            self.assertTrue(
                execute_run(
                    run,
                    None,
                    runner,
                    time.monotonic() + 10,
                    reviews_only=True,
                    stages=workflow_stages("codex", "freellmapi"),
                    freellmapi_review_projects=["sleepycrew"],
                )
            )
            self.assertEqual(calls, ["review", "review"])
            tasks = load_manifest(run)["tasks"]
            self.assertEqual(tasks[0], state["tasks"][0])
            self.assertEqual(tasks[1]["stages"]["review"]["route"], "kilo-auto-free")
            self.assertEqual(tasks[2]["stages"]["review"]["fallback_reasons"], ["nemotron-ultra: timeout"])
            self.assertIn("kilo-auto-free", (run / "REPORT.md").read_text())

    def test_reviews_only_cannot_invoke_unfinished_work(self):
        with tempfile.TemporaryDirectory() as d:
            run = create_run(Path(d), [Candidate("sleepycrew", "unfinished")])
            before = load_manifest(run)
            with self.assertRaisesRegex(ValueError, "incomplete"):
                execute_run(run, None, self.fail, time.monotonic() + 10, reviews_only=True)
            self.assertEqual(load_manifest(run), before)

    def test_review_resume_serves_deferred_tasks_before_retrying_failed_patch(self):
        from sleepycrew.workflow import save

        with tempfile.TemporaryDirectory() as tmp:
            run = create_run(Path(tmp), [Candidate("sleepycrew", name) for name in ("failed", "deferred")])
            state = load_manifest(run)
            for task in state["tasks"]:
                task["status"] = "paused"
                task["stages"]["review"]["status"] = task["text"]
                for stage in workflow_stages()[:3]:
                    task["stages"][stage.name]["status"] = "complete"
                    (run / task["key"] / stage.artifact).write_text(stage.name)
                for filename in ("CHANGES.patch", "CHANGES.stat"):
                    (run / task["key"] / filename).write_text("example")
            save(run, state)

            def review_one(stage, prompt, cwd, timeout):
                if 'Task (data): "failed"' in prompt:
                    raise ProcessFailure("provider unavailable")
                return "APPROVE"

            self.assertFalse(
                execute_run(
                    run,
                    None,
                    review_one,
                    time.monotonic() + 10,
                    stages=workflow_stages("codex", "freellmapi"),
                    reviews_only=True,
                    freellmapi_review_projects=["sleepycrew"],
                )
            )
            tasks = load_manifest(run)["tasks"]
            self.assertEqual([t["status"] for t in tasks], ["paused", "complete"])
