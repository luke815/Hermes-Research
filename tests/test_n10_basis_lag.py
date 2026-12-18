"""The hourly line lists a basis stem only when that column's last row is blank.

A line that still names basis_btc or basis_eth is not clear, whatever else it
says. A line whose source_lag is empty, with both columns present through the
panel's last row, is clear.
"""

import json
import os
import tempfile
import unittest

import scripts.n10_basis_lag as lag


def _write(root, day, source_lag, panel_rows):
    results = os.path.join(root, "results")
    os.makedirs(results)
    with open(os.path.join(results, f"{day}_hourly.json"), "w") as handle:
        json.dump({"verify_panel": "PASS", "source_lag": source_lag}, handle)
    data = os.path.join(root, "data")
    os.makedirs(data)
    lines = ["date,basis_btc,basis_eth"] + panel_rows
    with open(os.path.join(data, "panel.csv"), "w") as handle:
        handle.write("\n".join(lines) + "\n")


class BasisLag(unittest.TestCase):
    def test_a_line_that_names_basis_is_not_clear(self):
        with tempfile.TemporaryDirectory() as root:
            _write(root, "2026-12-18", {"basis_btc": "2026-11-28", "basis_eth": "2026-11-28"},
                   ["2026-12-16,1.0,2.0", "2026-12-17,,"])
            got = lag.payload_for("2026-12-18", root)
        self.assertEqual(got["listed"], ["basis_btc", "basis_eth"])
        self.assertFalse(got["clear"])

    def test_an_empty_lag_with_both_columns_through_the_end_is_clear(self):
        with tempfile.TemporaryDirectory() as root:
            _write(root, "2026-12-18", {},
                   ["2026-12-16,1.0,2.0", "2026-12-17,1.5,2.5"])
            got = lag.payload_for("2026-12-18", root)
        self.assertEqual(got["listed"], [])
        self.assertTrue(got["clear"])
        self.assertEqual(got["basis_last"], {"basis_btc": "2026-12-17", "basis_eth": "2026-12-17"})


if __name__ == "__main__":
    unittest.main()
