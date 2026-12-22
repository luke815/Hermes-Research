"""The S8 recount must name both families and drop a column from neither.

A count that reads only the metadata table and forgets the per-asset columns
would still print 27 measures, so the test checks the columns the library
builds, not the measure names.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from regime_tester.indicators import LIBRARY_VERSION, META  # noqa: E402
import s8_derivatives  # noqa: E402


class S8Recount(unittest.TestCase):
    def test_both_families_are_counted_and_a_dropped_column_is_not(self):
        counts, columns = s8_derivatives.measure_counts()
        # 12 became 11 when perp_premium was dropped as a duplicate of funding (1a2613d).
        self.assertEqual(counts["options"], 15)
        self.assertEqual(counts["derivatives"], 11)
        self.assertEqual(columns["options"], 30)
        self.assertEqual(columns["derivatives"], 22)
        self.assertEqual(sum(columns.values()), 52)
        self.assertEqual(s8_derivatives.ABSENT, ("basis_tenor_curve", "butterfly", "put_call_ratio",
                                                 "sol", "hyperliquid_aggregate"))
        self.assertTrue(all(name not in META for name in s8_derivatives.ABSENT))
        held = {"dvol_level"}
        missing = s8_derivatives.absent_from(held)
        self.assertIn("basis_tenor_curve", missing)
        self.assertNotIn("dvol_level", missing)
        self.assertIn("atm_iv_7", missing)
        self.assertEqual(s8_derivatives.held_measures(
            __import__("pandas").DataFrame(columns=["dvol_level_btc", "dvol_level_eth", "close"])),
            {"dvol_level"})
        short = dict(META)
        dropped = next(name for name in META if name.endswith("_btc") and META[name][0] == "options")
        del short[dropped]
        columns_short = {family: 0 for family in s8_derivatives.FAMILIES}
        for name, meta in short.items():
            if meta[0] in columns_short and name.endswith(("_btc", "_eth")):
                columns_short[meta[0]] += 1
        self.assertEqual(columns_short["options"], columns["options"] - 1)


if __name__ == "__main__":
    unittest.main()
