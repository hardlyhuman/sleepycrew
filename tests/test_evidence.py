import json
import unittest

from research_fixtures import research_fixture

from sleepycrew.evidence import MAX_RESEARCH_CHARS, validate_research


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.brief = research_fixture()
        self.body, block = self.brief.split("```json\n")
        self.entries = json.loads(block.removesuffix("```\n"))

    def with_entries(self, entries):
        return self.body + "```json\n" + json.dumps(entries) + "\n```\n"

    def test_valid_unsupported_and_mixed_briefs(self):
        self.assertEqual(
            validate_research(self.brief),
            {
                "verified": ["C1"],
                "unverified": [],
                "unsupported": [],
            },
        )
        self.assertEqual(
            validate_research(research_fixture("unsupported")),
            {
                "verified": [],
                "unverified": [],
                "unsupported": ["C1"],
            },
        )
        self.assertEqual(
            validate_research(research_fixture("mixed")),
            {
                "verified": ["C1"],
                "unverified": ["C3"],
                "unsupported": ["C2"],
            },
        )

    def test_missing_fields_and_bad_url_are_actionable(self):
        malformed = research_fixture("malformed")
        with self.assertRaisesRegex(ValueError, "entry 1 is missing uncertainty"):
            validate_research(malformed)
        with self.assertRaisesRegex(ValueError, r"entry 1 \(C1\) URL 1 must be an absolute HTTP\(S\) URL"):
            validate_research(
                malformed.replace('"evidence_type"', '"uncertainty": "One month.", "evidence_type"')
            )

    def test_source_urls_use_absolute_http_syntax(self):
        for url in (
            "//harbor.example/report",
            "file:///tmp/report",
            "https://bad host.example/report",
            "https://harbor.example:65536/",
            "https://harbor.example:/",
            "https://harbor.example/%2z",
            "https://user:pass@harbor.example/report",
            "https://[2001:db8::garbage]/",
            "https://-harbor.example/",
            "https://harbor.example/a\\b",
            "https://harbor.example/a<b",
        ):
            with self.subTest(url=url), self.assertRaisesRegex(ValueError, "URL 1 must be"):
                validate_research(self.with_entries([dict(self.entries[0], urls=[url])]))
        entry = dict(self.entries[0], urls=["https://[2001:db8::1]:8443/a?b=%C3%A9#c"])
        self.assertEqual(validate_research(self.with_entries([entry]))["verified"], ["C1"])

    def test_duplicate_ids_and_fields_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "entry 2 repeats claim ID C1"):
            validate_research(self.with_entries(self.entries * 2))
        with self.assertRaisesRegex(ValueError, "JSON objects must not repeat fields"):
            validate_research(self.brief.replace('"id": "C1"', '"id": "C2", "id": "C1"'))

    def test_status_requires_consistent_urls_and_evidence_type(self):
        for changes, message in (
            ({"verification_status": "unsupported"}, "needs empty urls"),
            ({"verification_status": "unsupported", "urls": []}, "evidence_type set to 'none'"),
            ({"urls": []}, "needs source URLs and an evidence type"),
            ({"evidence_type": "none"}, "needs source URLs and an evidence type"),
            ({"verification_status": "confirmed"}, "needs verification_status"),
        ):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, message):
                validate_research(self.with_entries([dict(self.entries[0], **changes)]))

    def test_findings_match_register_ids_statuses_and_text(self):
        for brief, message in (
            (self.brief.replace("[C1]", "[C99]"), "references unknown claim C99"),
            (self.brief.replace("**Verified**", "**Unsupported**"), "match the register's status"),
            (self.brief.replace("twelve inspections", "nine inspections", 1), "match the register's status"),
            (self.brief.replace("- [C1] **Verified** ", ""), "needs a claim bullet"),
            (self.brief.replace(self.body.splitlines()[2], ""), "needs a finding for registered claim C1"),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                validate_research(brief)

    def test_register_must_be_complete_and_fit_in_handoff(self):
        for brief, message in (
            ("Research without evidence.", "needs a final"),
            (research_fixture("truncated"), "complete ```json fenced block"),
            (self.brief.replace('"id": "C1",', '"id":', 1), "Invalid register JSON on line"),
            (self.brief + "Other prose after the register.", "complete ```json fenced block"),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                validate_research(brief)
        sized = self.brief.replace(
            "# Research brief", "# Research brief" + "a" * (MAX_RESEARCH_CHARS - len(self.brief)), 1
        )
        self.assertEqual(len(sized), MAX_RESEARCH_CHARS)
        self.assertEqual(validate_research(sized)["verified"], ["C1"])
        with self.assertRaisesRegex(ValueError, "exceeds 30,000 characters"):
            validate_research(sized + "\n")
