import sys
import tempfile
import time
import unittest
from pathlib import Path

from sleepycrew.process import ProcessFailure, run_command
from sleepycrew.quota import QuotaUnavailable, enforce_weekly, weekly_left


class QuotaTests(unittest.TestCase):
    def test_weekly_primary_identified_by_duration_not_field_name(self):
        now = int(time.time())
        data = {
            "rateLimitsByLimitId": {
                "codex": {
                    "primary": {"usedPercent": 10, "windowDurationMins": 10080, "resetsAt": now + 600},
                    "secondary": None,
                }
            }
        }
        self.assertEqual(weekly_left(data, now), 90)
        data["rateLimitsByLimitId"]["codex"]["primary"]["windowDurationMins"] = 300
        with self.assertRaises(QuotaUnavailable):
            weekly_left(data, now)

    def test_missing_or_expired_weekly_window_fails_closed(self):
        now = int(time.time())
        for data in (
            {},
            {"rateLimits": {"primary": {"usedPercent": 0, "windowDurationMins": 10080, "resetsAt": now - 1}}},
        ):
            with self.subTest(data=data), self.assertRaises(QuotaUnavailable):
                weekly_left(data, now)

    def test_guard_stops_at_buffer_above_floor(self):
        with self.assertRaises(QuotaUnavailable):
            enforce_weekly(60, 50, 10)
        self.assertEqual(enforce_weekly(61, 50, 10), 61)

    def test_running_process_is_stopped_when_monitor_rejects(self):
        def stop():
            raise ProcessFailure("weekly reserve reached")

        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(ProcessFailure, "weekly reserve"):
                run_command(
                    [sys.executable, "-c", "import time; time.sleep(10)"],
                    "",
                    Path(d),
                    5,
                    monitor=stop,
                    poll_interval=0.05,
                )
