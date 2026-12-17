"""The alt long/short ledger keeps each week's list as first written (2026-12-17 review).

On 2026-12-17 a recompute of Monday 2026-12-14, after that week's 2026-12-15 entry close, appended RIVER to a list
written on 2026-12-15 (commit 1b92cf6). Now a week with any row is never appended to, new rows say when they were
listed, the RIVER row stays in the file but is never filled or scored, the ledger names its first week and the next
exit close, and abs_ret_7d reads the same carried exit close rel_ret_7d does. Every test writes a temporary ledger.
"""

import csv
import os
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import alt_ls_board as board  # noqa: E402

DAYS = pd.date_range("2026-11-01", "2026-12-26", freq="D")


def lists(**names):
    """A selection frame as select() returns it: symbol index, rs30 and fund_pct."""
    return pd.DataFrame({"rs30": [names[s] for s in names], "fund_pct": 0.5}, index=list(names))


class Ledger(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "results", "ls_ledger.csv")
        self.patch = mock.patch.object(board, "LEDGER", self.path)
        self.patch.start()
        self.closes = pd.DataFrame({s: np.linspace(1.0, 1.0 + i, len(DAYS)) for i, s in
                                    enumerate(["AAA", "BBB", "CCC", "RIVER"], start=1)}, index=DAYS)
        self.btc = pd.Series(np.linspace(100.0, 110.0, len(DAYS)), index=DAYS)

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def update(self, week, longs, shorts, today, closes=None):
        return board.update_ledger(week, longs, shorts, self.closes if closes is None else closes, pd.DataFrame(),
                                   self.btc, today=today)

    def rows(self):
        with open(self.path) as fh:
            return list(csv.DictReader(fh))

    def write_old_ledger(self, lines):
        os.makedirs(os.path.dirname(self.path))
        with open(self.path, "w") as fh:
            fh.write("week,side,symbol,rs30,fund_pct,rel_ret_7d,abs_ret_7d,filled_at\n" + "".join(lines))

    def test_a_week_is_frozen_at_its_first_write(self):
        self.update("2026-12-14", lists(AAA=0.9), lists(BBB=-0.4), today="2026-12-15")
        # two days later a recompute of the same Monday would add CCC and drop AAA: nothing changes
        self.update("2026-12-14", lists(CCC=0.95), lists(BBB=-0.4, AAA=-0.5), today="2026-12-17")
        got = [(r["week"], r["side"], r["symbol"], r["listed_at"]) for r in self.rows()]
        self.assertEqual(got, [("2026-12-14", "long", "AAA", "2026-12-15"), ("2026-12-14", "short", "BBB", "2026-12-15")])
        # the next Monday is a new week and is written
        self.update("2026-12-21", lists(CCC=0.95), lists(BBB=-0.4), today="2026-12-22")
        self.assertEqual([r["symbol"] for r in self.rows() if r["week"] == "2026-12-21"], ["CCC", "BBB"])

    def test_new_rows_carry_listed_at_and_old_rows_stay_valid(self):
        self.write_old_ledger(["2026-12-07,long,AAA,0.5000,0.300,,,\n"])
        ledger = self.update("2026-12-14", lists(CCC=0.9), lists(BBB=-0.4), today="2026-12-16",
                             closes=self.closes.loc[:"2026-12-16"])
        rows = self.rows()
        self.assertEqual(list(rows[0]), board.LEDGER_FIELDS)
        # each new column is appended last (listed_at, then fund_rule on 2026-12-17): no column position moves
        self.assertEqual(board.LEDGER_FIELDS[:9], ["week", "side", "symbol", "rs30", "fund_pct", "rel_ret_7d",
                                                   "abs_ret_7d", "filled_at", "listed_at"])
        old = rows[0]
        self.assertEqual((old["week"], old["symbol"], old["listed_at"]), ("2026-12-07", "AAA", ""))
        self.assertTrue(old["rel_ret_7d"])  # an old row without the column is still filled
        self.assertEqual(old["filled_at"], "2026-12-15")
        self.assertEqual([r["listed_at"] for r in rows[1:]], ["2026-12-16", "2026-12-16"])
        self.assertEqual(ledger["filled"], 1)

    def test_the_late_river_row_is_kept_but_never_filled_or_scored(self):
        self.assertIn(("2026-12-14", "long", "RIVER"), board.LATE)
        self.write_old_ledger(["2026-12-14,long,AAA,1.9903,0.307,,,\n", "2026-12-14,short,BBB,-0.2818,0.464,,,\n",
                               "2026-12-14,long,RIVER,0.7143,0.624,,,\n"])
        ledger = self.update("2026-12-21", lists(CCC=0.9), lists(BBB=-0.4), today="2026-12-24")
        by = {(r["week"], r["symbol"]): r for r in self.rows()}
        self.assertTrue(by[("2026-12-14", "AAA")]["rel_ret_7d"])  # the 12-14 week has filled
        river = by[("2026-12-14", "RIVER")]
        self.assertEqual((river["rel_ret_7d"], river["abs_ret_7d"], river["filled_at"]), ("", "", ""))
        self.assertEqual(ledger["late"], [{"week": "2026-12-14", "side": "long", "symbol": "RIVER", "listed_at": None}])
        self.assertEqual((ledger["rows"], ledger["filled"], ledger["weeks_filled"]), (5, 2, 1))
        self.assertEqual((ledger["long"]["n"], ledger["short"]["n"]), (1, 1))

    def test_first_week_and_next_fill_close(self):
        self.write_old_ledger(["2026-12-07,long,AAA,0.5000,0.300,,,\n"])
        short = self.closes.loc[:"2026-12-16"]  # the 12-07 week's exit close (12-15) is in; 12-14's (12-22) is not
        ledger = self.update("2026-12-14", lists(CCC=0.9), lists(BBB=-0.4), today="2026-12-16", closes=short)
        self.assertEqual(ledger["first_week"], "2026-12-07")
        self.assertEqual(ledger["next_fill_close"], "2026-12-22")
        ledger = self.update("2026-12-14", lists(CCC=0.9), lists(BBB=-0.4), today="2026-12-24")
        self.assertEqual(ledger["weeks_filled"], 2)
        self.assertIsNone(ledger["next_fill_close"])

    def test_a_row_that_cannot_fill_does_not_pin_next_fill_close_to_the_past(self):
        # GONE has no entry close (a panel_xs hole on Tuesday 12-08), so its 12-07 row never fills
        closes = self.closes.copy()
        closes["GONE"] = 1.0
        closes.loc[pd.Timestamp("2026-12-08"), "GONE"] = np.nan
        self.write_old_ledger(["2026-12-07,long,GONE,0.5000,0.300,,,\n", "2026-12-07,short,AAA,-0.5000,0.300,,,\n"])
        ledger = self.update("2026-12-14", lists(CCC=0.9), lists(BBB=-0.4), today="2026-12-20",
                             closes=closes.loc[:"2026-12-20"])
        gone = next(r for r in self.rows() if r["symbol"] == "GONE")
        self.assertEqual(gone["rel_ret_7d"], "")
        self.assertEqual(ledger["weeks_filled"], 1)
        self.assertEqual(ledger["next_fill_close"], "2026-12-22")  # the 12-14 week's, not GONE's 12-15
        ledger = self.update("2026-12-14", lists(CCC=0.9), lists(BBB=-0.4), today="2026-12-24", closes=closes)
        self.assertEqual(ledger["weeks_filled"], 2)
        self.assertIsNone(ledger["next_fill_close"])  # only GONE is open, and its exit close is in the past

    def test_abs_ret_reads_the_carried_exit_close_like_rel_ret(self):
        closes = self.closes.copy()
        exit_day = pd.Timestamp("2026-12-22")  # Monday 12-14 + 1 + 7
        closes.loc[exit_day, "AAA"] = np.nan  # AAA has no close on the exit day; the others do
        self.update("2026-12-14", lists(AAA=0.9), lists(BBB=-0.4), today="2026-12-15", closes=closes)
        ledger = self.update("2026-12-14", lists(AAA=0.9), lists(BBB=-0.4), today="2026-12-24", closes=closes)
        aaa = next(r for r in self.rows() if r["symbol"] == "AAA")
        entry, carried = closes.loc["2026-12-15", "AAA"], closes.loc["2026-12-21", "AAA"]
        self.assertEqual(aaa["abs_ret_7d"], f"{carried / entry - 1:.4f}")  # was 'nan'
        btc = self.btc.loc[exit_day] / self.btc.loc["2026-12-15"] - 1
        self.assertEqual(aaa["rel_ret_7d"], f"{(carried / entry - 1) - btc:.4f}")
        self.assertEqual(ledger["filled"], 2)


if __name__ == "__main__":
    unittest.main()
