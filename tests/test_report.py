import base64
import hashlib
import json
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path

from sleepycrew.report import write_html_report


class ParsedReport(HTMLParser):
    def __init__(self, source):
        super().__init__()
        self.elements = []
        self.text = []
        self.feed(source)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.elements.append((tag, dict(attrs)))

    def handle_data(self, data):
        self.text.append(data)


class HtmlReportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.run = self.root / "run"
        self.task = {
            "key": "0123456789abcdef",
            "project": "personal",
            "status": "paused",
            "text": "Check the saved run",
            "stages": {},
        }
        self.directory = self.run / self.task["key"]
        self.directory.mkdir(parents=True)

    def render(self):
        manifest = self.run / "manifest.json"
        manifest.write_text(json.dumps({"schema": 1, "tasks": [self.task]}), encoding="utf-8")
        before = manifest.read_bytes()
        source = write_html_report(self.run).read_text(encoding="utf-8")
        self.assertEqual(manifest.read_bytes(), before)
        return source

    def test_policy_hash_covers_only_the_embedded_style(self):
        page = self.render()
        css = page.split("<style>")[1].split("</style>")[0]
        digest = base64.b64encode(hashlib.sha256(css.encode()).digest()).decode()
        self.assertIn(f"style-src 'sha256-{digest}'", page)
        self.assertNotIn("unsafe-inline", page)
        self.assertIn('<meta name="referrer" content="no-referrer">', page)

    def test_untrusted_text_stays_in_text_nodes(self):
        payload = (
            '"\' & </style><script src="https://example.invalid/p.js"></script>'
            '<img src=x onerror="alert(1)"><a href="javascript:alert(1)">click</a>'
        )
        self.task.update(
            project="project " + payload,
            status="status " + payload,
            text="task " + payload,
            verdict="verdict " + payload,
        )
        self.task["stages"]["plan"] = {
            "status": "stage " + payload,
            "agent": "agent " + payload,
            "error": "error " + payload,
            "artifact": "//example.invalid/PLAN.md",
        }
        (self.directory / "PLAN.md").touch()

        source = self.render()
        document = ParsedReport(source)
        self.assertIn("&quot;&#x27; &amp; &lt;/style&gt;", source)
        text_nodes = [node.strip() for node in document.text]
        for field in ("project", "status", "task", "verdict", "stage", "agent", "error"):
            self.assertIn(field + " " + payload, text_nodes)
        self.assertEqual(
            [attrs for tag, attrs in document.elements if tag == "a"],
            [{"href": "./0123456789abcdef/PLAN.md"}],
        )
        self.assertTrue(
            {tag for tag, _ in document.elements}
            <= {
                "html",
                "head",
                "meta",
                "title",
                "style",
                "body",
                "main",
                "h1",
                "h2",
                "p",
                "strong",
                "section",
                "table",
                "thead",
                "tbody",
                "th",
                "td",
                "tr",
                "a",
            }
        )
        for _, attrs in document.elements:
            self.assertTrue(
                attrs.keys() <= {"lang", "charset", "http-equiv", "name", "content", "class", "scope", "href"}
            )

    def test_durations_and_verdict_from_saved_values(self):
        self.task.update(status="needs_review", verdict="CHANGES_REQUIRED")
        self.task["stages"] = {
            "plan": {
                "status": "complete",
                "started_at": "2026-12-18T12:00:00+04:00",
                "finished_at": "2026-12-18T08:01:30Z",
            },
            "research": {
                "status": "failed",
                "started_at": "2026-12-18T08:01:30+00:00",
                "finished_at": "2026-12-18T08:01:31+00:00",
            },
            "implement": {
                "status": "running",
                "started_at": "2026-12-18T08:01:30Z",
                "finished_at": "2026-12-18T08:01:31Z",
            },
            "review": {"status": "complete", "started_at": "invalid"},
        }
        source = self.render()
        self.assertIn("<strong>Status</strong> needs_review", source)
        self.assertIn("<strong>Review verdict</strong> CHANGES_REQUIRED", source)
        self.assertIn("<td>claude</td><td>complete</td><td>90 s</td>", source)
        self.assertIn("<td>gemini</td><td>failed</td><td>1 s</td>", source)
        self.assertIn("<td>codex</td><td>running</td><td>Unavailable</td>", source)
        self.assertIn("<td>claude</td><td>complete</td><td>Unavailable</td>", source)

    def test_missing_or_invalid_timestamp_pairs(self):
        start = "2026-12-18T08:00:00+00:00"
        for started, finished in (
            (None, start),
            (start, 123),
            (start, "n/a"),
            (start, "2026-12-18T07:59:59+00:00"),
            (start, "2026-12-18T08:00:05"),
            ("2026-12-18", "2026-12-19"),
        ):
            with self.subTest(started=started, finished=finished):
                self.task["stages"]["plan"] = {
                    "status": "failed",
                    "started_at": started,
                    "finished_at": finished,
                }
                self.assertIn("<td>failed</td><td>Unavailable</td>", self.render())

    def test_links_only_to_known_regular_artifacts(self):
        outside = self.root / "outside.html"
        outside.write_text("<p>Outside the run</p>", encoding="utf-8")
        (self.directory / "PLAN.md").touch()
        (self.directory / "REVIEW.md").symlink_to(outside)
        (self.directory / "IMPLEMENTATION.md").mkdir()
        (self.directory / "CHANGES.patch").touch()
        (self.directory / "CHANGES.stat").symlink_to("PLAN.md")
        (self.run / "REPORT.html").symlink_to(outside)

        document = ParsedReport(self.render())
        self.assertEqual(
            [attrs["href"] for tag, attrs in document.elements if tag == "a"],
            ["./0123456789abcdef/PLAN.md", "./0123456789abcdef/CHANGES.patch"],
        )
        self.assertEqual(outside.read_text(encoding="utf-8"), "<p>Outside the run</p>")

        outside_directory = self.root / "outside-task"
        outside_directory.mkdir()
        (outside_directory / "PLAN.md").touch()
        self.directory.rename(self.run / "old-task")
        self.directory.symlink_to(outside_directory, target_is_directory=True)
        document = ParsedReport(self.render())
        self.assertFalse(any(tag == "a" for tag, _ in document.elements))

    def test_rejects_path_traversal_in_task_key(self):
        self.task["key"] = "../outside"
        with self.assertRaisesRegex(ValueError, "Invalid task key"):
            self.render()
        self.assertFalse((self.run / "REPORT.html").exists())

    def test_rejects_manifest_and_run_symlinks(self):
        self.render()
        alias = self.root / "aliased-run"
        alias.symlink_to(self.run, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "regular manifest"):
            write_html_report(alias)

        manifest = self.run / "manifest.json"
        outside = self.root / "manifest.json"
        manifest.rename(outside)
        manifest.symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "regular manifest"):
            write_html_report(self.run)
