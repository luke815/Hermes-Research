---
id: 2026-12-17-01-factors-diff
mode: run
status: done
claimed: 2026-12-17T19:15:33Z
finished: 2026-12-17T19:15:35Z
commands: 4 ok, 0 failed, 0 refused
approved: pull request 21, merged on GitHub in d79a11d16a
---

# What the box changed in factors.py and two tests and never committed

Each script may run 60 minutes and each other command 2. Of a long output the first 120,000 and the last 60,000 bytes are kept, and the gap is marked. Keys are replaced by ***. A command that fails does not stop the ones after it. No shell is involved.

## 1. ok (exit 0, 0.0 s)

```text
git status --short --branch --untracked-files=normal -- regime_tester scripts tests ops/cron
```

Output:

```text
## main...origin/main
 M regime_tester/factors.py
 M tests/test_confirm_cross_section.py
 M tests/test_regime_tester.py
?? scripts/_pycheck.py
?? scripts/add_hour.py
?? scripts/annotate_funding_below20.py
?? scripts/annotate_sma20.py
?? scripts/append_a5_note_1100.py
?? scripts/append_a5_note_1900.py
?? scripts/append_atr14_prereg.py
?? scripts/append_atr14_ret1_prereg.py
?? scripts/append_atr14_ret1_verdict.py
?? scripts/append_atr14_verdict.py
?? scripts/append_awesome_backlog.py
?? scripts/append_awesome_prereg.py
?? scripts/append_awesome_verdict.py
?? scripts/append_donchian_prereg.py
?? scripts/append_donchian_verdict.py
?? scripts/append_ema50_prereg.py
?? scripts/append_ema50_verdict.py
?? scripts/append_funding_95_prereg.py
?? scripts/append_funding_95_verdict.py
?? scripts/append_funding_below20_prereg.py
?? scripts/append_funding_below20_verdict.py
?? scripts/append_funding_ret3_prereg.py
?? scripts/append_funding_ret3_verdict.py
?? scripts/append_funding_verdict.py
?? scripts/append_kama10_backlog.py
?? scripts/append_kama10_prereg.py
?? scripts/append_kama10_verdict.py
?? scripts/append_keltner_backlog.py
?? scripts/append_keltner_prereg.py
?? scripts/append_keltner_raw_prereg.py
?? scripts/append_keltner_raw_verdict.py
?? scripts/append_keltner_verdict.py
?? scripts/append_keltner_z90_prereg.py
?? scripts/append_kst_backlog.py
?? scripts/append_kst_prereg.py
?? scripts/append_kst_verdict.py
?? scripts/append_mayer_prereg.py
?? scripts/append_mayer_verdict.py
?? scripts/append_mfi14_backlog.py
?? scripts/append_mfi14_prereg.py
?? scripts/append_mfi14_verdict.py
?? scripts/append_obv90_backlog.py
?? scripts/append_obv90_prereg.py
?? scripts/append_obv90_verdict.py
?? scripts/append_prereg_funding.py
?? scripts/append_prereg_td.py
?? scripts/append_psar_z30_prereg.py
?? scripts/append_psar_z30_verdict.py
?? scripts/append_q1_note_0100.py
?? scripts/append_q2_done_0600.py
?? scripts/append_refresh_note_1125.py
?? scripts/append_rsi_backlog.py
?? scripts/append_rsi_prereg.py
?? scripts/append_rsi_verdict.py
?? scripts/append_s6_prereg.py
?? scripts/append_s6_verdict.py
?? scripts/append_sma200_chg30_ret1_backlog.py
?? scripts/append_sma200_chg30_ret1_prereg.py
?? scripts/append_sma200_chg30_ret1_verdict.py
?? scripts/append_sma200_chg3_backlog.py
?? scripts/append_sma200_chg3_prereg.py
?? scripts/append_sma200_chg3_ret1_prereg.py
?? scripts/append_sma200_chg3_ret1_verdict.py
?? scripts/append_sma200_chg3_verdict.py
?? scripts/append_sma200_ret10_prereg.py
?? scripts/append_sma200_ret10_verdict.py
?? scripts/append_sma200_ret1_backlog.py
?? scripts/append_sma200_ret1_prereg.py
?? scripts/append_sma200_ret1_verdict.py
?? scripts/append_sma20_prereg.py
?? scripts/append_sma20_verdict.py
?? scripts/append_stc95_prereg.py
?? scripts/append_td_verdict.py
?? scripts/append_tsi_backlog.py
?? scripts/append_tsi_prereg.py
?? scripts/append_tsi_verdict.py
?? scripts/append_weekly_band_prereg.py
?? scripts/append_weekly_band_verdict.py
?? scripts/append_wma20_backlog.py
?? scripts/append_wma20_prereg.py
?? scripts/append_wma20_verdict.py
?? scripts/backfill_ledger.py
?? scripts/binance_metrics.py
?? scripts/binance_metrics_listing.py
?? scripts/book_betas.py
?? scripts/book_composite.py
?? scripts/book_daily.py
?? scripts/book_filters.py
?? scripts/book_funding_oi.py
?? scripts/book_legs.py
?? scripts/bybit_span.py
?? scripts/check_blanks.py
?? scripts/check_funding_record.py
?? scripts/check_kst_neighbour.py
?? scripts/check_metrics.py
?? scripts/check_neighbour.py
?? scripts/check_psar_chg30.py
?? scripts/check_py.py
?? scripts/check_record.py
?? scripts/check_remote_head.py
?? scripts/check_rsi_cell.py
?? scripts/check_sma_neighbour.py
?? scripts/check_stc_neighbour.py
?? scripts/check_tsi_neighbour.py
?? scripts/confirm_dashboard.py
?? scripts/confirm_obv_counts.py
?? scripts/confirm_pages.py
?? scripts/count_funding_below20.py
?? scripts/count_hours.py
?? scripts/count_panel.py
?? scripts/count_positioning.py
?? scripts/count_since_admission.py
?? scripts/count_tests_since.py
?? scripts/count_trend.py
?? scripts/count_verdicts.py
?? scripts/count_volume.py
?? scripts/diff_dashboard_keys.py
?? scripts/digest_legs.py
?? scripts/family_counts.py
?? scripts/fetch_dash.py
?? scripts/fetch_pages.py
?? scripts/fetch_sectors.py
?? scripts/fill_short.py
?? scripts/find_backlog_tail.py
?? scripts/find_blank.py
?? scripts/fix_stc95_ordinal.py
?? scripts/inspect_jobs.py
?? scripts/liq_symbols.py
?? scripts/list_candidates.py
?? scripts/list_stopped.py
?? scripts/mark_fixture.py
?? scripts/obv90_counts.py
?? scripts/okx_prices_2025.py
?? scripts/panel_bounds.py
?? scripts/panel_span.py
?? scripts/peek_board.py
?? scripts/peek_json.py
?? scripts/pick_confirmable.py
?? scripts/pick_fixture.py
?? scripts/pick_from_trainfile.py
?? scripts/pick_single_name.py
?? scripts/pick_single_name_next.py
?? scripts/preregister_mfi.py
?? scripts/probe_obv.py
?? scripts/push_confirm_donchian_raw.py
?? scripts/push_confirm_ema50.py
?? scripts/push_confirm_force.py
?? scripts/push_confirm_funding.py
?? scripts/push_confirm_macd_signal.py
?? scripts/push_confirm_rsi14.py
?? scripts/push_confirm_sma200_chg7_90.py
?? scripts/push_confirm_sma200_ret1.py
?? scripts/push_confirm_sma200_ret10.py
?? scripts/push_confirm_stc_ret1.py
?? scripts/push_confirm_td.py
?? scripts/push_confirm_td_setup.py
?? scripts/push_confirm_tsi_z90.py
?? scripts/push_confirm_weekly_band.py
?? scripts/push_d1_301_350.py
?? scripts/push_d1_651_700.py
?? scripts/push_research.py
?? scripts/push_research_long.py
?? scripts/quote_ema50.py
?? scripts/quote_hourly.py
?? scripts/quote_psar_chg30.py
?? scripts/quote_rsi.py
?? scripts/rank_universe.py
?? scripts/raw_freshness.py
?? scripts/read_sma200_ret1.py
?? scripts/record_hourly_check.py
?? scripts/record_hourly_fail.py
?? scripts/record_hourly_fail_0224.py
?? scripts/record_hourly_live.py
?? scripts/refresh_basket.py
?? scripts/refresh_funding_two.py
?? scripts/regime_daily_digest.py
?? scripts/relative_strength.py
?? scripts/reorder_backlog_attempts.py
?? scripts/rescore_psar.py
?? scripts/restore_ledger.py
?? scripts/restore_symbol_map.py
?? scripts/rs_daemon.py
?? scripts/rs_refresh.py
?? scripts/run_awesome_confirm.py
?? scripts/run_c5.py
?? scripts/run_c7.py
?? scripts/run_confirm_atr14.py
?? scripts/run_confirm_donchian.py
?? scripts/run_confirm_ema50.py
?? scripts/run_confirm_funding.py
?? scripts/run_confirm_funding_95.py
?? scripts/run_confirm_funding_below20.py
?? scripts/run_confirm_funding_ret3.py
?? scripts/run_confirm_kama10.py
?? scripts/run_confirm_keltner_raw.py
?? scripts/run_confirm_kst.py
?? scripts/run_confirm_mayer.py
?? scripts/run_confirm_mfi.py
?? scripts/run_confirm_obv.py
?? scripts/run_confirm_psar.py
?? scripts/run_confirm_psar_chg30.py
?? scripts/run_confirm_psar_z30.py
?? scripts/run_confirm_sma20.py
?? scripts/run_confirm_sma200_chg3.py
?? scripts/run_confirm_sma200_chg30.py
?? scripts/run_confirm_sma200_chg3_ret1.py
?? scripts/run_confirm_sma200_ret10.py
?? scripts/run_confirm_td.py
?? scripts/run_confirm_tsi.py
?? scripts/run_confirm_wma20.py
?? scripts/run_episodes.py
?? scripts/run_keltner_confirm.py
?? scripts/run_keltner_z90_confirm.py
?? scripts/run_mfi14_confirm.py
?? scripts/run_obv90.py
?? scripts/run_positioning.py
?? scripts/run_push.sh
?? scripts/run_push_now.sh
?? scripts/run_retest.py
?? scripts/run_rsi_confirm.py
?? scripts/run_s6_fixture.py
?? scripts/run_sma200_chg30_ret1_confirm.py
?? scripts/run_sma200_ret1_confirm.py
?? scripts/run_stc95_confirm.py
?? scripts/run_three_period.py
?? scripts/run_weekly_band_confirm.py
?? scripts/run_weekly_ta_conditioning.py
?? scripts/save_laevitas_batch.py
?? scripts/save_laevitas_day.py
?? scripts/save_laevitas_day_v2.py
?? scripts/save_laevitas_gap_ah.py
?? scripts/score_atr14_ret1.py
?? scripts/show_backlog_line.py
?? scripts/show_backlog_tail.py
?? scripts/show_mayer_result.py
?? scripts/show_pick.py
?? scripts/show_schedules.py
?? scripts/stamp_hourly.py
?? scripts/stamp_hourly_keep.py
?? scripts/summarize_mfi.py
?? scripts/verify_okx_prices_2025.py
?? scripts/verify_panel.py
?? scripts/write_digest_fail.py
?? scripts/write_lock.py
?? scripts/write_metrics_result.py
?? scripts/write_mfi_verdict.py
?? scripts/write_obv90_results.py
?? scripts/write_risk_key.py
?? scripts/write_run_status_0100.py
?? scripts/write_run_status_2100b.py
?? scripts/write_s6_results.py
?? scripts/write_stc95_verdict.py
?? scripts/write_universe.py
```

## 2. ok (exit 0, 0.0 s)

```text
git log -1 --format='%H %cI %an: %s'
```

Output:

```text
d0743435f80e46674ab63deab287eb449703476c 2026-12-17T19:15:33Z Hermes: inbox 2026-12-17-01-factors-diff: started
```

## 3. ok (exit 0, 0.0 s)

```text
git diff --stat HEAD -- regime_tester/factors.py tests/test_confirm_cross_section.py tests/test_regime_tester.py
```

Output:

```text
 regime_tester/factors.py            |   9 +-
 tests/test_confirm_cross_section.py |  30 ++++-
 tests/test_regime_tester.py         | 240 ++++++++++++++++++++++++++++++++++++
 3 files changed, 276 insertions(+), 3 deletions(-)
```

## 4. ok (exit 0, 0.0 s)

```text
git diff HEAD -- regime_tester/factors.py tests/test_confirm_cross_section.py tests/test_regime_tester.py
```

Output:

```text
diff --git a/regime_tester/factors.py b/regime_tester/factors.py
index fa9f95b..140ad01 100644
--- a/regime_tester/factors.py
+++ b/regime_tester/factors.py
@@ -85,8 +85,13 @@ def test_factors(factors: pd.DataFrame, price: pd.Series) -> pd.DataFrame:
             continue
         for half, sl in (("train", both.index <= mid), ("test", both.index > mid)):
             part = both[sl]
-            top = part[part["x"] > part["x"].quantile(0.8)]["f"]
-            bot = part[part["x"] < part["x"].quantile(0.2)]["f"]
+            # expanding cut-offs: each bar is judged against the distribution of
+            # values strictly before it, never against its own half as a whole
+            past = part["x"].expanding(min_periods=60)
+            hi = past.quantile(0.8).shift(1)
+            lo = past.quantile(0.2).shift(1)
+            top = part.loc[part["x"] > hi, "f"]
+            bot = part.loc[part["x"] < lo, "f"]
             if len(top) < 15 or len(bot) < 15:
                 continue
             gap = top.mean() - bot.mean()
diff --git a/tests/test_confirm_cross_section.py b/tests/test_confirm_cross_section.py
index cc4ed50..eaa8c86 100644
--- a/tests/test_confirm_cross_section.py
+++ b/tests/test_confirm_cross_section.py
@@ -7,8 +7,10 @@ counts validation attempts in the family, and that count only rises. A void
 row is not an attempt, so a void cell can be scored again.
 """
 
+import json
 import os
 import sys
+import tempfile
 import unittest
 
 import numpy as np
@@ -18,7 +20,8 @@ sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(
 
 from a2_void import void_pre_fix  # noqa: E402
 from regime_tester.confirm import (  # noqa: E402
-    _score_cross_section, family_attempts, family_of, hac_t, parse_cell_id,
+    XS_COST_BPS, _score_cross_section, _xs_net_panel, family_attempts, family_of,
+    hac_t, parse_cell_id, score_periods,
 )
 
 
@@ -96,6 +99,31 @@ class ConfirmCrossSection(unittest.TestCase):
         self.assertEqual(rows[2]["verdict"], "rejected")
         self.assertEqual(void_pre_fix(rows), 0)
 
+    def test_net_subtracts_two_round_trips(self):
+        dates = pd.date_range("2024-01-01", periods=5, freq="D", tz="UTC")
+        close = pd.Series([100, 101, 102, 103, 104], index=dates)
+        frame = pd.DataFrame({"date": dates.strftime("%Y-%m-%d"), "close": close.values,
+                              "funding": [0.0] * 5})
+        net = _xs_net_panel({"n": frame}, 1)["n"]
+        gross = close.shift(-1) / close - 1
+        gross.index = pd.to_datetime(gross.index, utc=True)
+        self.assertAlmostEqual(float(net.iloc[0]),
+                               float(gross.iloc[0]) - 2 * XS_COST_BPS / 10_000)
+
+    def test_missing_panel_writes_void(self):
+        cell = "roc_12|raw|above|80|ret_1|pit_cross_section|none|daily"
+        with self.assertRaises(ValueError):
+            score_periods(cell, panel=None)
+        import regime_tester.confirm as confirm
+        with tempfile.TemporaryDirectory() as tmp:
+            record_path = os.path.join(tmp, "confirmations.json")
+            confirm.RECORD = type(confirm.RECORD)(record_path)
+            record = confirm.confirm_cell(cell, family_n=1, train_sign=1)
+            self.assertEqual(record["verdict"], "void")
+            saved = json.loads(open(record_path).read())
+            self.assertEqual(saved[0]["verdict"], "void")
+            self.assertIn("panel", saved[0]["void_reason"])
+
 
 if __name__ == "__main__":
     unittest.main()
diff --git a/tests/test_regime_tester.py b/tests/test_regime_tester.py
index 51b444a..8c1bbb5 100644
--- a/tests/test_regime_tester.py
+++ b/tests/test_regime_tester.py
@@ -14,6 +14,8 @@ import pandas as pd
 from regime_tester.load import load_inbox
 from regime_tester.regimes import forward_return, make_features, walk_forward_quintile
 from regime_tester.score import combinations, isolation
+from regime_tester.costs import apply_costs
+from regime_tester.periods import assign_period
 
 
 def _series(n: int, seed: int = 0) -> pd.Series:
@@ -118,5 +120,243 @@ class Scoring(unittest.TestCase):
         self.assertIn("agreement", combos["kind"].values)
 
 
+class ForecastIgnoresFuture(unittest.TestCase):
+    def test_perturbing_future_prices_does_not_move_past(self):
+        """A price change after day t must not change the forecast or the
+        factors at t. This is the check that catches a training window which
+        reaches into its own forward return."""
+        import sys
+        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
+        from rebuild_dashboard import rolling_pricing
+        from regime_tester.factors import build_factors
+        from regime_tester.heat import heat_score
+
+        idx = pd.date_range("2022-01-01", periods=1200, freq="D", tz="UTC")
+        rng = np.random.default_rng(5)
+        price = pd.Series(100 * np.exp(np.cumsum(rng.normal(0.0005, 0.02, len(idx)))), index=idx)
+        panel = pd.DataFrame({
+            "btc_price": price, "eth_price": price * 0.05,
+            "btc_funding": rng.normal(0, 0.01, len(idx)),
+            "eth_funding": rng.normal(0, 0.01, len(idx)),
+            "alt_funding": rng.normal(0, 0.01, len(idx)),
+            "basis_btc": rng.normal(5, 2, len(idx)),
+            "basis_eth": rng.normal(5, 2, len(idx)),
+            "oi_spread": rng.normal(0, 0.1, len(idx)),
+            "dispersion_14": rng.normal(0.05, 0.02, len(idx)),
+            "alt_price": price * 0.3,
+        }, index=idx)
+        scored = heat_score(panel).dropna(subset=["heat"])
+        factors = build_factors(panel)
+        base = rolling_pricing(scored, factors)["predicted"].dropna()
+        cut = base.index[len(base) // 2]
+
+        bumped = panel.copy()
+        bumped.loc[bumped.index > cut, "btc_price"] *= 3
+        rescored = heat_score(bumped).dropna(subset=["heat"])
+        again = rolling_pricing(rescored, build_factors(bumped))["predicted"].dropna()
+        shared = base.index.intersection(again.index)
+        shared = shared[shared <= cut]
+        self.assertGreater(len(shared), 50)
+        pd.testing.assert_series_equal(base.loc[shared], again.loc[shared], check_names=False)
+
+
+class Costs(unittest.TestCase):
+    def test_long_and_short_pay_opposite_carry(self):
+        idx = pd.date_range("2024-01-01", periods=6, freq="D", tz="UTC")
+        price = pd.Series([100, 110, 121, 100, 100, 100], index=idx, dtype=float)
+        funding = pd.Series([0.01] * 6, index=idx, dtype=float)
+        oi = pd.Series([60_000_000] * 6, index=idx, dtype=float)
+        long = apply_costs(price, 3, side=1, funding=funding, oi_usd=oi)
+        short = apply_costs(price, 3, side=-1, funding=funding, oi_usd=oi)
+        # 0.01 percent per settlement, three settlements: 3 bps of carry
+        self.assertAlmostEqual(long["carry"].iloc[0], 0.0003)
+        self.assertAlmostEqual(short["carry"].iloc[0], -0.0003)
+        # the last three rows have no closed window, so the gross is missing
+        self.assertTrue(np.isnan(long["gross"].iloc[3]))
+        self.assertTrue(np.isnan(long["net"].iloc[3]))
+        # a flat window that does close: gross is zero both ways, and the two
+        # nets sum to minus twice the round trip
+        flat = pd.Series([100.0] * 6, index=idx)
+        flong = apply_costs(flat, 3, 1, funding, oi)
+        fshort = apply_costs(flat, 3, -1, funding, oi)
+        self.assertAlmostEqual(flong["gross"].iloc[0], 0.0)
+        self.assertAlmostEqual(flong["net"].iloc[0] + fshort["net"].iloc[0],
+                               -2 * flong["round_trip"].iloc[0])
+
+    def test_thin_tier_costs_more(self):
+        idx = pd.date_range("2024-01-01", periods=4, freq="D", tz="UTC")
+        price = pd.Series([100, 100, 100, 100], index=idx, dtype=float)
+        funding = pd.Series([0.0] * 4, index=idx, dtype=float)
+        liquid = apply_costs(price, 1, 1, funding, pd.Series([50_000_000] * 4, index=idx))
+        thin = apply_costs(price, 1, 1, funding, pd.Series([49_999_999] * 4, index=idx))
+        # tier uses the prior bar, so compare the second row
+        self.assertAlmostEqual(liquid["round_trip"].iloc[1], 2 * (0.0005 + 0.0010))
+        self.assertAlmostEqual(thin["round_trip"].iloc[1], 2 * (0.0005 + 0.0025))
+        self.assertLess(thin["net"].iloc[1], liquid["net"].iloc[1])
+
+    def test_missing_funding_is_not_zero(self):
+        idx = pd.date_range("2024-01-01", periods=4, freq="D", tz="UTC")
+        price = pd.Series([100, 101, 102, 103], index=idx, dtype=float)
+        out = apply_costs(price, 1, 1, funding=None, oi_usd=None)
+        self.assertTrue(out["funding_missing"].iloc[0])
+        self.assertTrue(np.isnan(out["net"].iloc[0]))
+        self.assertFalse(np.isnan(out["gross"].iloc[0]))
+
+    def test_cost_at_t_ignores_everything_after_t(self):
+        """Perturb every price and funding print after day t. The cost
+        computed at t must not move. The forward return at t uses the close
+        h days later, so the price at exactly t+h is part of the result and
+        is left alone; everything past it is not."""
+        idx = pd.date_range("2024-01-01", periods=40, freq="D", tz="UTC")
+        rng = np.random.default_rng(3)
+        price = pd.Series(100 * np.exp(np.cumsum(rng.normal(0, 0.01, len(idx)))), index=idx)
+        funding = pd.Series(rng.normal(0.01, 0.005, len(idx)), index=idx)
+        oi = pd.Series(rng.uniform(1e7, 2e8, len(idx)), index=idx)
+        horizon = 10
+        base = apply_costs(price, horizon, 1, funding, oi)
+        cut = idx[15]
+        bumped_price = price.copy()
+        bumped_price.loc[bumped_price.index > cut + pd.Timedelta(days=horizon)] *= 3
+        bumped_funding = funding.copy()
+        bumped_funding.loc[bumped_funding.index > cut + pd.Timedelta(days=horizon - 1)] += 5
+        bumped_oi = oi.copy()
+        bumped_oi.loc[bumped_oi.index > cut] = 1
+        again = apply_costs(bumped_price, horizon, 1, bumped_funding, bumped_oi)
+        pd.testing.assert_series_equal(base.loc[:cut, "net"], again.loc[:cut, "net"])
+        pd.testing.assert_series_equal(base.loc[:cut, "carry"], again.loc[:cut, "carry"])
+
+
+class Periods(unittest.TestCase):
+    def test_boundaries_are_fixed(self):
+        idx = pd.to_datetime(["2024-06-30", "2024-07-01", "2025-12-31", "2026-01-01"], utc=True)
+        got = assign_period(idx).tolist()
+        self.assertEqual(got, ["train", "validation", "validation", "test"])
+
+    def test_cutoff_ignores_the_bar_itself(self):
+        from regime_tester.periods import quintile_edges
+        idx = pd.date_range("2024-01-01", periods=120, freq="D", tz="UTC")
+        factor = pd.Series(np.arange(120, dtype=float), index=idx)
+        edges = quintile_edges(factor)
+        bumped = factor.copy()
+        bumped.iloc[100] += 10_000
+        again = quintile_edges(bumped)
+        pd.testing.assert_series_equal(edges["hi"].iloc[:101], again["hi"].iloc[:101])
+
+    def test_nonoverlapping_count_is_about_one_over_horizon(self):
+        from regime_tester.periods import nonoverlapping_spread
+        idx = pd.date_range("2023-01-01", periods=400, freq="D", tz="UTC")
+        rng = np.random.default_rng(5)
+        factor = pd.Series(rng.normal(size=400), index=idx)
+        forward = pd.Series(rng.normal(size=400), index=idx)
+        wide = nonoverlapping_spread(factor, forward, 1)
+        narrow = nonoverlapping_spread(factor, forward, 10)
+        self.assertLess(wide["n_top"] + wide["n_bot"], 400)
+        self.assertLess(narrow["n_top"] + narrow["n_bot"], (wide["n_top"] + wide["n_bot"]) / 5)
+
+
+class EpisodeLabels(unittest.TestCase):
+    def _close(self, values):
+        idx = pd.date_range("2024-01-01", periods=len(values), freq="D", tz="UTC")
+        return pd.Series(values, index=idx, dtype=float)
+
+    def test_top_fires_only_when_the_window_falls(self):
+        from regime_tester.episodes import top_event
+        close = self._close([100, 100, 84, 100, 100, 100])
+        label = top_event(close, horizon=1, drawdown=0.15)
+        self.assertEqual(label.tolist(), [False, True, False, False, False, False])
+
+    def test_top_is_false_when_the_window_is_not_closed(self):
+        from regime_tester.episodes import top_event
+        close = self._close([100, 50])
+        label = top_event(close, horizon=2, drawdown=0.15)
+        self.assertFalse(label.any())
+
+    def test_bottom_rejects_a_rally_that_gives_back_too_much(self):
+        from regime_tester.episodes import bottom_event
+        close = self._close([100, 90, 120, 100, 100, 100])
+        label = bottom_event(close, horizon=3, rally=0.15, giveback=0.07)
+        self.assertFalse(label.iloc[0])
+        held = self._close([100, 96, 120, 100, 100, 100])
+        self.assertTrue(bottom_event(held, horizon=3, rally=0.15, giveback=0.07).iloc[0])
+
+    def test_consecutive_true_days_are_one_episode(self):
+        from regime_tester.episodes import episodes, episode_table
+        idx = pd.date_range("2024-01-01", periods=6, freq="D", tz="UTC")
+        label = pd.Series([True, True, False, True, True, True], index=idx)
+        self.assertEqual(episodes(label).tolist(), [1, 1, 0, 2, 2, 2])
+        table = episode_table(label)
+        self.assertEqual(len(table), 2)
+        self.assertEqual(table["days"].tolist(), [2, 3])
+
+    def test_label_ignores_prices_after_its_window(self):
+        from regime_tester.episodes import top_event
+        close = self._close([100, 90, 80, 70, 60, 50, 40])
+        before = top_event(close, horizon=2, drawdown=0.15)
+        bumped = close.copy()
+        bumped.iloc[4:] *= 3
+        after = top_event(bumped, horizon=2, drawdown=0.15)
+        pd.testing.assert_series_equal(before.iloc[:2], after.iloc[:2])
+
+
+class EventDetector(unittest.TestCase):
+    def _series(self, values):
+        idx = pd.date_range("2024-01-01", periods=len(values), freq="D", tz="UTC")
+        return pd.Series(values, index=idx, dtype=float)
+
+    def test_percentile_excludes_the_bar_it_scores(self):
+        from regime_tester.events import rolling_percentile
+        values = list(range(1, 81))
+        series = self._series(values)
+        rank = rolling_percentile(series, window=40, min_history=20)
+        # the rank at t uses values up to t-1, so a spike at t cannot move it
+        spiked = series.copy()
+        spiked.iloc[60] = 10_000
+        again = rolling_percentile(spiked, window=40, min_history=20)
+        self.assertEqual(rank.iloc[60], again.iloc[60])
+        self.assertTrue(pd.isna(rank.iloc[:20]).all())
+
+    def test_a_fire_inside_the_horizon_does_not_count_twice(self):
+        from regime_tester.events import eligible, episode_starts
+        idx = pd.date_range("2024-01-01", periods=10, freq="D", tz="UTC")
+        label = pd.Series([False, True, True, False, False, False, False, False, False, False], index=idx)
+        starts = episode_starts(label)
+        quiet = eligible(starts, horizon=3)
+        self.assertTrue(quiet.iloc[1])
+        self.assertFalse(quiet.iloc[2])
+        self.assertFalse(quiet.iloc[3])
+        self.assertTrue(quiet.iloc[5])
+
+    def test_followed_by_uses_the_label_window(self):
+        from regime_tester.events import followed_by
+        idx = pd.date_range("2024-01-01", periods=6, freq="D", tz="UTC")
+        label = pd.Series([False, False, True, True, False, False], index=idx)
+        followed = followed_by(label, horizon=2)
+        self.assertEqual(followed.iloc[0], 1.0)
+        # day 2 is the start, so day 2 itself is not followed by a new start
+        self.assertEqual(followed.iloc[1], 1.0)
+        self.assertEqual(followed.iloc[2], 0.0)
+        self.assertTrue(pd.isna(followed.iloc[4]))
+
+    def test_lift_is_one_when_the_factor_is_always_on(self):
+        from regime_tester.events import score_factor
+        idx = pd.date_range("2024-01-01", periods=8, freq="D", tz="UTC")
+        fires = pd.Series(True, index=idx)
+        followed = pd.Series([1, 0, 1, 0, 1, 0, np.nan, np.nan], index=idx)
+        eligible_days = pd.Series(True, index=idx)
+        period = pd.Series("train", index=idx)
+        block = score_factor(fires, followed, eligible_days, period)["all"]
+        self.assertEqual(block["fires"], 6)
+        self.assertEqual(block["hits"], 3)
+        self.assertAlmostEqual(block["lift"], 1.0)
+
+    def test_false_alarm_return_uses_only_the_misses(self):
+        from regime_tester.events import false_alarm_return
+        close = self._series([100, 110, 90, 100, 100])
+        fires = pd.Series([True, True, False, False, False], index=close.index)
+        followed = pd.Series([1.0, 0.0, 0.0, np.nan, np.nan], index=close.index)
+        # the miss is day 2: close 110 to close 100 is -9.09 percent, and the hit is excluded
+        self.assertAlmostEqual(false_alarm_return(close, fires, followed, horizon=2), 100 / 110 - 1)
+
+
 if __name__ == "__main__":
     unittest.main()
```
