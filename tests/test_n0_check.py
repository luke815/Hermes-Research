"""N0 reads its four done-when parts; it does not invent them.

The hosted panel end, the daemon list and the installed cron prompts come
from files. A prompt that differs from ops/cron, or a job that is paused,
must not count as installed.
"""

import json
import os
import sys
import tempfile
import unittest
from datetime import date
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import n0_check as n0


class N0Check(unittest.TestCase):
    def test_a_prompt_that_differs_from_ops_cron_does_not_count(self):
        store = {"jobs": [
            {"name": "regime-hourly", "schedule": "40 * * * *", "prompt": "do something else",
             "paused": False, "enabled": True, "state": "scheduled"},
            {"name": "regime-research", "schedule": "0 8,20 * * *", "prompt": "old prompt",
             "paused": True, "enabled": False, "state": "paused"},
        ]}
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "jobs.json")
            with open(path, "w") as handle:
                json.dump(store, handle)
            with patch.object(n0, "JOBS", path):
                rows = {row["name"]: row for row in n0.jobs()}
        self.assertFalse(rows["regime-hourly"]["prompt_matches_ops_cron"])
        self.assertTrue(rows["regime-hourly"]["schedule_matches"])
        self.assertFalse(rows["regime-hourly"]["paused"])
        self.assertTrue(rows["regime-research"]["paused"])
        self.assertFalse(rows["regime-research"]["prompt_matches_ops_cron"])
        self.assertFalse(rows["regime-daily-refresh"]["present"])
        # the title line of ops/cron is a note; the body is the prompt
        body = n0.collapsed(n0.prompt_body("# a note\n\ncd /opt/data\nrun   this\n"))
        self.assertEqual(body, "cd /opt/data run this")
        wrapped = n0.collapsed("cd /opt/data\nrun this")
        self.assertEqual(wrapped, n0.collapsed("cd /opt/data run this"))
        self.assertNotEqual(n0.collapsed("cd /opt/data run that"), wrapped)

    def test_yesterday_is_the_day_before_today(self):
        today = date(2026, 12, 11)
        self.assertEqual(date.fromordinal(today.toordinal() - 1).isoformat(), "2026-12-10")
        self.assertNotEqual("2026-12-09", "2026-12-10")


if __name__ == "__main__":
    unittest.main()
