"""ls_core: the rules and the accounting the LS2 study and the paper desk share (research/outside/LS2_PREREG.md).

Synthetic bars only: no real price, no network. Numbers stated in a test were worked out by hand or by a second,
slower method written out here, not copied from the module.
"""

import ast
import contextlib
import dataclasses
import json
import math
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
for path in (REPO, os.path.join(REPO, "scripts"), HERE):
    sys.path.insert(0, path)

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

import append_panel_xs as ap  # noqa: E402
import check_panel_long as ck  # noqa: E402
import panel_xs_long as px  # noqa: E402
import universe_refresh as ur  # noqa: E402
from fake_binance import FakeBinance, days  # noqa: E402
from regime_tester import ls_core as ls  # noqa: E402
from regime_tester import panel_long as pl  # noqa: E402

MONDAY = pd.Timestamp("2026-06-01")
PARTS = ("price", "btc", "group", "pick", "funding", "charges", "unfunded", "settled")
CLASSES = {"exclude": {"BTC": "the hedge", "ETH": "a benchmark", "USDC": "a stablecoin"}, "left_out": {}}


def day(t, n):
    return pd.Timestamp(t) + pd.Timedelta(days=n)


def bars(close, btc, first, volume=50e6, funding=0.0001, btc_funding=0.0001, high=None, low=None):
    """Bars from {contract: closes}; volume and funding are one number for all or {contract: values}."""
    close = pd.DataFrame(close, index=pd.date_range(first, periods=len(btc), freq="D"), dtype=float)
    size = close.shape

    def frame(values):
        if isinstance(values, dict):
            return pd.DataFrame(values, index=close.index, columns=close.columns, dtype=float)
        return pd.DataFrame(np.full(size, values, dtype=float), index=close.index, columns=close.columns)
    return ls.Bars(close, close * 1.01 if high is None else frame(high), close * 0.99 if low is None else frame(low),
                   frame(volume).where(close.notna()), frame(funding),
                   pd.Series(btc, index=close.index, dtype=float),
                   pd.Series(np.broadcast_to(btc_funding, len(btc)), index=close.index, dtype=float))


def walk(names, length, t, seed=0, after=15, **kw):
    """Random bars of `names` contracts over `length` days through t, and `after` days past it."""
    rng = np.random.default_rng(seed)
    total = length + after
    btc = 60000 * np.cumprod(1 + rng.normal(0, 0.02, total))
    close = {f"C{i:03d}USDT": 10 * np.cumprod(1 + rng.normal(0, 0.04, total)) for i in range(names)}
    given = {"volume": {c: rng.uniform(20e6, 300e6, total) for c in close},
             "funding": {c: rng.normal(0.0001, 0.0005, total) for c in close},
             "btc_funding": rng.normal(0.0001, 0.0002, total), **kw}
    return bars(close, btc, day(t, 1 - length), **given)


def changed(got, **frames):
    """A copy of the bars with some frames edited by a function that gets a copy of each."""
    made = {}
    for name, change in frames.items():
        made[name] = getattr(got, name).copy()
        change(made[name])
    return dataclasses.replace(got, **made)


def total(parts):
    return float(parts["price"].sum() + parts["funding"].sum() + parts["charges"].sum())


class Who(unittest.TestCase):
    """§4, on bars that differ from a passing name in one thing."""

    def setUp(self):
        self.bars = walk(4, 200, MONDAY)
        self.name = "C001USDT"

    def edit(self, frame, first, last, value):
        """One contract's rows from first to last days after MONDAY."""
        return changed(self.bars, **{frame: lambda f: f.loc.__setitem__((slice(day(MONDAY, first), day(MONDAY, last)),
                                                                         self.name), value)})

    def is_in(self, got, t=MONDAY):
        return self.name in ls.tradeable(got, t), self.name in ls.eligible(got, t)

    def test_everyone_passes_sorted(self):
        self.assertEqual(ls.tradeable(self.bars, "2026-06-01"), ["C000USDT", "C001USDT", "C002USDT", "C003USDT"])
        self.assertEqual(ls.eligible(self.bars, MONDAY), ls.tradeable(self.bars, MONDAY))

    def test_a_coin_is_in_at_120_days_and_out_at_119(self):
        for age, inside in ((119, False), (120, True)):
            got = changed(self.bars, close=lambda f, age=age: f.loc.__setitem__(
                (slice(None, day(MONDAY, -age - 1)), self.name), np.nan))
            self.assertEqual(ls.listed_days(got, MONDAY)[self.name], age)
            self.assertEqual(self.is_in(got), (inside, inside), age)

    def test_days_before_the_first_traded_day_are_no_age(self):
        # bars are on file for 199 days, the first 100 of them flat and without volume
        got = changed(self.bars, volume_usd=lambda f: f.loc.__setitem__((slice(None, day(MONDAY, -100)), self.name), 0.0))
        self.assertEqual(ls.listed_days(got, MONDAY)[self.name], 99)
        self.assertEqual(self.is_in(got), (False, False))

    def test_a_settled_contract_is_out_from_the_first_monday(self):
        """Trading ends on Wednesday 2026-05-27; flat zero-volume bars go on, as Binance prints them."""
        last = day(MONDAY, -5)
        got = changed(self.bars, **{name: lambda f: f.loc.__setitem__(
            (slice(day(last, 1), None), self.name), self.bars.close.loc[last, self.name]) for name in ("close", "high", "low")},
            volume_usd=lambda f: f.loc.__setitem__((slice(day(last, 1), None), self.name), 0.0))
        self.assertEqual(self.is_in(got, day(MONDAY, -7)), (True, True))
        self.assertEqual(self.is_in(got), (False, False))
        self.assertTrue(got.close.loc[MONDAY, self.name] > 0)  # it still has a price, which must not count

    def test_a_flat_bar_with_volume_is_not_a_traded_day_and_a_missing_range_is_no_proof(self):
        price = self.bars.close.loc[MONDAY, self.name]
        flat = changed(self.bars, high=lambda f: f.loc.__setitem__((MONDAY, self.name), price),
                       low=lambda f: f.loc.__setitem__((MONDAY, self.name), price))
        self.assertFalse(ls.traded(flat).loc[MONDAY, self.name])
        self.assertEqual(self.is_in(flat), (False, False))
        blank = changed(flat, low=lambda f: f.loc.__setitem__((MONDAY, self.name), np.nan))
        self.assertTrue(ls.traded(blank).loc[MONDAY, self.name])
        self.assertEqual(self.is_in(blank), (True, True))

    def test_traded_days(self):
        # the last seven days all, and 28 of the last 30
        self.assertEqual(self.is_in(self.edit("volume_usd", -6, -6, 0.0)), (False, False))
        self.assertEqual(self.is_in(self.edit("volume_usd", -8, -7, 0.0)), (True, True))
        self.assertEqual(self.is_in(self.edit("volume_usd", -9, -7, 0.0)), (False, False))
        self.assertEqual(self.is_in(self.edit("volume_usd", -32, -30, 0.0)), (True, True))

    def test_the_volume_floor_is_a_median_of_thirty_days(self):
        self.assertEqual(self.is_in(self.edit("volume_usd", -29, 0, 15e6)), (True, True))
        self.assertEqual(self.is_in(self.edit("volume_usd", -29, 0, 14.99e6)), (False, False))
        thirty = self.edit("volume_usd", -29, 0, 16e6)
        thin = changed(thirty, volume_usd=lambda f: f.loc.__setitem__((slice(day(MONDAY, -14), MONDAY), self.name), 15.5e6))
        self.assertEqual(ls.risk(thin, MONDAY).loc[self.name, "adv"], (16e6 + 15.5e6) / 2)

    def test_eighty_of_ninety_returns(self):
        # ten missing closes in a row cost eleven returns, nine cost ten
        self.assertEqual(self.is_in(self.edit("close", -60, -52, np.nan)), (True, True))
        self.assertEqual(self.is_in(self.edit("close", -60, -51, np.nan)), (False, False))

    def test_without_funding_a_name_is_tradeable_not_eligible(self):
        got = self.edit("funding", -6, 0, np.nan)
        self.assertEqual(self.is_in(got), (True, False))
        self.assertEqual(self.is_in(self.edit("funding", -6, -6, np.nan)), (True, True))  # six of seven
        self.assertEqual(self.is_in(self.edit("funding", -1, 0, np.nan)), (True, False))  # five of seven
        self.assertTrue(got.funding.loc[day(MONDAY, -6):MONDAY, self.name].isna().all())  # and no zero was put there

    def test_a_day_the_bars_do_not_have(self):
        for t in (day(MONDAY, 400), day(MONDAY, -400)):
            with self.assertRaises(ValueError):
                ls.tradeable(self.bars, t)

    def test_the_column_behind_a_boards_name(self):
        got = changed(self.bars, close=lambda f: f.loc.__setitem__((slice(None, day(MONDAY, -50)), "C002USDT"), np.nan))
        renamed = {"C001USDT": "ABCUSDT", "C002USDT": "ABCUSDT__life2"}
        got = dataclasses.replace(got, **{name: getattr(got, name).rename(columns=renamed)
                                          for name in ("close", "high", "low", "volume_usd", "funding")})
        self.assertEqual([ls.contract(got, name, MONDAY) for name in ("ABC", "ABCUSDT", "ABCUSDT__life2", "C000", "XYZ")],
                         ["ABCUSDT__life2"] * 3 + ["C000USDT", None])
        self.assertEqual(ls.contract(got, "ABC", day(MONDAY, -50)), "ABCUSDT")


class BarsShape(unittest.TestCase):
    def test_frames_that_do_not_fit_are_refused(self):
        got = walk(3, 10, MONDAY, after=0)
        for change in ({"high": got.high.iloc[1:]}, {"low": got.low[got.low.columns[::-1]]},
                       {"btc_close": got.btc_close.iloc[1:]},
                       {name: getattr(got, name).drop(day(MONDAY, -3)) for name in (
                           "close", "high", "low", "volume_usd", "funding", "btc_close", "btc_funding")},
                       {name: getattr(got, name).rename(columns={"C000USDT": "BTC"}) for name in (
                           "close", "high", "low", "volume_usd", "funding")}):
            with self.assertRaises(ValueError):
                dataclasses.replace(got, **change)


class Risk(unittest.TestCase):
    """§5. Waves that fit a whole number of times into 90 days have mean 0 and no product with each other, so every slope
    and every residual below is known in advance."""

    @staticmethod
    def wave(k, size, length=300):
        """A cosine of k turns in 90 days, ending on the last day; its standard deviation over any 90 days in a row, with
        n-1, is size * sqrt(45/89)."""
        return size * np.cos(2 * np.pi * k * np.arange(length) / 90)

    def test_slopes_and_residual_by_hand(self):
        r_btc, alts = self.wave(3, 0.02), self.wave(5, 0.03)
        own, own2 = self.wave(7, 0.01), self.wave(11, 0.02)
        # coin minus BTC averages (b-1) btc + g alts + own: with mean b = 1, mean g = 1 and own parts that cancel, ALT is
        # the alts wave itself
        b, g = [0.5, 1.0, 1.1, 1.4], [0.0, 0.7, 1.3, 2.0]
        own = [own, -own, own2, -own2]
        close = {f"C{i}USDT": 10 * np.cumprod(1 + b[i] * r_btc + g[i] * alts + own[i]) for i in range(4)}
        got = ls.risk(bars(close, 60000 * np.cumprod(1 + r_btc), day(MONDAY, -299)), MONDAY)
        self.assertEqual(list(got.index), ["C0USDT", "C1USDT", "C2USDT", "C3USDT"])
        self.assertEqual(list(got.columns), ["beta", "gamma", "s", "adv"])
        median = 1.05
        for i, name in enumerate(got.index):
            self.assertAlmostEqual(got.loc[name, "beta"], 2 / 3 * b[i] + median / 3, delta=1e-9)
            self.assertAlmostEqual(got.loc[name, "gamma"], g[i], delta=1e-9)
            self.assertAlmostEqual(got.loc[name, "s"], (0.01, 0.01, 0.02, 0.02)[i] * math.sqrt(45 / 89), delta=1e-9)
        self.assertTrue((got["adv"] == 50e6).all())

    def second_method(self, got, t):
        """§5 read off the page, one day and one name at a time."""
        names = ls.tradeable(got, t)
        clip = lambda x: x if math.isnan(x) else max(-0.3, min(0.3, x))  # noqa: E731
        ret = lambda s, d: clip(s[d] / s[day(d, -1)] - 1)  # noqa: E731
        window = [day(t, n) for n in range(-89, 1)]
        mondays = [d for d in got.close.index if d.weekday() == 0 and d <= t]
        lists = {m: ls.tradeable(got, m) for m in mondays}
        first = next(m for m in mondays if lists[m])
        x, alt = [], []
        for d in window:
            use = lists[max([m for m in mondays if m < d and m >= first], default=first)]
            excess = [ret(got.close[n], d) - ret(got.btc_close, d) for n in use]
            excess = [e for e in excess if not math.isnan(e)]
            x.append(ret(got.btc_close, d))
            alt.append(sum(excess) / len(excess))
        raw, out = {}, {}
        for n in names:
            y = [ret(got.close[n], d) for d in window]
            on = [i for i, v in enumerate(y) if not math.isnan(v)]
            raw[n] = np.polyfit([x[i] for i in on], [y[i] for i in on], 1)[0]
            design = np.array([[1, x[i], alt[i]] for i in on])
            coef = np.linalg.solve(design.T @ design, design.T @ np.array([y[i] for i in on]))
            rest = np.array([y[i] for i in on]) - design @ coef
            out[n] = (coef[2], math.sqrt(sum(rest ** 2) / (len(on) - 1)))
        middle = float(np.median(list(raw.values())))
        return pd.DataFrame({n: (2 / 3 * raw[n] + middle / 3, *out[n]) for n in names}, index=["beta", "gamma", "s"]).T

    def test_changing_lists_missing_days_and_clipped_moves(self):
        got = walk(8, 260, MONDAY, seed=3)
        rng = np.random.default_rng(1)

        def edit(close):
            close.iloc[:60, 2] = np.nan  # listed later than the window's first Mondays allow
            close.iloc[:110, 3] = np.nan
            for c in (1, 4):
                close.iloc[rng.choice(np.arange(175, 250), 3, replace=False), c] = np.nan
            close.iloc[200:, 5] *= 1.9  # +90% in a day counts as +30%
        got = changed(got, close=edit, volume_usd=lambda f: f.iloc.__setitem__((slice(150, 190), 6), 1e6))
        sizes = {len(ls.tradeable(got, day(MONDAY, -7 * k))) for k in range(14)}
        self.assertGreater(len(sizes), 2)  # the lists behind ALT do change
        pd.testing.assert_frame_equal(ls.risk(got, MONDAY)[["beta", "gamma", "s"]], self.second_method(got, MONDAY),
                                      rtol=0, atol=1e-11)

    def test_days_before_the_first_list_use_that_list(self):
        """130 days of bars: nobody is 120 days old on the Mondays of most of the window."""
        got = walk(6, 130, MONDAY, seed=5)
        self.assertEqual(ls.tradeable(got, day(MONDAY, -14)), [])
        self.assertEqual(len(ls.tradeable(got, day(MONDAY, -7))), 6)
        pd.testing.assert_frame_equal(ls.risk(got, MONDAY)[["beta", "gamma", "s"]], self.second_method(got, MONDAY),
                                      rtol=0, atol=1e-11)

    def test_nobody_is_an_empty_table(self):
        got = ls.risk(walk(3, 100, MONDAY), MONDAY)
        self.assertEqual((len(got), list(got.columns)), (0, ["beta", "gamma", "s", "adv"]))

    def test_nothing_after_t_matters(self):
        got = walk(12, 320, MONDAY, seed=7, after=40)
        cut = (slice(day(MONDAY, 1), None), slice(None))
        rng = np.random.default_rng(9)
        for noise in (np.nan, 0.0, None):
            def wreck(frame, noise=noise):
                frame.loc[cut if frame.ndim == 2 else cut[0]] = (
                    rng.uniform(1, 1e9, frame.loc[cut if frame.ndim == 2 else cut[0]].shape) if noise is None else noise)
            other = changed(got, **{name: wreck for name in ("close", "high", "low", "volume_usd", "funding", "btc_close",
                                                             "btc_funding")})
            for back in (0, 7, 140):
                t = day(MONDAY, -back)
                self.assertEqual(ls.tradeable(got, t), ls.tradeable(other, t))
                self.assertEqual(ls.eligible(got, t), ls.eligible(other, t))
                pd.testing.assert_frame_equal(ls.risk(got, t), ls.risk(other, t), check_exact=True)
                pd.testing.assert_series_equal(ls.listed_days(got, t), ls.listed_days(other, t))

    def test_the_alts_as_a_group(self):
        got = walk(5, 220, MONDAY, seed=11)
        # C004 is not on Monday's list; C003 stops after Thursday and counts to Thursday's close
        got = changed(got, volume_usd=lambda f: (f.loc.__setitem__((slice(day(MONDAY, -20), MONDAY), "C004USDT"), 1e6),
                                                 f.loc.__setitem__((slice(day(MONDAY, 4), None), "C003USDT"), 0.0)))
        e, x = day(MONDAY, 1), day(MONDAY, 8)
        moves = [got.close.loc[x, c] / got.close.loc[e, c] - 1 for c in ("C000USDT", "C001USDT", "C002USDT")]
        moves.append(got.close.loc[day(MONDAY, 3), "C003USDT"] / got.close.loc[e, "C003USDT"] - 1)
        want = sum(moves) / 4 - (got.btc_close[x] / got.btc_close[e] - 1)
        self.assertAlmostEqual(ls.alt_return(got, e, x), want, delta=1e-12)
        self.assertTrue(math.isnan(ls.alt_return(got, day(MONDAY, -150), x)))  # no list yet
        # from a Monday's close the list is the one of the Monday before it, which still has C004
        moves = [got.close.loc[x, c] / got.close.loc[MONDAY, c] - 1 for c in ("C000USDT", "C001USDT", "C002USDT", "C004USDT")]
        moves.append(got.close.loc[day(MONDAY, 3), "C003USDT"] / got.close.loc[MONDAY, "C003USDT"] - 1)
        got = changed(got, volume_usd=lambda f: (f.loc.__setitem__((slice(day(MONDAY, -20), MONDAY), "C004USDT"), 50e6),
                                                 f.loc.__setitem__((day(MONDAY, -3), "C004USDT"), 0.0)))
        self.assertEqual(["C004USDT" in ls.tradeable(got, day(MONDAY, n)) for n in (-7, 0)], [True, False])
        self.assertAlmostEqual(ls.alt_return(got, MONDAY, x), sum(moves) / 5 - (got.btc_close[x] / got.btc_close[MONDAY] - 1),
                               delta=1e-12)


class Pick(unittest.TestCase):
    """§8: names and the hold band."""

    def score(self, n, seed=None):
        value = np.arange(n, 0, -1.0) if seed is None else np.random.default_rng(seed).normal(size=n)
        return pd.Series(value, index=[f"N{i:02d}" for i in range(1, n + 1)])  # N01 has rank 1 from the top

    def test_a_fifth_a_side_best_first(self):
        longs, shorts = ls.pick(self.score(40), [], [])
        self.assertEqual(longs, [f"N{i:02d}" for i in range(1, 9)])
        self.assertEqual(shorts, [f"N{i:02d}" for i in range(40, 32, -1)])
        self.assertEqual([len(ls.pick(self.score(n), [], [])[0]) for n in (40, 42, 43, 47, 48, 62)], [8, 8, 9, 9, 10, 12])

    def test_the_band_ends_at_one_and_a_half_k(self):
        # n = 40: k = 8, and a held name stays through rank 12
        longs, shorts = ls.pick(self.score(40), ["N12"], ["N29"])
        self.assertEqual(longs, ["N01", "N02", "N03", "N04", "N05", "N06", "N07", "N12"])
        self.assertEqual(shorts, ["N40", "N39", "N38", "N37", "N36", "N35", "N34", "N29"])
        longs, shorts = ls.pick(self.score(40), ["N13"], ["N28"])
        self.assertEqual((longs, shorts), ls.pick(self.score(40), [], []))
        # n = 45: k = 9, floor(13.5) = 13
        self.assertIn("N13", ls.pick(self.score(45), ["N13"], [])[0])
        self.assertNotIn("N14", ls.pick(self.score(45), ["N14"], [])[0])

    def test_more_held_names_than_places(self):
        held = [f"N{i:02d}" for i in range(3, 13)]  # ten in the band, eight places
        self.assertEqual(ls.pick(self.score(40), held, [])[0], held[:8])

    def test_a_held_name_that_lost_its_score_leaves_and_a_side_may_turn(self):
        longs, shorts = ls.pick(self.score(40), ["GONE"], ["N01"])
        self.assertEqual(longs[0], "N01")  # held short last week, best long now
        self.assertNotIn("N01", shorts)
        self.assertNotIn("GONE", longs)

    def test_equal_scores_go_by_symbol_and_no_name_is_on_both_sides(self):
        flat = pd.Series(0.0, index=[f"N{i:02d}" for i in range(40, 0, -1)])  # not in symbol order either
        longs, shorts = ls.pick(flat, [], [])
        self.assertEqual((longs[0], longs[-1], shorts[0], shorts[-1]), ("N01", "N08", "N40", "N33"))
        rng = np.random.default_rng(2)
        for n in range(1, 120):
            score = self.score(n, seed=n).round(1)  # many ties
            names = list(score.index)
            held = [list(rng.choice(names, size=min(n, 14), replace=False)) for _ in range(2)]
            longs, shorts = ls.pick(score, *held)
            self.assertEqual((len(longs), len(shorts)), (round(n / 5),) * 2)
            self.assertFalse(set(longs) & set(shorts), n)

    def test_a_score_that_is_not_a_number(self):
        with self.assertRaises(ValueError):
            ls.pick(self.score(40).where(lambda s: s != 7.0), [], [])


class Weights(unittest.TestCase):
    """§8: sizes."""

    def test_a_thousand_random_books(self):
        rng = np.random.default_rng(20261217)
        for _ in range(1000):
            sizes = rng.integers(1, 60, 2)
            longs, shorts = [f"L{i}" for i in range(sizes[0])], [f"S{i}" for i in range(sizes[1])]
            s = pd.Series(rng.lognormal(-3, 1.0, sum(sizes)), index=longs + shorts)
            w = ls.weights(longs, shorts, s)
            self.assertEqual(list(w.index), longs + shorts)
            for side, names, sign in ((longs, sizes[0], 1), (shorts, sizes[1], -1)):
                self.assertLessEqual((w[side] * sign).max(), min(1.5 / names, 0.125) + 1e-15)
                self.assertGreater((w[side] * sign).min(), 0)
            self.assertAlmostEqual(w[longs].sum(), -w[shorts].sum(), delta=1e-12)
            # the whole side is invested, or every name of the shorter side is at its cap
            self.assertAlmostEqual(w[longs].sum(), min(1.0, 0.125 * min(sizes)), delta=1e-12)

    def test_short_lists_make_a_smaller_book(self):
        for names, invested in ((3, 0.375), (4, 0.5), (8, 1.0), (12, 1.0)):
            longs, shorts = [f"L{i}" for i in range(names)], [f"S{i}" for i in range(names)]
            s = pd.Series(np.linspace(0.02, 0.08, 2 * names), index=longs + shorts)
            w = ls.weights(longs, shorts, s)
            self.assertAlmostEqual(w[longs].sum(), invested, delta=1e-12)
            self.assertAlmostEqual(w[shorts].sum(), -invested, delta=1e-12)
            uneven = ls.weights(longs, shorts[:3], s)
            self.assertAlmostEqual(uneven[longs].sum(), 0.375, delta=1e-12)

    def test_the_excess_goes_pro_rata_to_the_rest(self):
        """Ten names, 1/s of 3 and nine ones: 3/12 is cut to 12.5%, the other nine share 87.5%."""
        names = [f"L{i}" for i in range(10)]
        s = pd.Series([1 / 3] + [1.0] * 9 + [1.0] * 10, index=names + [f"S{i}" for i in range(10)])
        w = ls.weights(names, [f"S{i}" for i in range(10)], s)
        self.assertAlmostEqual(w["L0"], 0.125, delta=1e-15)
        self.assertAlmostEqual(w["L5"], 0.875 / 9, delta=1e-15)
        self.assertAlmostEqual(w["S5"], -0.1, delta=1e-15)
        # twenty names: the cap is 1.5/20. 5 and 1.2 times the rest; the first cut pushes the second over the cap
        names, size = [f"L{i}" for i in range(20)], [5.0, 1.45] + [1.0] * 18
        w = ls.weights(names, [f"S{i}" for i in range(20)], pd.Series(
            [1 / v for v in size] + [1.0] * 20, index=names + [f"S{i}" for i in range(20)]))
        rest = (1 - 0.075) / (1.45 + 18)
        self.assertAlmostEqual(w["L0"], 0.075, delta=1e-15)
        self.assertAlmostEqual(w["L1"], 1.45 * rest, delta=1e-15)
        self.assertAlmostEqual(w["L19"], rest, delta=1e-15)

    def test_s_is_clipped_at_the_tenth_and_ninetieth_percentile(self):
        s = pd.Series(np.arange(1.0, 12.0), index=[f"N{i:02d}" for i in range(11)])
        self.assertEqual(list(ls.clip_s(s)), [2, 2, 3, 4, 5, 6, 7, 8, 9, 10, 10])

    def test_an_empty_side_is_a_flat_book_and_a_bad_one_is_refused(self):
        s = pd.Series({"A": 0.05, "B": 0.05, "Z": np.nan})
        self.assertEqual(ls.weights(["A", "B"], [], s).tolist(), [0.0, 0.0])
        self.assertEqual(len(ls.weights([], [], s)), 0)
        for error, longs, shorts in ((ValueError, ["A"], ["A"]), (KeyError, ["A"], ["Q"]), (KeyError, ["A"], ["Z"]),
                                     (ValueError, ["A"], ["B"])):
            with self.assertRaises(error):
                ls.weights(longs, shorts, s.where(s.index != "B", 0.0) if shorts == ["B"] else s)

    def test_the_hedge_takes_out_the_beta(self):
        w = pd.Series({"A": 1.25, "B": -1.25})
        self.assertAlmostEqual(ls.hedge(w, pd.Series({"B": 0.8, "C": 5.0, "A": 1.2})), -0.5, delta=1e-15)
        with self.assertRaises(KeyError):
            ls.hedge(w, pd.Series({"A": 1.2}))


class OnFile(unittest.TestCase):
    """Whether the panel has a day yet, and whether days that it lacks would make a list of their own."""

    @classmethod
    def setUpClass(cls):
        cls.bars = walk(100, 260, MONDAY)

    def at(self, hours, zone=timezone.utc):
        """That many hours after Monday's close."""
        return datetime(2026, 6, 2, tzinfo=timezone.utc).astimezone(zone) + timedelta(hours=hours)

    def without(self, count, *days_):
        """The bars of the first `count` contracts missing on those days before MONDAY, as (first, last) counted back."""
        def hole(frame):
            for first, last in days_:
                frame.loc[day(MONDAY, -first):day(MONDAY, -last), frame.columns[:count]] = np.nan
        return changed(self.bars, close=hole, high=hole, low=hole, volume_usd=hole, funding=hole)

    def test_a_day_is_on_file_when_the_append_is_done_or_nearly_all_have_it_and_the_hours_are_over(self):
        for missing, want in ((0, [False, True, True]), (2, [False, True, True]), (3, [False, False, True]),
                              (50, [False, False, True]), (51, [False, False, False]), (100, [False, False, False])):
            got = self.without(missing, (0, 0))
            self.assertEqual([ls.day_on_file(got, MONDAY, self.at(hours), done) for hours, done in (
                (5.9, "2026-05-31"), (6, ""), (0.8, "2026-06-01"))], want, missing)
        self.assertTrue(ls.day_on_file(self.without(30, (0, 0)), "2026-06-01", self.at(0.8), "2026-06-09"))  # done since
        self.assertFalse(ls.day_on_file(self.bars, "2026-08-31", self.at(9999), "2026-12-31"))  # past the calendar
        self.assertTrue(ls.day_on_file(self.bars, MONDAY, self.at(6, timezone(timedelta(hours=-7)))))

    def test_half_written_days_are_no_yardstick_for_each_other(self):
        """Four days of an outage are in for 60 of the 100 names. The median of the last week would call that usual."""
        got = self.without(40, (3, 0))
        self.assertFalse(ls.day_on_file(got, MONDAY, self.at(14)))
        self.assertIn("Monday's bar (2026-06-01) is not complete on file: 60 contracts have it, and up to 100 had one",
                      ls.list_waits_for(got, MONDAY, self.at(14)))

    def test_what_a_list_waits_for(self):
        self.assertIsNone(ls.list_waits_for(self.bars, MONDAY, self.at(1), "2026-06-01"))
        no_btc = changed(self.bars, btc_close=lambda s: s.__setitem__(MONDAY, np.nan))
        self.assertEqual(ls.list_waits_for(no_btc, MONDAY, self.at(1), "2026-06-01"), "no BTC bar of 2026-06-01 yet")
        self.assertEqual(ls.list_waits_for(self.bars, "2026-08-31", self.at(1), "2026-06-01"), "no BTC bar of 2026-08-31 yet")
        for names, early, late in ((2, False, False), (3, True, False), (20, True, False), (21, True, True), (100, True, True)):
            got = self.without(names, (4, 4))
            for hours, waits in ((1, early), (15.9, early), (16, late)):
                said = ls.list_waits_for(got, MONDAY, self.at(hours), "2026-06-01")
                self.assertEqual(said, f"days are missing from the bars of {names} of 100 contracts, and would keep them off the "
                                       "list of 2026-06-01" if waits else None, (names, hours))

    def test_missing_days_keep_a_contract_out_exactly_when_rule_three_five_or_two_does(self):
        """Holes of every place and length: what kept_out says of them is what tradeable() does with the names that have them."""
        cases = [(n, n) for n in (1, 6, 7, 29, 30)] + [(8, 7), (9, 7), (30, 28), (31, 29), (45, 40), (48, 43), (62, 57), (64, 57),
                                                      (119, 113), (120, 114), (125, 119), (126, 120), (127, 121)]
        rng = np.random.default_rng(4)
        cases += [tuple(sorted(rng.integers(1, 150, 2), reverse=True)) for _ in range(40)]
        seen = set()
        for first, last in cases:
            got = self.without(30, (first, last))
            frames = {}
            for name in ("close", "high", "low", "volume_usd", "funding"):  # seven missing days end a life, as load() has it
                frame = getattr(got, name).copy()
                if first - last + 1 >= pl.SPLIT_DAYS:
                    late = frame.iloc[:, :30].loc[day(MONDAY, 1 - last):].rename(columns=lambda c: f"{c}__life2")
                    frame.iloc[(frame.index > day(MONDAY, -last)), :30] = np.nan
                    frame = pd.concat([frame, late.reindex(frame.index)], axis=1)
                frames[name] = frame
            got = dataclasses.replace(got, **frames)
            names = {c.split("__life")[0] for c in ls.tradeable(got, MONDAY)}
            out = 30 if not names & set(self.bars.close.columns[:30]) else 0
            self.assertEqual(ls.kept_out(got, MONDAY), (out, 100), (first, last))
            seen.add(out)
        self.assertEqual(seen, {0, 30})

    def test_who_is_not_looked_at(self):
        young = changed(self.bars, close=lambda f: f.loc.__setitem__((slice(None, day(MONDAY, -100)), f.columns[:5]), np.nan))
        dead = changed(young, close=lambda f: f.loc.__setitem__((slice(day(MONDAY, -9), None), f.columns[5:10]), np.nan))
        quiet = changed(dead, volume_usd=lambda f: f.loc.__setitem__((slice(day(MONDAY, -9), None), f.columns[10:15]), 0.0))
        self.assertEqual(ls.kept_out(quiet, MONDAY), (0, 90))  # a day without volume is no missing one
        self.assertEqual(ls.kept_out(walk(3, 60, MONDAY), MONDAY), (0, 0))

    def test_the_states_the_scripts_leave(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual((ls.appended(root), ls.lost_scores(root)), ("", []))
            os.makedirs(os.path.join(root, "ops"))
            os.makedirs(os.path.join(root, "results"))
            for text, want in (('{"day": "2026-06-01", "done": true, "tries": {}}', "2026-06-01"),
                               ('{"day": "2026-06-01", "done": false}', ""), ('{"day": "2026-06-01"}', ""), ('{"done": true}', ""),
                               ('{"day": 7, "done": true}', ""), ("[]", ""), ("{", "")):
                with open(os.path.join(root, "ops", "panel_append_state.json"), "w") as handle:
                    handle.write(text)
                self.assertEqual(ls.appended(root), want, text)
            with mock.patch.object(ap, "STATE", os.path.join(root, "ops", "panel_append_state.json")):
                ap._save_state({"day": "2026-06-05", "done": True, "tries": {}, "gaps": [], "at": ""})
            self.assertEqual(ls.appended(root), "2026-06-05")  # as its writer writes it
            with open(os.path.join(root, "ops", "results_ledger.jsonl"), "w") as handle:
                handle.write('{"path": "results/2026-06-01_ls2_score.json"}\n{"path": "results/2026-06-02_ls2_score.json"}\n'
                             '{"path": "results/2026-06-02_ls2_score.json"}\n{"path": "results/2026-06-02_ls2_gates.json"}\n{"pa')
            with open(os.path.join(root, "results", "2026-06-01_ls2_score.json"), "w"):
                pass
            self.assertEqual(ls.lost_scores(root), ["results/2026-06-02_ls2_score.json"])


class Costs(unittest.TestCase):
    ADV = pd.Series({"A": 100e6, "B": 99e6, "C": 400e6})

    def test_the_change_is_what_is_charged(self):
        new, old = pd.Series({"A": 0.10, "B": -0.05}), pd.Series({"A": 0.04, "C": 0.02, "GONE": -0.03})
        got = ls.trade_cost(new, -0.2, old, 0.1, self.ADV)
        self.assertEqual(list(got.index), ["A", "B", "C", "GONE", "BTC"])
        for name, want in (("A", 0.06 * 0.0015), ("B", 0.05 * 0.0030), ("C", 0.02 * 0.0015), ("GONE", 0.03 * 0.0030),
                           ("BTC", 0.3 * 0.0006)):
            self.assertAlmostEqual(got[name], want, delta=1e-18, msg=name)
        twice = ls.trade_cost(new, -0.2, old, 0.1, self.ADV, mult=2.0)
        self.assertAlmostEqual(twice.sum(), 2 * got.sum(), delta=1e-18)

    def test_the_volume_of_any_contract(self):
        """risk()'s adv for a tradeable one, and the same median for one that is not."""
        got = walk(6, 200, MONDAY)
        hole = (day(MONDAY, -3), "C001USDT")
        got = changed(got, **{name: lambda f: f.loc.__setitem__(hole, np.nan) for name in ("close", "high", "low", "volume_usd")},
                      funding=lambda f: None)
        got = changed(got, close=lambda f: f.loc.__setitem__((slice(day(MONDAY, -40), None), "C002USDT"), np.nan),
                      volume_usd=lambda f: f.loc.__setitem__((slice(day(MONDAY, -40), None), "C002USDT"), np.nan))
        table = ls.risk(got, MONDAY)
        self.assertEqual(list(table.index), ["C000USDT", "C003USDT", "C004USDT", "C005USDT"])
        names = ["C005USDT", "C001USDT", "XYZUSDT", "C002USDT", "C000USDT"]
        volume = ls.median_volume(got, MONDAY, names)
        self.assertEqual(list(volume.index), names)
        self.assertEqual(volume[["C005USDT", "C000USDT"]].tolist(), table["adv"][["C005USDT", "C000USDT"]].tolist())
        days_ = got.volume_usd["C001USDT"][day(MONDAY, -29):MONDAY].dropna()
        self.assertEqual((len(days_), volume["C001USDT"]), (29, days_.median()))
        self.assertTrue(volume[["XYZUSDT", "C002USDT"]].isna().all())
        self.assertEqual(len(ls.median_volume(got, MONDAY, [])), 0)

    def test_nothing_changed_costs_nothing(self):
        w = pd.Series({"A": 0.1, "B": -0.1})
        self.assertEqual(ls.trade_cost(w, 0.3, w[["B", "A"]], 0.3, self.ADV).tolist(), [0.0, 0.0, 0.0])

    def test_first_entry_final_exit_and_a_side_that_turns(self):
        none, w = pd.Series(dtype=float), pd.Series({"A": 0.1, "B": -0.1})
        self.assertAlmostEqual(ls.trade_cost(w, -0.5, none, 0.0, self.ADV).sum(), 0.1 * 0.0045 + 0.5 * 0.0006, delta=1e-18)
        self.assertAlmostEqual(ls.trade_cost(none, 0.0, w, -0.5, self.ADV).sum(), 0.1 * 0.0045 + 0.5 * 0.0006, delta=1e-18)
        self.assertAlmostEqual(ls.trade_cost(-w, 0.0, w, 0.0, self.ADV)["A"], 0.2 * 0.0015, delta=1e-18)
        self.assertEqual(ls.trade_cost(none, 0.0, none, 0.0, none).tolist(), [0.0])


class Fixture(unittest.TestCase):
    """The build spec's accounting fixture, percent of book. It was recomputed in exact fractions first and is right."""

    WANT = {  # long group, long pick, short group, short pick, BTC, funding, total
        1: (-0.006250, 0.076250, 0.006250, 0.076250, 0.000000, -0.0036000, 0.1489000),
        2: (0.013500, -0.031100, -0.011875, -0.257125, -0.003200, -0.0051315, -0.2949315)}

    def setUp(self):
        btc = [100000, 102000, 99960]
        # a third coin makes the group's mean of (return - beta * BTC's) -0.5% and then +1.0%
        paths = {"AAA": [10, 10.8, 10.4], "BBB": [4, 3.8, 4.6], "CCC": [7.0]}
        beta = {"AAA": 1.2, "BBB": 0.8, "CCC": 1.0}
        for at, mean in ((1, -0.005), (2, 0.010)):
            r_btc = btc[at] / btc[at - 1] - 1
            others = sum(paths[c][at] / paths[c][at - 1] - 1 - beta[c] * r_btc for c in ("AAA", "BBB"))
            paths["CCC"].append(paths["CCC"][-1] * (1 + 3 * mean - others + beta["CCC"] * r_btc))
        self.entry = pd.Timestamp("2026-12-22")
        self.bars = bars(paths, btc, self.entry, funding={"AAA": [np.nan, 0.0010, 0.0012], "BBB": [np.nan, -0.0020, -0.0030],
                                                         "CCC": [np.nan, 0.0001, 0.0001]}, btc_funding=[np.nan, 0.0003, 0.0001])
        self.beta = pd.Series(beta)
        self.w = pd.Series({"AAA": 1.25, "BBB": -1.25})

    def columns(self, got):
        return (got["group"]["AAA"], got["pick"]["AAA"], got["group"]["BBB"], got["pick"]["BBB"], got["btc"].sum(),
                got["funding"].sum(), total(got))

    def test_every_column_of_both_days_and_the_sum(self):
        h = ls.hedge(self.w, self.beta)
        self.assertAlmostEqual(h, -0.5, delta=1e-15)
        adv = pd.Series({"AAA": 150e6, "BBB": 20e6})
        cost = ls.trade_cost(self.w, h, pd.Series(dtype=float), 0.0, adv)
        self.assertEqual([round(v, 9) for v in cost], [0.001875, 0.00375, 0.0003])
        self.assertAlmostEqual(cost.sum(), 0.005925, delta=1e-12)
        seen = []
        for n, want in self.WANT.items():
            got = ls.mark(self.bars, day(self.entry, n), self.entry, self.w, h, self.beta)
            self.assertEqual(tuple(got), PARTS)
            self.assertEqual(list(got["price"].index), ["AAA", "BBB", "BTC"])
            for column, value, stated in zip(("long group", "long pick", "short group", "short pick", "BTC", "funding",
                                              "total"), self.columns(got), want):
                self.assertAlmostEqual(value, stated, delta=1e-7, msg=f"day {n} {column}")
            self.assertEqual((got["charges"].abs().sum(), got["unfunded"].sum(), got["settled"].sum()), (0, 0, 0))
            seen.append(self.columns(got))
        for value, stated in zip(np.sum(seen, axis=0), (0.007250, 0.045150, -0.005625, -0.180875, -0.003200, -0.0087315)):
            self.assertAlmostEqual(value, stated, delta=1e-7)
        self.assertAlmostEqual(sum(s[-1] for s in seen) - cost.sum(), -0.1519565, delta=1e-7)

    def test_the_spec_table_is_right(self):
        """The same table in exact fractions, without the module."""
        F = Fraction
        btc, held = [F(100000), F(102000), F(99960)], {
            "long": (F(5, 4), F(6, 5), [F(10), F("10.8"), F("10.4")], [0, F("0.0010"), F("0.0012")]),
            "short": (F(-5, 4), F(4, 5), [F(4), F("3.8"), F("4.6")], [0, F("-0.0020"), F("-0.0030")])}
        for n, mean, paid in ((1, F("-0.005"), F("0.0003")), (2, F("0.01"), F("0.0001"))):
            r_btc, hedge = btc[n] / btc[n - 1] - 1, F(-1, 2) * btc[n - 1] / btc[0]
            row, coin, funding = [], hedge * r_btc, -hedge * paid
            for w, beta, close, rate in held.values():
                size = w * close[n - 1] / close[0]
                price, from_btc = size * (close[n] / close[n - 1] - 1), size * beta * r_btc
                row += [size * mean, price - from_btc - size * mean]
                coin, funding = coin + from_btc, funding - size * rate[n]
            row += [coin, funding]
            self.assertEqual([round(float(v), 7) for v in (*row, sum(row))], [round(v, 7) for v in self.WANT[n]])


class Week(unittest.TestCase):
    """The accounting of §9 and the desk's daily mark."""

    def book(self, got, names, seed=0, t=MONDAY):
        rng = np.random.default_rng(seed)
        risk = ls.risk(got, t)
        chosen = list(rng.choice(risk.index, names, replace=False))
        w = ls.weights(chosen[:names // 2], chosen[names // 2:], ls.clip_s(risk["s"]))
        return w, ls.hedge(w, risk["beta"]), risk["beta"]

    def test_two_hundred_random_weeks(self):
        """With stops, settlements, missing closes and missing funding in them."""
        rng = np.random.default_rng(4)
        missing = settled = 0
        for seed in range(200):
            got = walk(14, 135, MONDAY, seed=seed)

            def stop(frame, seed=seed):
                where = np.random.default_rng(seed)
                for c in where.choice(14, 4, replace=False):
                    first = where.integers(136, 143)
                    frame.iloc[first:first + where.integers(1, 9), c] = np.nan if c % 2 else 0.0
            got = changed(got, volume_usd=stop, funding=lambda f: f.mask(
                pd.DataFrame(rng.random(f.shape) < 0.1, index=f.index, columns=f.columns) & (f.index > MONDAY)[:, None],
                inplace=True))
            w, h, beta = self.book(got, 8, seed)
            for charges in (True, False):
                whole = ls.week(got, MONDAY, w, h, beta, charges=charges)
                by_day = [ls.mark(got, day(MONDAY, n), day(MONDAY, 1), w, h, beta, charges=charges) for n in range(2, 9)]
                for part in PARTS:
                    summed = sum(one[part] for one in by_day)
                    self.assertLess((whole[part] - summed).abs().max(), 1e-12, part)
                self.assertLess((whole["price"] - whole["btc"] - whole["group"] - whole["pick"]).abs().max(), 1e-12)
                self.assertTrue((whole["charges"] <= 0).all())
                if not charges:
                    self.assertEqual(whole["charges"].abs().sum(), 0.0)
            # the price result is the position times the whole move, whatever happened in between
            close = got.close.where(ls.traded(got)).ffill()
            for name, size in w.items():
                path = ls.traded(got).loc[day(MONDAY, 1):day(MONDAY, 8), name]
                run, out = 0, day(MONDAY, 8)
                for d, on in path.items():
                    run = 0 if on else run + 1
                    if run == 3:
                        out = d
                        break
                move = close.loc[out, name] / close.loc[day(MONDAY, 1), name] - 1
                self.assertAlmostEqual(whole["price"][name], size * move, delta=1e-12)
                self.assertEqual(whole["settled"][name], float(run == 3))
            missing, settled = missing + whole["unfunded"].sum(), settled + whole["settled"].sum()
        self.assertGreater(missing, 500)
        self.assertGreater(settled, 100)

    def test_the_sum_of_a_week_is_the_formula_of_section_nine(self):
        got = walk(12, 140, MONDAY, seed=2)
        w, h, beta = self.book(got, 8)
        whole, e, x = ls.week(got, MONDAY, w, h, beta), day(MONDAY, 1), day(MONDAY, 8)
        want = h * (got.btc_close[x] / got.btc_close[e] - 1)
        for name, size in w.items():
            want += size * (got.close.loc[x, name] / got.close.loc[e, name] - 1)
        for d in (day(e, n) for n in range(1, 8)):
            want -= h * got.btc_funding[d] * got.btc_close[day(d, -1)] / got.btc_close[e]
            for name, size in w.items():
                want -= size * got.funding.loc[d, name] * got.close.loc[day(d, -1), name] / got.close.loc[e, name]
        self.assertAlmostEqual(total(whole), want, delta=1e-12)
        # Monday's and the entry day's funding, and the day after the exit, are not the book's
        other = changed(got, funding=lambda f: (f.loc.__setitem__(slice(None, e), 9.0),
                                                f.loc.__setitem__(slice(day(x, 1), None), 9.0)))
        self.assertEqual(total(ls.week(other, MONDAY, w, h, beta)), total(whole))

    def test_the_week_is_linear_in_the_book(self):
        got = walk(12, 140, MONDAY, seed=6)
        w, h, beta = self.book(got, 8)
        one = ls.week(got, MONDAY, pd.Series(1.0, index=beta.index), 1.0, beta)
        whole = ls.week(got, MONDAY, w, h, beta)
        sizes = pd.Series({**w, "BTC": h})
        for part in ("price", "btc", "group", "pick", "funding"):
            self.assertLess((whole[part] - sizes * one[part].reindex(sizes.index)).abs().max(), 1e-14, part)

    def test_positive_funding_costs_a_long_and_pays_a_short(self):
        got = walk(4, 140, MONDAY, funding=0.0005, btc_funding=0.0002)
        beta = ls.risk(got, MONDAY)["beta"]
        whole = ls.week(got, MONDAY, pd.Series({"C000USDT": 0.1, "C001USDT": -0.1}), -0.1, beta)["funding"]
        self.assertLess(whole["C000USDT"], 0)
        self.assertGreater(whole["C001USDT"], 0)
        self.assertGreater(whole["BTC"], 0)  # a short hedge is paid too

    def stopped(self, after, resume=None):
        """C000USDT trades for the last time `after` days past MONDAY, at 12.0; flat bars at another price follow."""
        got = walk(6, 140, MONDAY, seed=8)
        off = (slice(day(MONDAY, after + 1), day(MONDAY, resume - 1) if resume else None), "C000USDT")
        return changed(got, close=lambda f: (f.loc.__setitem__((day(MONDAY, after), "C000USDT"), 12.0),
                                             f.loc.__setitem__(off, 5.0)),
                       high=lambda f: f.loc.__setitem__((day(MONDAY, after), "C000USDT"), 13.0),
                       volume_usd=lambda f: f.loc.__setitem__(off, 0.0), funding=lambda f: f.loc.__setitem__(off, np.nan))

    def test_a_settled_contract_leaves_at_its_last_traded_close_and_pays_five_percent(self):
        got = self.stopped(after=3)
        beta, entry = ls.risk(got, MONDAY)["beta"], got.close.loc[day(MONDAY, 1), "C000USDT"]
        for size in (0.1, -0.1):
            w = pd.Series({"C000USDT": size})
            whole = ls.week(got, MONDAY, w, 0.0, beta)
            self.assertAlmostEqual(whole["price"]["C000USDT"], size * (12.0 / entry - 1), delta=1e-15)
            self.assertEqual((whole["settled"]["C000USDT"], whole["unfunded"]["C000USDT"]), (1.0, 3.0))
            fee = sum(abs(size) * 12.0 / entry * got.funding.loc[day(MONDAY, n)].abs().median() for n in (4, 5, 6))
            self.assertAlmostEqual(whole["charges"]["C000USDT"], -0.05 * 0.1 - fee, delta=1e-15)
            self.assertEqual(ls.week(got, MONDAY, w, 0.0, beta, charges=False)["charges"].sum(), 0.0)
            # it leaves on the third day without a trade, and the day after there is nothing left of it
            for n, left in ((5, 0.0), (6, 1.0), (7, 0.0)):
                one = ls.mark(got, day(MONDAY, n), day(MONDAY, 1), w, 0.0, beta)
                self.assertEqual(one["settled"]["C000USDT"], left)
                if n == 7:
                    self.assertEqual([float(one[part].abs().sum()) for part in PARTS], [0.0] * len(PARTS))
            stands = lambda n, w=w: ls.drifted(got, day(MONDAY, n), day(MONDAY, 1), w, 0.0)[0].iloc[0]  # noqa: E731
            self.assertAlmostEqual(stands(5), size * 12.0 / entry, delta=1e-15)
            self.assertEqual(stands(8), 0.0)

    def test_a_contract_that_stops_on_the_entry_day_was_entered_at_mondays_close(self):
        got = self.stopped(after=0)
        beta, w = ls.risk(got, MONDAY)["beta"], pd.Series({"C000USDT": 0.1})
        whole = ls.week(got, MONDAY, w, 0.0, beta)
        self.assertEqual((whole["price"]["C000USDT"], whole["settled"]["C000USDT"]), (0.0, 1.0))
        self.assertEqual(ls.mark(got, day(MONDAY, 3), day(MONDAY, 1), w, 0.0, beta)["settled"]["C000USDT"], 1.0)

    def test_a_contract_that_stops_at_the_end_of_the_week_leaves_by_the_ordinary_exit(self):
        got = self.stopped(after=6)  # no trade on the second Monday and the exit day
        beta, w = ls.risk(got, MONDAY)["beta"], pd.Series({"C000USDT": -0.1})
        whole, entry = ls.week(got, MONDAY, w, 0.0, beta), got.close.loc[day(MONDAY, 1), "C000USDT"]
        self.assertAlmostEqual(whole["price"]["C000USDT"], -0.1 * (12.0 / entry - 1), delta=1e-15)
        self.assertEqual(whole["settled"]["C000USDT"], 0.0)
        self.assertNotEqual(ls.drifted(got, day(MONDAY, 8), day(MONDAY, 1), w, 0.0)[0].iloc[0], 0.0)  # still to be sold

    def test_two_days_without_a_trade_are_not_a_settlement(self):
        got = self.stopped(after=3, resume=6)
        beta, w = ls.risk(got, MONDAY)["beta"], pd.Series({"C000USDT": 0.1})
        whole = ls.week(got, MONDAY, w, 0.0, beta)
        close = got.close["C000USDT"]
        self.assertEqual(whole["settled"]["C000USDT"], 0.0)
        move = close[day(MONDAY, 8)] / close[day(MONDAY, 1)] - 1
        self.assertAlmostEqual(whole["price"]["C000USDT"], 0.1 * move, delta=1e-15)
        # the flat bar's own price is never used: the last traded close stands, and the return comes on the day it trades
        self.assertEqual(ls.mark(got, day(MONDAY, 4), day(MONDAY, 1), w, 0.0, beta)["price"]["C000USDT"], 0.0)
        back = ls.mark(got, day(MONDAY, 6), day(MONDAY, 1), w, 0.0, beta)["price"]["C000USDT"]
        self.assertAlmostEqual(back, 0.1 * (close[day(MONDAY, 6)] - 12.0) / close[day(MONDAY, 1)], delta=1e-15)

    def test_a_contract_that_trades_again_after_it_left_earns_nothing_more(self):
        got = self.stopped(after=2, resume=7)  # four days out
        beta, w = ls.risk(got, MONDAY)["beta"], pd.Series({"C000USDT": -0.1})
        whole, entry = ls.week(got, MONDAY, w, 0.0, beta), got.close.loc[day(MONDAY, 1), "C000USDT"]
        self.assertAlmostEqual(whole["price"]["C000USDT"], -0.1 * (12.0 / entry - 1), delta=1e-15)
        self.assertEqual(whole["settled"]["C000USDT"], 1.0)

    def test_a_missing_funding_day_is_charged_to_either_side(self):
        got = walk(5, 140, MONDAY, seed=12)
        d = day(MONDAY, 4)
        got = changed(got, funding=lambda f: f.loc.__setitem__((d, "C000USDT"), np.nan),
                      btc_funding=lambda s: s.__setitem__(d, np.nan))
        beta, entry = ls.risk(got, MONDAY)["beta"], day(MONDAY, 1)
        median = got.funding.loc[d].abs().median()  # over the four names that have it
        for size in (0.2, -0.2):
            w = pd.Series({"C000USDT": size, "C001USDT": size})
            one = ls.mark(got, d, entry, w, -0.3, beta)
            held = 0.2 * got.close.loc[day(d, -1), "C000USDT"] / got.close.loc[entry, "C000USDT"]
            self.assertAlmostEqual(one["charges"]["C000USDT"], -held * median, delta=1e-15)
            hedge = 0.3 * got.btc_close[day(d, -1)] / got.btc_close[entry]
            self.assertAlmostEqual(one["charges"]["BTC"], -hedge * median, delta=1e-15)
            self.assertEqual((one["charges"]["C001USDT"], one["funding"]["C000USDT"]), (0.0, 0.0))
            self.assertEqual(one["unfunded"].tolist(), [1.0, 0.0, 1.0])
            off = ls.mark(got, d, entry, w, -0.3, beta, charges=False)
            self.assertEqual((off["charges"].abs().sum(), off["unfunded"].sum()), (0.0, 2.0))

    def test_a_day_nobody_has_funding_for_takes_the_last_median(self):
        got = walk(5, 140, MONDAY, seed=12)
        d, beta = day(MONDAY, 4), ls.risk(got, MONDAY)["beta"]
        none = changed(got, funding=lambda f: f.loc.__setitem__(slice(day(d, -1), d), np.nan))
        w, entry = pd.Series({"C000USDT": 0.2}), day(MONDAY, 1)
        held = 0.2 * got.close.loc[day(d, -1), "C000USDT"] / got.close.loc[entry, "C000USDT"]
        self.assertAlmostEqual(ls.mark(none, d, entry, w, 0.0, beta)["charges"]["C000USDT"],
                               -held * got.funding.loc[day(d, -2)].abs().median(), delta=1e-15)
        with self.assertRaises(ValueError):
            ls.mark(changed(got, funding=lambda f: f.loc.__setitem__(slice(None), np.nan)), d, entry, w, 0.0, beta)

    def test_a_day_is_marked_the_same_later(self):
        got = walk(8, 140, MONDAY, seed=14)
        w, h, beta = self.book(got, 6)
        d = day(MONDAY, 4)
        later = changed(got, **{name: lambda f: f.loc.__setitem__(slice(day(d, 1), None), 77.0)
                                for name in ("close", "volume_usd", "funding", "btc_close", "btc_funding")})
        one, two = (ls.mark(b, d, day(MONDAY, 1), w, h, beta) for b in (got, later))
        for part in PARTS:
            pd.testing.assert_series_equal(one[part], two[part], check_exact=True)

    def test_the_group_is_the_weeks_list_not_the_names_held(self):
        got = walk(5, 140, MONDAY, seed=16)
        beta, d, entry = ls.risk(got, MONDAY)["beta"], day(MONDAY, 2), day(MONDAY, 1)
        r_btc = got.btc_close[d] / got.btc_close[entry] - 1
        mean = np.mean([got.close.loc[d, c] / got.close.loc[entry, c] - 1 - beta[c] * r_btc for c in beta.index])
        one = ls.mark(got, d, entry, pd.Series({"C002USDT": -0.1}), 0.4, beta)
        self.assertAlmostEqual(one["group"]["C002USDT"], -0.1 * mean, delta=1e-15)
        self.assertAlmostEqual(one["btc"]["C002USDT"], -0.1 * beta["C002USDT"] * r_btc, delta=1e-15)
        self.assertAlmostEqual(one["btc"]["BTC"], 0.4 * r_btc, delta=1e-15)
        self.assertEqual((one["group"]["BTC"], one["pick"]["BTC"]), (0.0, 0.0))

    def test_a_name_that_did_not_trade_is_not_in_that_days_group(self):
        got = self.stopped(after=2)  # C000USDT stops on Wednesday
        beta, d, entry = ls.risk(got, MONDAY)["beta"], day(MONDAY, 3), day(MONDAY, 1)
        r_btc = got.btc_close[d] / got.btc_close[day(d, -1)] - 1
        rest = [c for c in beta.index if c != "C000USDT"]
        mean = np.mean([got.close.loc[d, c] / got.close.loc[day(d, -1), c] - 1 - beta[c] * r_btc for c in rest])
        one = ls.mark(got, d, entry, pd.Series({"C002USDT": 0.1}), 0.0, beta)
        size = 0.1 * got.close.loc[day(d, -1), "C002USDT"] / got.close.loc[entry, "C002USDT"]
        self.assertAlmostEqual(one["group"]["C002USDT"], size * mean, delta=1e-15)

    def test_what_cannot_be_marked_is_refused(self):
        got = walk(4, 140, MONDAY)
        beta, w, e = ls.risk(got, MONDAY)["beta"], pd.Series({"C000USDT": 0.1}), day(MONDAY, 1)
        for error, call in (
                (ValueError, lambda: ls.mark(got, e, e, w, 0.0, beta)),  # the entry day earns nothing
                (ValueError, lambda: ls.week(got, day(MONDAY, 14), w, 0.0, beta)),  # not over yet
                (ValueError, lambda: ls.mark(changed(got, btc_close=lambda s: s.__setitem__(day(e, 1), np.nan)), day(e, 2),
                                             e, w, 0.0, beta)),
                (KeyError, lambda: ls.mark(got, day(e, 1), e, pd.Series({"XUSDT": 0.1}), 0.0, beta)),
                (KeyError, lambda: ls.mark(got, day(e, 1), e, w, 0.0, beta.drop("C000USDT")))):
            with self.assertRaises(error):
                call()

    def test_drifted_weights_and_no_cost_for_standing_still(self):
        got = walk(6, 140, MONDAY, seed=18)
        w, h, beta = self.book(got, 4)
        e, x = day(MONDAY, 1), day(MONDAY, 8)
        now, hedge = ls.drifted(got, x, e, w, h)
        for name in w.index:
            self.assertAlmostEqual(now[name], w[name] * got.close.loc[x, name] / got.close.loc[e, name], delta=1e-15)
        self.assertAlmostEqual(hedge, h * got.btc_close[x] / got.btc_close[e], delta=1e-15)
        adv = ls.risk(got, MONDAY)["adv"]
        self.assertEqual(ls.trade_cost(now, hedge, now, hedge, adv).sum(), 0.0)
        self.assertGreater(ls.trade_cost(w, h, now, hedge, adv).sum(), 0.0)


NOW = datetime(2026, 12, 17, 8, 45, tzinfo=timezone.utc)


class Files(unittest.TestCase):
    """load(), on a long store built by its own puller from a fake Binance, beside a data/panel_xs that goes on from it."""

    @classmethod
    def setUpClass(cls):
        cls.top = tempfile.mkdtemp()
        cls.net = net = FakeBinance(NOW)
        net.add("BTCUSDT", "2026-09-20", "2026-12-16", price=60000.0)
        net.add("ETHUSDT", "2026-09-25", "2026-12-16", price=3000.0)
        net.add("SOLUSDT", "2026-10-02", "2026-12-16", price=100.0)
        net.add("BNXUSDT", "2026-09-10", "2026-10-10", price=150.0, listed=False)
        net.add("BNXUSDT", "2026-10-11", "2026-12-16", price=1.4, onboard="2026-10-11")
        net.add("FTTUSDT", "2026-09-12", "2026-11-14", price=20.0, listed=False, flat_to="2026-11-30")
        # rule 1 has three parts, and each of these fails one: the exchange's type, the repo's denylist, the classes list
        net.add("ACMEUSDT", "2026-10-03", "2026-12-16", price=400.0, under="EQUITY", kind="TRADIFI_PERPETUAL")
        net.add("PAXGUSDT", "2026-10-03", "2026-12-16", price=4000.0)
        net.add("USDCUSDT", "2026-10-04", "2026-12-16", price=1.0, drift=0.0)
        net.add("ZAPUSDT", "2026-10-05", "2026-12-16", price=1.0)
        net.add("NEWUSDT", "2026-12-05", "2026-12-16", price=2.0)
        cls.whole = os.path.join(cls.top, "whole")
        with cls.patched(cls.whole):
            out = px.run(getter=net.get, now=NOW)
        assert out["completed"], out
        for symbol in net.bars:
            if symbol != "BNXUSDT":
                cls.panel(cls.whole, symbol, net.bars[symbol])
        cls.panel(cls.whole, "BNXUSDT", {d: b for d, b in net.bars["BNXUSDT"].items() if d >= "2026-10-11"})
        for other in ("bybit_SOLUSDT", "okx_SOL-USDT-SWAP"):  # the box has thousands of them in this folder
            with open(os.path.join(cls.whole, "data", "panel_xs", other + ".csv"), "w") as handle:
                handle.write("date,close,volume_usd\n2026-12-01,55.5,9e9\n")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.top, True)

    @classmethod
    def panel(cls, root, symbol, rows, funding=3e-4):
        folder = os.path.join(root, "data", "panel_xs")
        os.makedirs(folder, exist_ok=True)
        pd.DataFrame([{"date": d, "close": b[0], "high": b[1], "low": b[2], "volume_base": b[3], "volume_usd": b[4],
                       "funding_rate": funding, "oi_usd": 1.0} for d, b in sorted(rows.items())]).to_csv(
            os.path.join(folder, f"binance_{symbol}.csv"), index=False)

    @classmethod
    def patched(cls, root):
        stack = contextlib.ExitStack()
        for target, name, value in ((pl, "STORE", os.path.join(root, "data", "panel_xs_long")),
                                    (ap, "PANEL", os.path.join(cls.top, "none")), (ur, "MIN_TRADING", 2),
                                    (px, "KNOWN", os.path.join(cls.top, "none")),
                                    (ck, "SENTINELS", {"FTTUSDT": ("2026-11-12", "2026-11-15")}),
                                    (ck, "STARTS", {"BTCUSDT": "2026-09-30"})):
            stack.enter_context(mock.patch.object(target, name, value))
        return stack

    def setUp(self):
        self.root = os.path.join(tempfile.mkdtemp(dir=self.top), "root")
        shutil.copytree(self.whole, self.root)
        patches = self.patched(self.root)
        self.addCleanup(patches.close)

    def load(self, classes=CLASSES, today="2026-12-17", **kw):
        return ls.load(self.root, classes, today=today, **kw)

    def bars_of(self, symbol, first, last):
        return [self.net.bars[symbol][d][0] for d in days(first, last)]

    def test_the_store_through_end_and_the_panel_after_it(self):
        got = self.load()
        self.assertEqual(list(got.close.columns), ["BNXUSDT", "BNXUSDT__life2", "FTTUSDT", "NEWUSDT", "SOLUSDT", "ZAPUSDT"])
        self.assertEqual((got.close.index[0], got.close.index[-1]), (pd.Timestamp("2026-09-10"), pd.Timestamp("2026-12-16")))
        np.testing.assert_allclose(got.close["SOLUSDT"].dropna(), self.bars_of("SOLUSDT", "2026-10-02", "2026-12-16"), rtol=1e-12)
        np.testing.assert_allclose(got.btc_close.dropna(), self.bars_of("BTCUSDT", "2026-09-20", "2026-12-16"), rtol=1e-12)
        self.assertEqual((got.left_out, got.jumps, got.no_tail, got.unknown_class), ({}, [], [], ["FTTUSDT"]))
        # the source changes on 1 December: panel_xs says something else for November and for December here
        changed_days = {d: (b[0] * 1.5, b[1] * 1.5, b[2] * 1.5, *b[3:]) for d, b in self.net.bars["SOLUSDT"].items()}
        self.panel(self.root, "SOLUSDT", changed_days, funding=-7e-4)
        other = self.load()
        ratio = other.close["SOLUSDT"] / got.close["SOLUSDT"]
        np.testing.assert_allclose(ratio[:ls.END].dropna(), 1.0, rtol=1e-12)
        np.testing.assert_allclose(ratio["2026-12-01":], 1.5, rtol=1e-9)
        self.assertEqual(set(other.funding["SOLUSDT"]["2026-12-01":]), {-7e-4})
        np.testing.assert_allclose(other.funding["SOLUSDT"]["2026-10-05":ls.END], 3e-4, rtol=1e-9)  # three settlements of 1 bp

    def test_a_relisted_symbol_is_two_contracts_and_a_dead_ones_flat_bars_are_gone(self):
        got = self.load()
        self.assertEqual((got.close["BNXUSDT"].last_valid_index(), got.close["BNXUSDT__life2"].first_valid_index()),
                         (pd.Timestamp("2026-10-10"), pd.Timestamp("2026-10-11")))
        self.assertEqual(got.close["BNXUSDT__life2"].last_valid_index(), pd.Timestamp("2026-12-16"))
        self.assertEqual(got.close["FTTUSDT"].last_valid_index(), pd.Timestamp("2026-11-14"))
        self.assertTrue(got.funding["FTTUSDT"]["2026-11-15":].isna().all())
        self.assertEqual(ls.listed_days(got, "2026-12-14")[["BNXUSDT", "BNXUSDT__life2", "NEWUSDT"]].tolist(), [95, 64, 9])

    def test_a_contract_listed_again_after_end_starts_a_life(self):
        rows = {d: b for d, b in self.net.bars["SOLUSDT"].items() if d <= "2026-12-03"}
        rows.update({d: (500.0, 510.0, 490.0, 10.0, 5000.0) for d in days("2026-12-04", "2026-12-16")})
        self.panel(self.root, "SOLUSDT", rows)
        got = self.load()
        self.assertEqual((got.close["SOLUSDT"].last_valid_index(), got.close["SOLUSDT__life2"].first_valid_index()),
                         (pd.Timestamp("2026-12-03"), pd.Timestamp("2026-12-04")))
        self.assertEqual(got.jumps, [])  # the new price unit is nobody's return
        self.assertEqual(ls.contract(got, "SOL", "2026-12-07"), "SOLUSDT__life2")

    def test_without_the_store_the_panel_alone_serves(self):
        with_store = self.load()
        shutil.rmtree(os.path.join(self.root, "data", "panel_xs_long"))
        with self.assertRaises(ck.BadStore):
            self.load()
        with open(os.path.join(self.root, "data", "binance_listings.csv"), "w") as handle:
            handle.write("symbol,contract_type,underlying_type,status\nACMEUSDT,TRADIFI_PERPETUAL,EQUITY,TRADING\n"
                         "SOLUSDT,PERPETUAL,COIN,TRADING\n")
        got = self.load(history=False)
        self.assertEqual(list(got.close.columns), ["BNXUSDT", "FTTUSDT", "NEWUSDT", "SOLUSDT", "ZAPUSDT"])
        np.testing.assert_allclose(got.close["SOLUSDT"], with_store.close["SOLUSDT"].reindex(got.close.index), rtol=1e-12)
        self.assertEqual(got.close["FTTUSDT"].last_valid_index(), pd.Timestamp("2026-11-14"))
        self.assertEqual(got.unknown_class, ["BNXUSDT", "FTTUSDT", "NEWUSDT", "ZAPUSDT"])

    def test_another_venue(self):
        for name in ("bybit_SOLUSDT.csv", "okx_SOL-USDT-SWAP.csv"):
            with self.assertRaisesRegex(ValueError, "not a Binance file"):
                ls.read_bars(os.path.join(self.root, "data", "panel_xs", name))
        # beside Binance's files they are never opened: the closes come from Binance, and without a Binance file nothing does
        self.assertNotIn(55.5, self.load().close["SOLUSDT"].tolist())
        os.remove(os.path.join(self.root, "data", "panel_xs", "binance_SOLUSDT.csv"))
        self.assertNotIn("SOLUSDT", self.load(history=False).close.columns)
        # a store whose index names one is refused
        row = {"id": "SOLUSDT", "symbol": "SOLUSDT", "file": "bybit_SOLUSDT.csv", "first_day": "2026-10-02"}
        with mock.patch.object(ck, "require", return_value={"through": "2026-12-16", "rows": [row]}):
            with self.assertRaisesRegex(ValueError, "bybit_SOLUSDT.csv is not a Binance file"):
                self.load()

    def test_files_without_bars_or_columns(self):
        folder = os.path.join(self.root, "data", "panel_xs")
        for name, text in (("AAAUSDT", "date,close,volume_usd,funding_rate,oi_usd\n"),  # build_panel_xs's empty file
                           ("BBBUSDT", "date,funding_rate\n2026-12-01,0.0001\n"),
                           ("CCCUSDT", "date,close,volume_usd\n2026-12-01,2.5,100\n2026-12-02,,\n2026-12-03,2.6,100\n")):
            with open(os.path.join(folder, f"binance_{name}.csv"), "w") as handle:
                handle.write(text)
        for history in (True, False):
            got = self.load(history=history)
            self.assertEqual([c for c in got.close.columns if c[:3] in ("AAA", "BBB", "CCC")], ["CCCUSDT"])
            self.assertTrue(got.funding["CCCUSDT"].isna().all())  # no funding on file is no reading, not a zero
            self.assertEqual(ls.traded(got)["CCCUSDT"]["2026-12-01":"2026-12-04"].tolist(), [True, False, True, False])

    def test_todays_bar_is_dropped(self):
        rows = dict(self.net.bars["SOLUSDT"], **{"2026-12-17": (1.0, 1.1, 0.9, 5.0, 5.0)})
        self.panel(self.root, "SOLUSDT", rows)
        self.assertEqual(self.load().close.index[-1], pd.Timestamp("2026-12-16"))
        self.assertEqual(self.load(today="2026-12-18").close.index[-1], pd.Timestamp("2026-12-17"))

    def test_a_contract_the_check_refuses_is_left_out_by_name_or_not_at_all(self):
        path = os.path.join(self.root, "data", "panel_xs_long", "binance_ZAPUSDT.csv")
        with open(path, "a") as handle:
            handle.write("2026-11-30,1,1,1,1,1,0,3,8,0,m\n")
        with self.assertRaises(ck.BadStore):
            self.load()
        got = self.load({**CLASSES, "left_out": {"ZAPUSDT": "its file was edited", "SOLUSDT": "nothing is wrong with it"}})
        self.assertNotIn("ZAPUSDT", got.close.columns)  # nor does it come back from data/panel_xs as a new listing
        self.assertIn("SOLUSDT", got.close.columns)
        self.assertEqual(got.left_out, {"ZAPUSDT": "its file was edited"})

    def test_what_a_book_holds_is_loaded_whatever_the_lists_say_now(self):
        shutil.rmtree(os.path.join(self.root, "data", "panel_xs_long"))
        with open(os.path.join(self.root, "data", "binance_listings.csv"), "w") as handle:
            handle.write("symbol,underlying_type\nACMEUSDT,EQUITY\nNEWUSDT,EQUITY\nSOLUSDT,COIN\nZAPUSDT,COIN\nFTTUSDT,COIN\n")
        before = self.load({"exclude": CLASSES["exclude"], "left_out": {}}, history=False)
        now = {"exclude": {**CLASSES["exclude"], "SOL": "a typing error"}, "left_out": {"ZAPUSDT": "the store's check refuses it"}}
        self.assertEqual(list(self.load(now, history=False).close.columns), ["BNXUSDT", "FTTUSDT"])
        held = ["SOLUSDT", "ZAPUSDT", "NEWUSDT", "FTTUSDT", "GONEUSDT"]
        got = self.load(now, history=False, keep=held)
        self.assertEqual(list(got.close.columns), ["BNXUSDT", "FTTUSDT", "NEWUSDT", "SOLUSDT", "ZAPUSDT"])
        self.assertEqual((got.kept, got.left_out), (["NEWUSDT", "SOLUSDT", "ZAPUSDT"], {}))
        pd.testing.assert_frame_equal(got.close[["SOLUSDT", "ZAPUSDT"]], before.close[["SOLUSDT", "ZAPUSDT"]])
        fresh = ls.new_list_bars(got)
        self.assertEqual((list(fresh.close.columns), fresh.kept), (["BNXUSDT", "FTTUSDT"], []))
        self.assertIs(ls.new_list_bars(fresh), fresh)

    def test_names_the_store_or_the_panel_lacks_are_named(self):
        self.panel(self.root, "OLDUSDT", {d: (3.0, 3.1, 2.9, 10.0, 30.0) for d in days("2026-11-20", "2026-12-16")})
        os.remove(os.path.join(self.root, "data", "panel_xs", "binance_ZAPUSDT.csv"))
        got = self.load()
        self.assertEqual(list(got.left_out), ["OLDUSDT"])  # older than END, so not a new listing
        self.assertIn("2026-11-20", got.left_out["OLDUSDT"])
        self.assertEqual(got.no_tail, ["ZAPUSDT"])  # trading in the store after END; here it would read as settled

    def test_a_big_move_in_one_life_is_listed_and_kept(self):
        rows, at = dict(self.net.bars["NEWUSDT"]), "2026-12-10"
        before = rows["2026-12-09"][0]
        for n, d in enumerate(days(at, "2026-12-16")):
            rows[d] = (before * 5, before * 5.5, before * (0.9 if not n else 4.5), 10.0, 99.0)
        self.panel(self.root, "NEWUSDT", rows)
        got = self.load()
        self.assertEqual([(c, d) for c, d, _ in got.jumps], [("NEWUSDT", at)])
        self.assertAlmostEqual(got.jumps[0][2], 5.0, delta=1e-12)
        self.assertAlmostEqual(got.close.loc[at, "NEWUSDT"] / before, 5.0, delta=1e-12)

    def test_a_store_that_ends_before_the_cut_or_a_bad_class_list(self):
        with mock.patch.object(ls, "END", "2026-12-20"):
            with self.assertRaisesRegex(ck.BadStore, "ends 2026-12-16, before 2026-12-20"):
                self.load()
        for classes in ({}, {"excluded": CLASSES["exclude"]}, {"exclude": {"BTC": "x"}}, {"exclude": ["BTC", "ETH"]},
                        {**CLASSES, "left_out": {"ZAP": "no USDT"}}, {**CLASSES, "left_out": {"ZAPUSDT": ""}}):
            with self.assertRaises(ValueError):
                self.load(classes)
        os.remove(os.path.join(self.root, "data", "panel_xs", "binance_BTCUSDT.csv"))
        with self.assertRaisesRegex(ValueError, "BTCUSDT"):
            self.load(history=False)


class NothingElse(unittest.TestCase):
    def test_numpy_and_pandas_only_and_no_write(self):
        with open(os.path.join(REPO, "regime_tester", "ls_core.py"), encoding="utf-8") as handle:
            tree = ast.parse(handle.read())
        imports = {name.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import) for name in node.names}
        imports |= {node.module.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
        self.assertEqual(imports - {"__future__", "csv", "dataclasses", "datetime", "importlib", "json", "os", "sys"},
                         {"numpy", "pandas", "regime_tester"})
        calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
        named = {getattr(c.func, "attr", getattr(c.func, "id", "")) for c in calls}
        self.assertFalse(named & {"to_csv", "to_json", "write", "write_atomic", "dump", "makedirs", "remove", "replace", "print",
                                  "urlopen", "getenv"}, named)
        for call in calls:
            if getattr(call.func, "id", "") == "open":
                self.assertEqual(len(call.args), 1)  # no mode: reading


if __name__ == "__main__":
    unittest.main()
