"""R-A occupancy uses only the past. A centred window must fail this test."""

import os
import sys
import unittest

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import score_ra as ra


class RegimeOccupancy(unittest.TestCase):
    def _close(self, n=800, seed=7):
        rng = np.random.default_rng(seed)
        steps = rng.normal(0.0005, 0.02, n)
        steps[400:500] += 0.01
        close = pd.Series(100 * np.exp(np.cumsum(steps)),
                          index=pd.date_range("2022-01-01", periods=n, freq="D", tz="UTC"))
        return close

    def test_a_price_after_t_does_not_move_the_regime_at_t(self):
        close = self._close()
        t = close.index[600]
        before, _ = ra.occupancy(close)
        after = close.copy()
        after.loc[after.index > t] *= 3
        changed, _ = ra.occupancy(after)
        self.assertEqual(before.loc[t, "regime"], changed.loc[t, "regime"])
        self.assertTrue(np.isclose(before.loc[t, "vol"], changed.loc[t, "vol"]))

    def test_a_centred_window_fails_the_same_check(self):
        close = self._close()
        t = close.index[600]

        def centred(series):
            log_ret = np.log(series / series.shift(1))
            vol = log_ret.rolling(30, min_periods=30, center=True).std()
            return vol

        before = centred(close).loc[t]
        after = close.copy()
        after.loc[after.index > t] *= 3
        self.assertFalse(np.isclose(before, centred(after).loc[t]))

    def test_early_bars_stay_empty(self):
        close = self._close(n=700)
        frame, _ = ra.occupancy(close)
        self.assertTrue(frame["regime"].iloc[:ra.VOL_WINDOW + ra.RANK_WINDOW].isna().all())
        self.assertTrue(frame["regime"].iloc[-1:].notna().all())

    def test_mixed_states_are_other(self):
        index = pd.date_range("2024-01-01", periods=4, freq="D", tz="UTC")
        fifth = pd.Series([1, 5, 3, 1], index=index)
        above = pd.Series([True, True, True, False], index=index)
        rising = pd.Series([False, True, True, False], index=index)
        labels = ra.label(fifth, above, rising)
        self.assertEqual(list(labels), ["other", "wild-up", "other", "calm-down"])


if __name__ == "__main__":
    unittest.main()
