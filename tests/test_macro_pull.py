"""macro_pull records its writes against the directory it actually writes."""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import macro_pull  # noqa: E402

import pandas as pd  # noqa: E402


class MacroPullRecord(unittest.TestCase):
    def test_record_write_names_data_macro(self):
        # the old call passed "macro_pull", a directory that does not exist, so
        # record_write raised and the daily refresh reported macro as failed
        calls = []

        def fake(rel, files, reason):
            calls.append((rel, list(files), reason))

        import data_guard
        data_guard.record_write = fake
        macro_pull.record_write = fake
        with tempfile.TemporaryDirectory() as tmp:
            open(os.path.join(tmp, "DGS10.csv"), "w").close()
            open(os.path.join(tmp, "usdt.json"), "w").close()
            macro_pull.declare_writes(tmp, os.path.join(tmp, "data.json"))
        self.assertEqual(len(calls), 1)
        rel, files, reason = calls[0]
        self.assertEqual(rel, "data/macro")
        self.assertTrue(all(not os.path.isabs(f) for f in files))
        self.assertIn("DGS10.csv", files)
        self.assertIn("usdt.json", files)
        self.assertNotIn("data.json", files)
        self.assertGreaterEqual(len(reason.strip()), 10)


class FredCarriedAWeekAtMost(unittest.TestCase):
    """Dashboard audit 2026-12-11 item 21: a FRED series was carried forward with no limit (DXY from 4 Dec)."""

    def test_a_print_is_carried_seven_days_and_no_further(self):
        dates = pd.date_range("2026-11-01", "2026-11-30", freq="D")
        prints = pd.Series([1.0, 2.0], index=pd.to_datetime(["2026-11-06", "2026-11-13"]))  # a Friday, then a week on
        got = macro_pull.on_dates(prints, dates)
        self.assertTrue(got.loc[:"2026-11-05"].isna().all())  # nothing before the first print
        self.assertTrue((got.loc["2026-11-06":"2026-11-12"] == 1.0).all())  # weekend and weekdays to the next print
        self.assertTrue((got.loc["2026-11-13":"2026-11-20"] == 2.0).all())  # the print and seven days after it
        self.assertTrue(got.loc["2026-11-21":].isna().all())  # FRED stopped: null, not the last value repeated
        self.assertEqual(macro_pull.FILL_DAYS, 7)

    def test_the_docstring_no_longer_says_no_limit(self):
        self.assertNotIn("with no limit", macro_pull.__doc__)
        self.assertIn("at most FILL_DAYS (7) days", macro_pull.__doc__)


if __name__ == "__main__":
    unittest.main()
