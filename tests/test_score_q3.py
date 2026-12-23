"""Q3's report: every cell names train, validation and test, and the 2026 rows sit in test beside 2020-2025.

A cell that drops a period, or that folds the 2026 rows into the 2020-2025
window, would hide the reversal the item asks about. The check reads the
cell the scorer writes, not a copy of the numbers.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import score_q3  # noqa: E402


def cell(periods, reported):
    return {"periods": periods, "reported_2020_2025": reported}


class Q3Report(unittest.TestCase):
    def cells(self):
        path = os.path.join(os.path.dirname(__file__), "..", "results",
                            "2026-11-21_q3_ivrv.json")
        import json
        return json.load(open(path))["cells"]

    def test_the_scored_file_names_each_period_and_keeps_2026_beside_2020_2025(self):
        cells = self.cells()
        self.assertEqual(len(cells), 8)
        for row in cells:
            self.assertEqual(score_q3.report_gaps(row), [], row["asset"])

    def test_a_missing_period_is_a_gap(self):
        periods = {"train": {"episodes": 30}, "test": {"episodes": 8}}
        reported = {"episodes": 42, "start": "2020-01-01", "end": "2025-12-31"}
        gaps = score_q3.report_gaps(cell(periods, reported))
        self.assertIn("validation", gaps)

    def test_2026_folded_into_the_reported_window_is_a_gap(self):
        periods = {"train": {"episodes": 30}, "validation": {"episodes": 12},
                   "test": {"episodes": 8}}
        reported = {"episodes": 50, "end": "2026-12-31"}
        gaps = score_q3.report_gaps(cell(periods, reported))
        self.assertIn("2026 inside reported window", gaps)

    def test_a_missing_reported_window_is_a_gap(self):
        periods = {"train": {"episodes": 30}, "validation": {"episodes": 12},
                   "test": {"episodes": 8}}
        gaps = score_q3.report_gaps(cell(periods, {}))
        self.assertIn("2020-2025 window missing", gaps)


if __name__ == "__main__":
    unittest.main()
