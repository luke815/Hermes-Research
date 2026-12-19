"""B1's freshness reading: a file older than the limit is stale, a missing one too."""

import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import b1_inputs as b1  # noqa: E402


class Ages(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)

    def touch(self, rel, stamp):
        path = os.path.join(self.dir, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        open(path, "w").close()
        os.utime(path, (stamp, stamp))
        return path

    def test_a_file_past_the_limit_is_stale(self):
        saved = b1.FILES
        b1.FILES = ("data/raw/top100_daily.json",)
        try:
            self.touch("data/raw/top100_daily.json",
                       datetime(2026, 11, 5, tzinfo=timezone.utc).timestamp())
            rows = b1.ages("2026-12-19", self.dir)
        finally:
            b1.FILES = saved
        self.assertEqual(rows[0]["age_days"], 44)
        self.assertGreater(rows[0]["age_days"], b1.LIMIT_DAYS)

    def test_a_missing_file_is_not_current(self):
        saved = b1.FILES
        b1.FILES = ("data/betas.json",)
        try:
            rows = b1.ages("2026-12-19", self.dir)
        finally:
            b1.FILES = saved
        self.assertFalse(rows[0]["exists"])
        self.assertIsNone(rows[0]["age_days"])


if __name__ == "__main__":
    unittest.main()
