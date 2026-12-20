"""N0d: the reading of the CAKEUSDT file against its manifest can fail.

A reading that reports the file shrunk when it grew, or that reports a decision
the backlog line does not carry, would hide the block this item is waiting on.
"""

import csv
import json
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "scripts"))

import n0d_cake  # noqa: E402


class CakeReading(unittest.TestCase):
    def test_the_file_is_read_against_the_manifest_and_no_decision_is_invented(self):
        got = n0d_cake.read()
        with open(os.path.join(REPO, n0d_cake.MANIFEST)) as handle:
            entry = json.load(handle)["entries"][n0d_cake.NAME]
        path = os.path.join(REPO, n0d_cake.REL, n0d_cake.NAME)
        with open(path, newline="") as handle:
            rows = list(csv.DictReader(handle))
        dates = [r["date"] for r in rows if r.get("date")]
        self.assertEqual(got["manifest_entry"]["bytes"], entry["bytes"])
        self.assertEqual(got["now_bytes"], os.stat(path).st_size)
        self.assertEqual(got["bytes_delta"], os.stat(path).st_size - entry["bytes"])
        self.assertEqual(got["shrunk"], os.stat(path).st_size < entry["bytes"])
        self.assertEqual(got["span"], [dates[0], dates[-1]])
        self.assertIs(got["owner_decision_on_line"], False)


if __name__ == "__main__":
    unittest.main()
