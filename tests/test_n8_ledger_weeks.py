"""N8's filled-week count: a week with one blank rel_ret_7d is open, and a LATE row does not count."""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import n8_ledger_weeks as n8  # noqa: E402


HEADER = "week,side,symbol,rs30,fund_pct,rel_ret_7d,abs_ret_7d,filled_at,listed_at,fund_rule\n"


class FilledWeeks(unittest.TestCase):
    def write(self, body):
        self.tmp = tempfile.NamedTemporaryFile("w", delete=False, newline="")
        self.addCleanup(os.remove, self.tmp.name)
        self.tmp.write(HEADER + body)
        self.tmp.close()
        return self.tmp.name

    def test_a_blank_row_keeps_the_week_open(self):
        path = self.write(
            "2026-12-07,long,AAA,1,0.1,0.01,0.01,2026-12-15,,\n"
            "2026-12-14,long,BBB,1,0.1,,,,,\n"
            "2026-12-14,long,RIVER,1,0.1,,,,,\n")
        counted = n8.count_weeks(path)
        self.assertEqual(counted["weeks_filled"], ["2026-12-07"])
        self.assertEqual(counted["weeks_open"], ["2026-12-14"])
        self.assertEqual(counted["late_rows"], 1)

    def test_four_complete_weeks_are_ready(self):
        rows = "".join(
            f"2026-12-{day:02d},long,AAA,1,0.1,0.01,0.01,2026-12-15,,\n" for day in (7, 14, 21, 28))
        counted = n8.count_weeks(self.write(rows))
        self.assertEqual(len(counted["weeks_filled"]), n8.NEED)
        self.assertEqual(counted["weeks_open"], [])


if __name__ == "__main__":
    unittest.main()
