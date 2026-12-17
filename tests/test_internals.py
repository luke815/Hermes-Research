"""internals.py on the panel it will meet on the box (dashboard audit 2026-12-11, item 7).

A breadth share counted names with no close, or too little history, as "not above": two rising names and one dead
file read 0.667. It read every venue's file, so the stopped Bybit and OKX history files sat in the denominator.
It dated the key at the newest row even when only a few names had one, printed 'no panel' and exited 0 with
nothing written, and labelled the A1 daily-sum funding as per funding interval. After the 2026-11-23 and
11-29..12-05 panel_xs holes no name had a full 50-day window, and a key of nulls was published as the breadth; now
fewer than half the names with a full window is THIN-BREADTH, exit 3, nothing written.
"""

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import internals  # noqa: E402

END = "2026-12-09"


class Internals(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.panel = os.path.join(self.tmp.name, "panel_xs")
        os.makedirs(self.panel)
        self.key = os.path.join(self.tmp.name, "keys", "internals.json")
        self.patches = [mock.patch.object(internals, "PANEL", self.panel), mock.patch.object(internals, "KEY", self.key)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def write(self, name, closes, end=END, funding=None):
        idx = pd.date_range(end=end, periods=len(closes), freq="D").strftime("%Y-%m-%d")
        frame = pd.DataFrame({"date": idx, "close": closes, "funding_rate": funding if funding is not None else 0.0003,
                              "oi_usd": 5e7})
        frame.to_csv(os.path.join(self.panel, f"{name}.csv"), index=False)

    def run_main(self):
        with redirect_stdout(io.StringIO()) as printed:
            internals.main()
        with open(self.key) as fh:
            return json.load(fh), printed.getvalue()

    def build(self):
        """The key main would write, without the thin-breadth refusal and without writing it."""
        with redirect_stdout(io.StringIO()) as printed:
            key = internals.build()
        return key, printed.getvalue()

    def write_with_hole(self, name, hole, periods=120, scale=1.0):
        idx = pd.date_range(end=END, periods=periods, freq="D").strftime("%Y-%m-%d")
        frame = pd.DataFrame({"date": idx, "close": np.linspace(1.0, 2.0, periods) * scale, "funding_rate": 0.0003,
                              "oi_usd": 5e7})
        frame[~frame["date"].isin(hole)].to_csv(os.path.join(self.panel, f"{name}.csv"), index=False)

    def test_a_dead_file_and_a_short_history_leave_the_denominator(self):
        rising = np.linspace(1.0, 3.0, 250)
        self.write("binance_AAAUSDT", rising)
        self.write("binance_BBBUSDT", rising * 2)
        self.write("binance_DEADUSDT", np.linspace(5.0, 1.0, 100), end="2026-07-01")  # delisted: no close since July
        self.write("binance_NEWUSDT", np.linspace(1.0, 2.0, 80))  # 80 closes: a 50-day average, no 200-day one
        key, _ = self.run_main()
        self.assertEqual(key["as_of"], END)
        self.assertEqual(key["universe_n"], 3)
        self.assertEqual(key["breadth"]["above_50d"], 1.0)  # was 3 of 4: the dead file counted as not above
        self.assertEqual(key["breadth"]["above_200d"], 1.0)  # was 2 of 4
        self.assertEqual(key["breadth"]["new_highs_minus_lows"], 1.0)

    def test_only_binance_files_are_read(self):
        self.write("binance_AAAUSDT", np.linspace(1.0, 3.0, 250))
        self.write("okx_FALL-USDT-SWAP", np.linspace(3.0, 1.0, 250))
        self.write("bybit_FALLUSDT", np.linspace(3.0, 1.0, 250))
        key, _ = self.run_main()
        self.assertEqual(key["universe_n"], 1)
        self.assertEqual(key["breadth"]["above_50d"], 1.0)

    def test_a_partial_newest_day_is_not_the_as_of(self):
        for i in range(10):
            self.write(f"binance_N{i}USDT", np.linspace(1.0, 2.0 + i, 120))
        for i in range(2):  # two names already have the next day; eight do not
            path = os.path.join(self.panel, f"binance_N{i}USDT.csv")
            with open(path, "a") as fh:
                fh.write("2026-12-10,9.0,0.0003,50000000.0\n")
        key, printed = self.run_main()
        self.assertEqual(key["as_of"], END)
        self.assertEqual(key["universe_n"], 10)
        self.assertEqual(key["series"]["date"][-1], END)
        self.assertIn("newest day 2026-12-10 has 2 closes; as_of is 2026-12-09", printed)

    def test_a_day_no_file_has_is_a_null_row_not_a_skipped_one(self):
        closes = list(np.linspace(1.0, 2.0, 120))
        for i in range(6):
            idx = pd.date_range(end=END, periods=120, freq="D").strftime("%Y-%m-%d")
            frame = pd.DataFrame({"date": idx, "close": [c * (i + 1) for c in closes], "funding_rate": 0.0003,
                                  "oi_usd": 5e7})
            frame = frame[~frame["date"].isin(["2026-12-01", "2026-12-02"])]  # the outage: no file has these days
            frame.to_csv(os.path.join(self.panel, f"binance_N{i}USDT.csv"), index=False)
        key, _ = self.build()  # main refuses this key (THIN-BREADTH, below); its shape is still checked here
        dates = key["series"]["date"]
        self.assertIn("2026-12-01", dates)
        self.assertIsNone(key["series"]["above_50d"][dates.index("2026-12-01")])
        # a 50-day window now spans the two empty days, so it no longer has 50 closes: no name, no reading
        self.assertIsNone(key["breadth"]["above_50d"])
        self.assertEqual(key["breadth_names"]["above_50d"], 0)
        self.assertEqual(key["as_of"], END)
        # and no trailing-year rank from an older day stands in for the as_of's missing reading
        self.assertIsNone(key["pct_1y"]["above_50d"])
        self.assertIsNone(key["pct_1y"]["new_highs_minus_lows"])

    def test_a_partial_newest_day_after_an_outage_is_not_the_as_of(self):
        # every file lacks 12-03..12-08; 12-09 is whole and only 2 of 10 names have 12-10. Counted on calendar days,
        # the six empty days made the 8-day median 0 and the partial day passed as the as_of
        idx = pd.date_range(end="2026-12-10", periods=300, freq="D").strftime("%Y-%m-%d")
        hole = [f"2026-12-0{d}" for d in range(3, 9)]
        for i in range(10):
            frame = pd.DataFrame({"date": idx, "close": np.linspace(1.0, 2.0 + i, 300), "funding_rate": 0.0003,
                                  "oi_usd": 5e7})
            frame = frame[~frame["date"].isin(hole + ([] if i < 2 else ["2026-12-10"]))]
            frame.to_csv(os.path.join(self.panel, f"binance_N{i}USDT.csv"), index=False)
        key, printed = self.build()  # the hole empties every 50-day window, so main would refuse it as thin
        self.assertEqual(key["as_of"], END)
        self.assertEqual(key["universe_n"], 10)
        self.assertIn("newest day 2026-12-10 has 2 closes; as_of is 2026-12-09", printed)
        self.assertEqual(key["series"]["date"][-1], END)

    def test_a_collapsed_breadth_is_refused_and_the_last_key_stays(self):
        for i in range(6):  # every file lacks two days inside the 50-day window: 0 of 6 names have a full one
            self.write_with_hole(f"binance_N{i}USDT", ["2026-12-01", "2026-12-02"], scale=i + 1)
        os.makedirs(os.path.dirname(self.key))
        with open(self.key, "w") as fh:
            fh.write('{"as_of": "2026-11-22"}')
        with redirect_stdout(io.StringIO()) as printed, self.assertRaises(SystemExit) as stop:
            internals.main()
        self.assertEqual(stop.exception.code, 3)
        thin = [line for line in printed.getvalue().splitlines() if line.startswith("THIN-BREADTH")]
        self.assertEqual(len(thin), 1)
        self.assertEqual(printed.getvalue().strip().splitlines()[-1], thin[0])  # recover's tail shows it
        self.assertIn("as_of 2026-12-09: above_50d has 0 names with a full 50-day window of 6 with a close", thin[0])
        with open(self.key) as fh:
            self.assertEqual(fh.read(), '{"as_of": "2026-11-22"}')

    def test_half_the_names_with_a_full_window_is_published_and_fewer_is_not(self):
        for i in range(2):
            self.write_with_hole(f"binance_FULL{i}USDT", [], scale=i + 1)
        for i in range(2):  # a missing day 10 days back: no full 50-day window on the as_of
            self.write_with_hole(f"binance_HOLE{i}USDT", ["2026-11-29"], scale=i + 3)
        key, _ = self.run_main()
        self.assertEqual((key["breadth_names"]["above_50d"], key["universe_n"]), (2, 4))
        self.write_with_hole("binance_HOLE2USDT", ["2026-11-29"], scale=5)
        os.remove(self.key)
        with redirect_stdout(io.StringIO()) as printed, self.assertRaises(SystemExit) as stop:
            internals.main()
        self.assertEqual(stop.exception.code, 3)
        self.assertIn("above_50d has 2 names with a full 50-day window of 5", printed.getvalue())
        self.assertFalse(os.path.exists(self.key))

    def test_breadth_names_are_each_share_s_denominator(self):
        rising = np.linspace(1.0, 3.0, 250)
        self.write("binance_AAAUSDT", rising)
        self.write("binance_BBBUSDT", rising * 2)
        self.write("binance_NEWUSDT", np.linspace(1.0, 2.0, 80))  # a 50-day and a 30-day window, no 200-day one
        key, _ = self.run_main()
        self.assertEqual(key["universe_n"], 3)
        self.assertEqual(key["breadth_names"], {"above_50d": 3, "above_200d": 2, "new_highs_minus_lows": 3})
        self.assertIsNotNone(key["pct_1y"]["above_50d"])

    def test_funding_is_labelled_per_day(self):
        self.write("binance_AAAUSDT", np.linspace(1.0, 3.0, 250), funding=-0.0002)
        self.write("binance_BBBUSDT", np.linspace(1.0, 3.0, 250), funding=0.0004)
        key, _ = self.run_main()
        self.assertEqual(key["funding"]["unit"], "fraction per day (daily sum of settlements, A1)")
        self.assertAlmostEqual(key["funding"]["median"], 0.0001)
        self.assertEqual(key["funding"]["share_negative"], 0.5)

    def test_no_panel_exits_3_and_writes_nothing(self):
        for setup in (lambda: None, lambda: self.write("okx_AAA-USDT-SWAP", np.linspace(1.0, 2.0, 100))):
            setup()
            with redirect_stdout(io.StringIO()) as printed, self.assertRaises(SystemExit) as stop:
                internals.main()
            self.assertEqual(stop.exception.code, 3)
            self.assertIn("nothing written", printed.getvalue())
            self.assertFalse(os.path.exists(self.key))
        with mock.patch.object(internals, "PANEL", os.path.join(self.tmp.name, "missing")):
            with redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as stop:
                internals.main()
        self.assertEqual(stop.exception.code, 3)


if __name__ == "__main__":
    unittest.main()
