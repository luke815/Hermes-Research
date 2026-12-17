"""LS2: the study's calculations (regime_tester/ls2.py) and its runner (scripts/ls2_run.py), against LS2_PREREG.md.

Synthetic bars only: no real price, no network, no LS2 figure on market data. LS2_FULL=1 adds one run of all four gates on
310 weeks and 900 names, which takes minutes, and prints its time and memory.
"""

import ast
import collections
import contextlib
import copy
import csv
import dataclasses
import functools
import hashlib
import io
import itertools
import json
import math
import os
import re
import resource
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
for path in (REPO, os.path.join(REPO, "scripts"), HERE):
    sys.path.insert(0, path)

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

import append_panel_xs as ap  # noqa: E402
import check_panel_long as ck  # noqa: E402
import ls2_run as run  # noqa: E402
import panel_xs_long as px  # noqa: E402
import universe_refresh as ur  # noqa: E402
from fake_binance import FakeBinance  # noqa: E402
from regime_tester import ls2, ls_core as ls, panel_long as pl, results_io  # noqa: E402

DAY = ls2.DAY
PREREG = "52c3ec22ef89cfde95269d8623de5a26009fb6935b5cbfc264bfa57e93e4673b"


def synthetic(names, weeks, seed=0, last=ls2.LAST_EXIT, dead=0.1, missing=0.003):
    """Bars of `names` coins through `last`, with `weeks` signal Mondays whose lists can be full, as the market has them: a
    common move, betas, fat tails, funding that differs by name, coins that start late, and some that stop."""
    rng = np.random.default_rng(seed)
    index = pd.date_range(pd.Timestamp(last) - (7 * weeks + 221) * DAY, last)
    t = len(index)
    btc, alts = rng.normal(0.0005, 0.025, t), rng.normal(-0.0003, 0.02, t)
    own = rng.uniform(0.02, 0.07, names) * rng.standard_t(4, (t, names)) / math.sqrt(2)
    move = np.clip(rng.normal(1, 0.25, names) * btc[:, None] + rng.normal(1, 0.35, names) * alts[:, None] + own, -0.6, 3)
    start = rng.integers(0, max(1, t - 200), names)
    start[:max(names // 3, 50)] = 0
    stop = np.where(rng.random(names) < dead, np.minimum(t, start + rng.integers(150, t + 150, names)), t)
    live = (np.arange(t)[:, None] >= start) & (np.arange(t)[:, None] < stop)
    level = rng.lognormal(0, 2, names) * np.exp(np.cumsum(np.log1p(move), axis=0))
    volume = rng.lognormal(np.log(rng.lognormal(18.5, 0.8, names)), 0.4, (t, names))
    funding = rng.normal(0.0002, 0.0006, (t, names)) + rng.normal(0, 0.0003, names)
    funding[rng.random(funding.shape) < missing] = np.nan
    columns = [f"C{i:04d}USDT" for i in range(names)]

    def frame(values):
        return pd.DataFrame(np.where(live, values, np.nan), index=index, columns=columns)
    return ls.Bars(frame(level), frame(level * 1.02), frame(level * 0.98), frame(volume), frame(funding),
                   pd.Series(20000 * np.cumprod(1 + btc), index=index), pd.Series(rng.normal(0.0003, 0.0002, t), index=index))


def weeks_of(bars, weeks, last=ls2.LAST):
    return [ls2.monday(bars, t) for t in ls2.mondays(pd.Timestamp(last) - 7 * (weeks - 1) * DAY, last)]


def november(bars):
    return {name: bars.close.loc["2026-11-01":"2026-11-30", name].dropna() for name in bars.close.columns}


def edited(bars, **changes):
    """A copy of the bars; each change is a function that gets a copy of that frame."""
    made = {}
    for name, change in changes.items():
        made[name] = getattr(bars, name).copy()
        change(made[name])
    return dataclasses.replace(bars, **made)


def read(path):
    with open(path, "rb") as handle:
        return handle.read()


@functools.lru_cache(maxsize=None)
def small():
    """(bars, weeks) that most tests read: 70 names and 30 weeks."""
    bars = synthetic(70, 30, seed=3)
    return bars, weeks_of(bars, 30)


class Files(unittest.TestCase):
    def test_the_preregistration_is_the_delivered_text(self):
        with open(os.path.join(REPO, "research", "outside", "LS2_PREREG.md"), "rb") as handle:
            self.assertEqual(hashlib.sha256(handle.read()).hexdigest(), PREREG)

    def test_the_classes_file_is_one_ls_core_takes(self):
        classes = run.read_classes(REPO)
        exclude, left_out = ls._classes(classes)
        self.assertEqual(left_out, {})
        self.assertLessEqual({"BTC", "ETH", "USDC", "BTCDOM", "DEFI", "FOOTBALL", "BLUEBIRD", "ALL", "XAU", "XAG", "PAXG", "XAUT",
                              "XPT", "XPD", "COPPER"}, exclude)
        self.assertFalse(exclude & set(classes["kept"]))
        with open(os.path.join(REPO, "data", "binance_symbols.txt"), encoding="utf-8") as handle:
            known = set(handle.read().split())
        # every name with USD or a fiat code in it was looked at, and no exclusion is a misspelt name without its reason
        for name in known:
            if name.startswith("USD") and name not in ("USDBRLUSDT",):
                self.assertIn(name[:-4], exclude | set(classes["kept"]), name)
        for name in exclude:
            self.assertTrue(name + "USDT" in known or "no perp" in classes["exclude"][name], name)

    def test_the_study_module_reads_and_writes_nothing(self):
        with open(os.path.join(REPO, "regime_tester", "ls2.py"), encoding="utf-8") as handle:
            tree = ast.parse(handle.read())
        imports = {one.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import) for one in node.names}
        imports |= {node.module.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
        self.assertEqual(imports, {"__future__", "math", "dataclasses", "typing", "numpy", "pandas", "regime_tester"})
        named = {getattr(node.func, "attr", getattr(node.func, "id", "")) for node in ast.walk(tree) if isinstance(node, ast.Call)}
        self.assertFalse(named & {"open", "print", "to_csv", "to_json", "write", "dump"}, named)

    def test_the_constants_are_the_preregistrations(self):
        self.assertEqual((len(ls2.mondays()), ls2.mondays()[0].weekday(), ls2.mondays()[-1] + 8 * DAY),
                         (310, 0, pd.Timestamp("2026-12-15")))
        self.assertEqual((ls2.T_ALL, ls2.T_RECENT, ls2.T_ALPHA, ls2.LAGS, ls2.BLOCK, ls2.DRAWS, ls2.SEED, ls2.RUNS, ls2.PERSISTENCE),
                         (3.6, 2.0, 2.0, 4, 6, 10000, 20261217, 2000, 0.85))
        self.assertEqual((ls2.MIN_WEEKS, ls2.MAX_UNFUNDED, ls2.MAX_LEFT_OUT, ls2.CLOSE_TOL, ls2.CLOSE_SHARE, ls2.LOOK_WEEKS),
                         (250, 0.05, 0.01, 0.0001, 0.99, 20))


class Signals(unittest.TestCase):
    def setUp(self):
        self.bars, weeks = small()
        self.at = weeks[-1]

    def test_by_hand(self):
        t, names = self.at.t, self.at.names
        one, two = names[0], names[1]

        def paid(frame):
            frame.loc[t - 6 * DAY:t, one] = [0.0010, 0.0020, np.nan, -0.0005, 0.0015, 0.0, 0.0020]  # six present, sum 0.0060
            frame.loc[t - 6 * DAY:t, two] = [-0.0007] * 7
            frame.loc[t + DAY, [one, two]] = 0.5
            frame.loc[t - 7 * DAY, [one, two]] = 0.5
        bars = edited(self.bars, funding=paid)
        at = ls2.monday(bars, t)
        got = ls2.signals(bars, at)
        self.assertAlmostEqual(got.loc[one, "FUNDING"], -0.0010, delta=1e-15)
        self.assertAlmostEqual(got.loc[two, "FUNDING"], 0.0007, delta=1e-15)
        self.assertEqual(got.loc[one, "CALM"], -at.risk.loc[one, "s"])
        first = self.bars.close[one].first_valid_index()
        self.assertAlmostEqual(got.loc[one, "AGE"], math.log((t - first).days), delta=1e-12)
        self.assertEqual(list(got.index), names)

    def test_calm_is_minus_the_residual_of_the_two_factor_fit(self):
        """s a second way: numpy's covariance after taking both factors out by projection."""
        t, name = self.at.t, self.at.names[3]
        got = -ls2.signals(self.bars, self.at).loc[name, "CALM"]
        days = pd.date_range(t - 89 * DAY, t)
        move = self.bars.close.pct_change(fill_method=None).clip(-0.3, 0.3)
        btc = self.bars.btc_close.pct_change(fill_method=None).clip(-0.3, 0.3)[days]
        alts = pd.Series({d: (move.loc[d, ls.tradeable(self.bars, d - ((d.weekday() - 1) % 7 + 1) * DAY)] - btc[d]).mean()
                          for d in days})
        y = move.loc[days, name]
        x = np.column_stack([btc - btc.mean(), alts - alts.mean()])
        left = (y - y.mean()) - x @ np.linalg.solve(x.T @ x, x.T @ (y - y.mean()))
        self.assertAlmostEqual(got, math.sqrt((left ** 2).sum() / 89), delta=1e-12)

    def test_ranks_with_ties(self):
        got = ls2.ranked(pd.DataFrame({"a": [3.0, 1.0, 1.0, 7.0]}, index=list("wxyz")))["a"]
        # ranks 3, 1.5, 1.5, 4 of 4
        self.assertEqual(got.tolist(), [0.125, -0.25, -0.25, 0.375])
        with self.assertRaises(ValueError):
            ls2.ranked(pd.DataFrame({"a": [1.0, np.nan]}))

    def test_the_regression_by_hand(self):
        # five names, gamma flat, beta 0..4 clipped at its 2.5th and 97.5th percentile: 0.1, 1, 2, 3, 3.9
        risk = pd.DataFrame({"beta": [0.0, 1, 2, 3, 4], "gamma": [1.0] * 5}, index=list("abcde"))
        u = pd.DataFrame({"u": [0.2, -0.4, 0.0, 0.4, -0.2]}, index=risk.index)
        beta = [0.1, 1, 2, 3, 3.9]
        slope = sum((b - 2) * v for b, v in zip(beta, u["u"])) / sum((b - 2) ** 2 for b in beta)
        want = [v - slope * (b - 2) for b, v in zip(beta, u["u"])]
        np.testing.assert_allclose(ls2.neutral(u, risk)["u"], want, atol=1e-14)

    def test_scores_have_no_correlation_with_clipped_beta_and_gamma_in_any_week(self):
        bars, weeks = small()
        for at in weeks:
            got = ls2.scores(ls2.signals(bars, at), at)
            self.assertEqual(list(got), ["three", "funding", "calm", "age"])
            for name in ("beta", "gamma"):
                x = at.risk.loc[at.names, name]
                x = x.clip(*np.percentile(x, [2.5, 97.5]))
                for book in got:
                    self.assertLess(abs(np.corrcoef(got[book], x)[0, 1]), 1e-10)
            np.testing.assert_allclose(got.sum(), 0, atol=1e-11)

    def test_the_books_are_the_mean_rank_and_funding_alone(self):
        bars, weeks = small()
        signal = ls2.signals(bars, weeks[0])
        u = (signal.rank() - 0.5) / len(signal) - 0.5
        got = ls2.scores(signal, weeks[0])
        risk = weeks[0].risk.loc[weeks[0].names]
        for book, raw in (("three", (u["FUNDING"] + u["CALM"] + u["AGE"]) / 3), ("funding", u["FUNDING"]), ("calm", u["CALM"]),
                          ("age", u["AGE"])):
            np.testing.assert_allclose(got[book], ls2.neutral(raw.to_frame("x"), risk)["x"], atol=1e-12)


class Books(unittest.TestCase):
    """chain and results against §8 and §9 written out again."""

    def scores(self, bars, weeks, book="three"):
        table = {at.t: ls2.scores(ls2.signals(bars, at), at)[book] for at in weeks if at.counted}
        return lambda at: table[at.t]

    def skipping(self, weeks, *numbers):
        """The weeks with some Mondays emptied below 40 names."""
        return [dataclasses.replace(at, names=at.names[:39]) if i in numbers else at for i, at in enumerate(weeks)]

    def test_names_are_held_from_the_monday_before_and_from_nothing_after_a_skipped_one(self):
        bars, weeks = small()
        weeks = self.skipping(weeks, 4)
        score = self.scores(bars, weeks)
        got = ls2.chain(weeks, score)
        self.assertNotIn(weeks[4].t, got)
        held = [ls.pick(score(weeks[3]), got[weeks[2].t].longs, got[weeks[2].t].shorts), ls.pick(score(weeks[5]), (), ())]
        self.assertEqual([(got[weeks[i].t].longs, got[weeks[i].t].shorts) for i in (3, 5)], held)
        self.assertNotEqual(held[0], ls.pick(score(weeks[3]), (), ()))  # the band did something
        fresh = ls2.chain(weeks, score, hold=False)
        self.assertEqual(fresh[weeks[3].t].longs, ls.pick(score(weeks[3]), (), ())[0])

    def test_the_week_is_the_formula_of_section_nine(self):
        """net = sum(w * price return) + h * BTC return - funding - trading - settlement charges, by loops over names."""
        bars, weeks = small()
        weeks = self.skipping(weeks, 10)
        stop = weeks[6].t + 3 * DAY  # one long and one short stop trading after that Thursday's close
        score = self.scores(bars, weeks)
        first = ls2.chain(weeks, score)[weeks[6].t]
        halted = [first.longs[0], first.shorts[0]]
        bars = edited(bars, **{name: lambda f: f.loc.__setitem__((slice(stop + DAY, None), halted), np.nan)
                               for name in ("close", "high", "low", "volume_usd", "funding")})
        weeks = self.skipping([ls2.monday(bars, at.t) for at in weeks], 10)
        score = self.scores(bars, weeks)
        chosen = ls2.chain(weeks, score)
        rows, coins = ls2.results(bars, weeks, chosen)
        self.assertEqual(len(rows), 29)
        close, funding = bars.close, bars.funding
        cost_of = dict.fromkeys(chosen, 0.0)
        net = {}
        for at in weeks:
            if at.t not in chosen:
                continue
            book, e, x = chosen[at.t], at.t + DAY, at.t + 8 * DAY
            total = book.h * (bars.btc_close[x] / bars.btc_close[e] - 1)
            total -= sum(book.h * bars.btc_funding[d] * bars.btc_close[d - DAY] / bars.btc_close[e] for d in pd.date_range(e + DAY, x))
            end = {name: size for name, size in book.w.items()}
            for name, size in book.w.items():
                last = close[name][:x].last_valid_index()
                total += size * (close.loc[last, name] / close.loc[e, name] - 1)
                end[name] = size * close.loc[x, name] / close.loc[e, name] if last == x else 0.0
                if last < x - 2 * DAY:
                    total -= 0.05 * abs(size)
                for d in pd.date_range(e + DAY, x):
                    n = size * close[name][:d - DAY].dropna().iloc[-1] / close.loc[e, name]
                    if last <= d - 4 * DAY:
                        continue  # it left at the end of the third day without a trade
                    paid = funding.loc[d, name]
                    total -= abs(n) * funding.loc[d, at.risk.index].abs().median() if np.isnan(paid) else n * paid
            net[at.t] = total
            after = chosen.get(x - DAY)
            known = bars.volume_usd.loc[x - 30 * DAY:x - DAY].median()  # every name's, also of one that left the list
            for name in set(end) | (set(after.w.index) if after else set()):
                rate = 0.0015 if known[name] >= 100e6 else 0.0030
                cost_of[at.t if after is None else x - DAY] += rate * abs((after.w.get(name, 0.0) if after else 0.0) - end.get(name, 0.0))
            h_end = book.h * bars.btc_close[x] / bars.btc_close[e]
            cost_of[at.t if after is None else x - DAY] += 0.0006 * abs((after.h if after else 0.0) - h_end)
            before = weeks[weeks.index(at) - 1].t if at is not weeks[0] else None
            if before not in chosen:  # the entry from nothing
                cost_of[at.t] += sum((0.0015 if at.risk["adv"][name] >= 100e6 else 0.0030) * abs(size) for name, size in book.w.items())
                cost_of[at.t] += 0.0006 * abs(book.h)
        np.testing.assert_allclose(rows["trading"], list(cost_of.values()), atol=1e-12)
        np.testing.assert_allclose(rows["before"], list(net.values()), atol=1e-12)
        np.testing.assert_allclose(rows["net"], rows["before"] - rows["trading"], atol=1e-15)
        settled = rows["costs"] + rows["trading"]
        self.assertLess(settled.iloc[6], -0.0005)  # 5% of both weights, and of nobody else's in the other weeks
        self.assertAlmostEqual(settled.iloc[6], -0.05 * chosen[weeks[6].t].w[halted].abs().sum(), delta=1e-12)

    def test_a_liquid_name_that_left_the_list_pays_the_liquid_rate(self):
        """One hole in its last week takes a coin of $500M a day off the next list. What it costs to sell is set by its volume."""
        bars, weeks = small()
        one, two = weeks[9], weeks[10]
        book = ls2.chain(weeks, self.scores(bars, weeks))[one.t]
        name = book.longs[0]
        bars = edited(bars, volume_usd=lambda f: f.__setitem__(name, f[name].where(f[name].isna(), 5e8)))
        hole = lambda f: f.loc.__setitem__((two.t - 3 * DAY, name), np.nan)  # noqa: E731
        bars = edited(bars, close=hole, high=hole, low=hole, volume_usd=hole)
        weeks = [ls2.monday(bars, one.t), ls2.monday(bars, two.t)]
        self.assertNotIn(name, weeks[1].risk.index)
        after = ls2.choose(pd.Series(np.arange(len(weeks[1].names), dtype=float), index=weeks[1].names), weeks[1])
        for chosen in ({one.t: book, two.t: after}, {one.t: book}):  # sold into the next book, and at a final exit
            charged = []
            real = ls.trade_cost
            with mock.patch.object(ls, "trade_cost", lambda *a, **k: charged.append((a, real(*a, **k))) or charged[-1][1]):
                ls2.results(bars, weeks, chosen)
            (w_new, _, w_old, _, _), cost = charged[1]
            self.assertNotIn(name, w_new)
            self.assertAlmostEqual(cost[name] / abs(w_old[name]), 0.0015, delta=1e-15)

    def test_the_split_and_the_coins_add_up(self):
        bars, weeks = small()
        rows, coins = ls2.results(bars, weeks, ls2.chain(weeks, self.scores(bars, weeks)))
        np.testing.assert_allclose(rows[list(ls2.PARTS)].sum(axis=1), rows["net"], atol=1e-15)
        np.testing.assert_allclose(coins.sum(axis=1) + rows["hedge"], rows["net"], atol=1e-13)
        self.assertTrue((rows["trading"] > 0).all())

    def test_two_lives_of_one_symbol_are_one_coin(self):
        bars, weeks = small()
        book = ls2.chain(weeks, self.scores(bars, weeks))[weeks[0].t]
        one, two = book.longs[:2]
        names = {one: "ABCUSDT", two: "ABCUSDT__life2"}
        renamed = dataclasses.replace(bars, **{f: getattr(bars, f).rename(columns=names)
                                               for f in ("close", "high", "low", "volume_usd", "funding")})
        chosen = {weeks[0].t: ls2.Choice([names.get(n, n) for n in book.longs], book.shorts, book.w.rename(names), book.h)}
        before = ls2.results(bars, weeks, {weeks[0].t: book}).coins
        after = ls2.results(renamed, [ls2.monday(renamed, weeks[0].t)], chosen).coins
        self.assertNotIn("ABCUSDT__life2", after)
        self.assertAlmostEqual(after["ABCUSDT"].iloc[0], before[[one, two]].iloc[0].sum(), delta=1e-14)

    def test_the_capacity_formula_by_hand(self):
        index = pd.date_range("2026-01-01", "2026-06-01")
        moves = np.where(np.arange(len(index)) % 2, 0.04, -0.04)  # over 90 days: mean 0, standard deviation 0.04 * sqrt(90/89)
        close = pd.DataFrame({"AUSDT": 5 * np.cumprod(1 + moves), "BUSDT": 5 * np.cumprod(1 + moves)}, index=index)
        volume = pd.DataFrame({"AUSDT": 640e6, "BUSDT": 40e6}, index=index, dtype=float)
        bars = ls.Bars(close, close * 1.1, close * 0.9, volume, close * 0.0, close["AUSDT"], close["AUSDT"] * 0)
        got = ls2.impact(bars, index[-1], pd.Series({"AUSDT": 0.10, "BUSDT": 0.10}))
        sd = 400 * math.sqrt(90 / 89)
        # 8 * sqrt(10/640) = 1, so the least; 8 * sqrt(10/40) = 4
        for i, side in enumerate((0.25e6, 1e6, 5e6, 20e6)):
            self.assertAlmostEqual(got[i]["AUSDT"], 5 + 1 + 0.6 * sd * math.sqrt(0.1 * side / 640e6), delta=1e-9)
            self.assertAlmostEqual(got[i]["BUSDT"], 5 + 4 + 0.6 * sd * math.sqrt(0.1 * side / 40e6), delta=1e-9)
        self.assertEqual(ls2.impact(bars, index[-1], pd.Series({"AUSDT": 0.0}))[0]["AUSDT"], 0.0)

    def test_the_capacity_cost_of_a_week(self):
        bars, weeks = small()
        chosen = ls2.chain(weeks[:1], self.scores(bars, weeks))
        rows, _ = ls2.results(bars, weeks, chosen)
        book = chosen[weeks[0].t]
        out = ls.drifted(bars, weeks[0].t + 8 * DAY, weeks[0].t + DAY, book.w, book.h)
        want = sum((size.abs() * ls2.impact(bars, t, size.abs())[2]).sum() / 1e4 + 0.0006 * abs(h)
                   for t, size, h in ((weeks[0].t, book.w, book.h), (weeks[0].t + 7 * DAY, *out)))
        self.assertAlmostEqual(rows["size_2"].iloc[0], want, delta=1e-14)
        self.assertAlmostEqual(rows["turnover"].iloc[0], book.w.abs().sum() + out[0].abs().sum(), delta=1e-14)

    def test_fifths_of_the_ranking(self):
        bars, weeks = small()
        at = weeks[0]
        score = self.scores(bars, weeks)(at)
        names = score.sort_values().index
        close = bars.close.ffill()  # a coin that stopped counts to its last close
        moved = close.loc[at.t + 8 * DAY, names] / close.loc[at.t + DAY, names] - 1
        got = ls2.fifths(bars, at, score)
        self.assertEqual(len(got), 5)
        self.assertAlmostEqual(got[0], moved.iloc[:math.ceil(len(names) / 5)].mean(), delta=1e-12)
        self.assertAlmostEqual(got[4], moved.iloc[-(len(names) // 5):].mean(), delta=1e-12)


class Statistics(unittest.TestCase):
    def test_newey_west_by_hand(self):
        x = [1.0, 3.0, -2.0, 4.0, 0.0, 6.0, 2.0]  # mean 2
        off = [v - 2 for v in x]
        gamma = [sum(off[i] * off[i - lag] for i in range(lag, 7)) / 7 for lag in range(5)]
        var = gamma[0] + 2 * (0.8 * gamma[1] + 0.6 * gamma[2] + 0.4 * gamma[3] + 0.2 * gamma[4])
        self.assertAlmostEqual(float(ls2.nw_t(x)), 2 / math.sqrt(var / 7), delta=1e-12)
        both = ls2.nw_t(np.array([x, x[::-1]]))
        self.assertAlmostEqual(both[0], both[1], delta=1e-12)  # a series and its mirror have the same lags
        self.assertTrue(np.isnan(ls2.nw_t([1.0])) and np.isnan(ls2.nw_t([2.0, 2.0, 2.0])))

    def test_the_regression(self):
        rng = np.random.default_rng(5)
        btc, alts, noise = rng.normal(0, 0.05, 400), rng.normal(0, 0.04, 400), rng.normal(0, 0.01, 400)
        alpha, t, to_btc, to_alts = ls2.regress(0.002 + 0.3 * btc - 0.5 * alts + noise, btc, alts)
        self.assertAlmostEqual(alpha, 0.002, delta=0.002)
        self.assertAlmostEqual(to_btc, 0.3, delta=0.04)
        self.assertAlmostEqual(to_alts, -0.5, delta=0.05)
        # factors that say nothing, orthogonal to the result and to one another, leave the plain t
        n = 400
        wave = [np.cos(2 * np.pi * k * np.arange(n) / n) for k in (3, 5)]
        x = 0.001 + noise
        x = x - sum(w * (x @ w) / (w @ w) for w in wave)
        self.assertAlmostEqual(ls2.regress(x, *wave)[1], float(ls2.nw_t(x)), delta=0.02)
        self.assertAlmostEqual(ls2.regress(x, *wave)[0], x.mean(), delta=1e-12)

    def test_the_interval_is_a_circular_bootstrap_in_blocks_of_six(self):
        x = np.random.default_rng(1).normal(0.01, 0.1, 100)
        low, high = ls2.interval(x)
        self.assertEqual((low, high), ls2.interval(x))
        self.assertTrue(low < x.mean() < high)
        self.assertAlmostEqual((high - low) / 2 / 1.96, x.std() / 10, delta=0.2 * x.std() / 10)
        # with a period of six weeks every whole block has the same mean, so nothing is left to chance but the part block
        wave = np.tile([1.0, -1, 2, -2, 3, -3], 10)
        np.testing.assert_allclose(ls2.interval(wave), (0, 0), atol=1e-12)
        self.assertGreater(ls2.interval(np.arange(60.0))[1], 35)

    def test_the_largest_fall(self):
        self.assertAlmostEqual(ls2.drawdown([0.02, -0.01, -0.03, 0.05, -0.02]), 0.04, delta=1e-15)
        self.assertAlmostEqual(ls2.drawdown([-0.01, -0.02]), 0.03, delta=1e-15)  # the start counts as a peak
        self.assertEqual(ls2.drawdown([0.01, 0.02]), 0)

    def test_the_report(self):
        net = [0.04, -0.01, 0.02, -0.03, 0.01, 0.03, -0.02, 0.05, 0.0, 0.01]  # sums to 0.10
        index = pd.date_range("2024-06-03", periods=10, freq="7D")
        rows = pd.DataFrame({"net": net, "trading": 0.002, "turnover": 0.5}, index=index)
        rows["before"] = rows["net"] + 0.002
        for i, part in enumerate(ls2.PARTS):
            rows[part] = i / 1000
        for i in range(4):
            rows[f"size_{i}"] = 0.001 * (i + 1)
        rows["btc_week"], rows["alts_week"] = np.sin(range(10)), [5, 1, 2, 3, 4, 6, 7, 8, 9, 10]
        for i in range(1, 6):
            rows[f"fifth_{i}"] = i / 100
        coins = pd.DataFrame([[0.03, 0.03, 0.02, 0.01, 0.01, 0.005, -0.005]], columns=list("ABCDEFG"))
        got = ls2.report(rows, coins)
        self.assertEqual((got["weeks"], got["first_week"], got["last_week"]), (10, "2024-06-03", "2024-08-05"))
        sd = math.sqrt(sum((v - 0.01) ** 2 for v in net) / 9)
        for key, want in (("mean_pct", 1.0), ("sd_pct", sd * 100), ("sharpe", 0.01 / sd * math.sqrt(52)), ("worst_week_pct", -3.0),
                          ("best_week_pct", 5.0), ("drawdown_pct", 3.0), ("trading_cost_pct", 0.2), ("turnover_pct", 50.0),
                          ("best_fifth_of_alt_weeks_pct", 0.5), ("worst_fifth_of_alt_weeks_pct", 0.5),
                          ("top_five_coins_share", 1.0), ("top_five_weeks_share", 1.5)):
            self.assertAlmostEqual(got[key], want, delta=1e-9, msg=key)
        self.assertAlmostEqual(got["costs_doubled"]["mean_pct"], 0.8, delta=1e-9)
        self.assertAlmostEqual(got["capacity"][3]["mean_pct"], (0.012 - 0.004) * 100, delta=1e-9)
        self.assertEqual([round(v, 9) for v in got["fifths_pct"]], [1, 2, 3, 4, 5])
        self.assertIsNone(ls2.report(rows.assign(net=-rows["net"]), coins)["top_five_weeks_share"])
        self.assertEqual([(name, int(mask.sum())) for name, mask in ls2.spans(rows)],
                         [("all", 10), ("to Jun 2024", 4), ("Jul 2024 to Dec 2025", 6), ("2024", 10)])


class Verdict(unittest.TestCase):
    """§10 on constructed series: 310 Mondays, of which 183 are early, 78 middle and 49 in 2026."""

    def setUp(self):
        rng = np.random.default_rng(11)
        self.index = pd.DatetimeIndex(ls2.mondays())
        self.noise = pd.Series(rng.permutation(np.tile([1.0, -1.0], 155)), index=self.index)
        self.btc, self.alts = (pd.Series(rng.normal(0, 0.05, 310), index=self.index) for _ in range(2))
        self.recent, self.last = self.index >= "2024-07-01", self.index >= "2026-01-01"
        for mask in (~self.recent, self.recent & ~self.last, self.last):  # no drift of its own in any period
            self.noise[mask] -= self.noise[mask].mean()

    def judge(self, early, middle, last, noise=0.02, coins=None, net=None):
        if net is None:
            net = noise * self.noise + np.select([self.last, self.recent], [last, middle], early)
        coins = pd.Series(net.sum() / 100, index=range(100)) if coins is None else coins
        verdict, conditions = ls2.judge(net, self.btc, self.alts, coins)
        self.assertEqual(len(conditions), 5)
        return verdict, [one["ok"] for one in conditions]

    def test_pass(self):
        self.assertEqual(self.judge(0.01, 0.01, 0.01), ("PASS", [True] * 5))

    def test_the_first_condition_alone(self):
        self.assertEqual(self.judge(0.0005, 0.0065, 0.0065), ("NOT PROVEN", [False, True, True, True, True]))

    def test_the_second_condition_alone(self):
        self.assertEqual(self.judge(0.01, 0.001, 0.001), ("NOT PROVEN", [True, False, True, True, True]))

    def test_the_third_condition_alone(self):
        self.assertEqual(self.judge(0.01, 0.012, -0.001), ("NOT PROVEN", [True, True, False, True, True]))

    def test_the_fourth_condition_alone(self):
        """One coin made more than everything; and, apart, the three best weeks did."""
        coins = pd.Series([3.2, -0.2], index=["A", "B"])
        self.assertEqual(self.judge(0.01, 0.01, 0.01, coins=coins), ("NOT PROVEN", [True, True, True, False, True]))
        coins = pd.Series([3.0, 0.1], index=["A", "B"])
        self.assertEqual(self.judge(0.01, 0.01, 0.01, coins=coins)[0], "PASS")
        net = pd.Series(-0.0001, index=self.index)
        net.iloc[[50, 200, 300]] = 0.5
        verdict, ok = self.judge(0, 0, 0, net=net)
        self.assertEqual((verdict, ok[3]), ("NOT PROVEN", False))
        net.iloc[10] = 0.5  # a fourth such week
        self.assertTrue(self.judge(0, 0, 0, net=net)[1][3])

    def test_the_fifth_condition_alone(self):
        self.alts += 0.02
        net = 0.5 * self.alts + 0.005 * self.noise
        self.assertEqual(self.judge(0, 0, 0, net=net), ("NOT PROVEN", [True, True, True, True, False]))

    def test_fail_is_a_mean_at_or_below_zero_over_all_weeks_or_the_recent_ones(self):
        self.assertEqual(self.judge(-0.01, 0.002, 0.002)[0], "FAIL")
        self.assertEqual(self.judge(0.02, -0.001, -0.001)[0], "FAIL")
        zero = pd.Series(0.0, index=self.index)
        self.assertEqual(self.judge(0, 0, 0, net=zero)[0], "FAIL")
        self.assertEqual(self.judge(0.001, 0.0001, 0.0001)[0], "NOT PROVEN")

    def test_the_bars_are_inclusive(self):
        """A t of exactly 3.6 clears the first condition, and a hair under does not."""
        for t, ok in ((3.6, True), (3.5999999, False)):
            with mock.patch.object(ls2, "nw_t", side_effect=lambda x, t=t: t):
                self.assertEqual(self.judge(0.01, 0.01, 0.01)[1][0], ok)

    def test_a_figure_is_shown_on_the_side_of_the_bar_it_is_on(self):
        for value, text in ((3.597, "3.597"), (3.6, "3.60"), (3.59, "3.59"), (3.604, "3.60"), (-3.6, "-3.60"),
                            (3.5999996, "3.5999996"), (float("nan"), "nan")):
            self.assertEqual(ls2.t_text(value, 3.6), text)
        with mock.patch.object(ls2, "nw_t", side_effect=lambda x: 3.597):
            net = 0.01 + 0.02 * self.noise
            verdict, conditions = ls2.judge(net, self.btc, self.alts, pd.Series([net.sum() - 1e-9]))
        self.assertEqual((verdict, conditions[0]), ("NOT PROVEN", {
            "text": "t after costs of at least 3.6 over all weeks: 3.597", "ok": False}))
        self.assertRegex(conditions[3]["text"], r"without the best coin: \+0\.0000000003%$")  # above zero, and it passes
        self.assertTrue(conditions[3]["ok"])

    def test_the_page_shows_it_there_too(self):
        one = {"mean_pct": 0.00002, "t": 3.59996, "ci_pct": [0, 0], "sharpe": 1, "sd_pct": 1, "worst_week_pct": 1,
               "trading_cost_pct": 1, "split_pct": {}, "fifths_pct": []}
        got = run.page_book("three", {"verdict": "NOT PROVEN", "conditions": [], "spans": {"all": one}})
        self.assertEqual((got["t"], got["mean_pct"]), (3.59996, 0.00002))
        one.update(mean_pct=0.91234, t=4.40017)
        got = run.page_book("three", {"verdict": "PASS", "conditions": [], "spans": {"all": one}})
        self.assertEqual((got["t"], got["mean_pct"]), (4.4, 0.9123))

    def test_the_book_the_desk_takes(self):
        order = [("three", "PASS"), ("funding", "PASS"), ("three", "NOT PROVEN"), ("funding", "NOT PROVEN")]
        for three, funding in itertools.product(("PASS", "NOT PROVEN", "FAIL"), repeat=2):
            got = {"three": three, "funding": funding}
            want = next((book for book, verdict in order if got[book] == verdict), None)
            self.assertEqual(ls2.desk_book(got), want, got)
        self.assertEqual(ls2.desk_book({"three": "FAIL", "funding": "FAIL"}), None)
        self.assertEqual(ls2.desk_book({"three": "NOT PROVEN", "funding": "PASS"}), "funding")


def early(bars, t, w, h, beta, charges=True):
    """ls_core.week with the entry at the signal close: the bug G3 is there for."""
    row = (pd.Timestamp(t) - bars.close.index[0]).days
    got = ls._days(bars, row, row + 1, row + 8, w, h, beta, charges)
    return {part: pd.Series(values.sum(axis=0), index=[*w.index, ls.BTC]) for part, values in got.items()}


class Gates(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bars = synthetic(70, 110, seed=1)
        cls.weeks = weeks_of(cls.bars, 110)

    def data(self, bars=None, weeks=None, closes=None, need=100, **kw):
        with mock.patch.object(ls2, "MIN_WEEKS", need):
            return ls2.gate_data(bars or self.bars, weeks or self.weeks, closes or november(self.bars), **kw)

    def test_all_four_pass_on_a_market_without_a_fault(self):
        with mock.patch.object(ls2, "MIN_WEEKS", 100), mock.patch.object(ls2, "RUNS", 300):
            got = ls2.gates(self.bars, self.weeks, november(self.bars))
        self.assertEqual([(one["name"], one["ok"]) for one in got],
                         [("Data", True), ("Look-ahead", True), ("Placebo", True), ("Planted edge", True)], got)
        self.assertAlmostEqual(got[3]["figures"]["held_points"], 2, delta=0.03)
        json.dumps(got, allow_nan=False)

    def test_a_signal_that_reads_tuesday_fails_the_look_ahead_gate(self):
        real = ls2.signals

        def leaky(bars, at):
            out = real(bars, at)
            out["FUNDING"] = -bars.funding.loc[at.t - 5 * DAY:at.t + DAY, at.names].mean()
            return out
        with mock.patch.object(ls2, "signals", leaky):
            got = ls2.gate_lookahead(self.bars, self.weeks)
        self.assertFalse(got["ok"])
        self.assertTrue(any("signals" in one for one in got["figures"]["changed"]))
        self.assertTrue(ls2.gate_lookahead(self.bars, self.weeks)["ok"])

    def test_a_list_or_a_risk_estimate_that_reads_tuesday_fails_it_too(self):
        for name, what in (("eligible", "eligibility"), ("risk", "risk")):
            real = getattr(ls, name)
            with mock.patch.object(ls, name, lambda bars, t, real=real: real(bars, t + DAY)):
                got = ls2.gate_lookahead(self.bars, self.weeks, count=3)
            self.assertFalse(got["ok"])
            self.assertTrue(any(what in one for one in got["figures"]["changed"]), got)

    def test_weights_or_a_band_that_read_tuesday_fail_it_too(self):
        real = ls2.choose

        def leaky(score, at, held=ls2.NOBODY):
            got = real(score, at, held)
            return got._replace(w=got.w * (1 + 1e-6 * self.seen.close.loc[at.t + DAY].isna().sum()))
        scrambled, self.seen = ls2._scrambled, self.bars

        def remember(*args):
            self.seen = scrambled(*args)
            return self.seen
        decided = ls2._decided

        def decide(bars, t):
            self.seen = bars
            return decided(bars, t)
        with mock.patch.object(ls2, "choose", leaky), mock.patch.object(ls2, "_decided", decide):
            got = ls2.gate_lookahead(self.bars, self.weeks, count=2)
        self.assertFalse(got["ok"])
        self.assertTrue(all("weights" in one for one in got["figures"]["changed"]), got)

    def test_everything_after_the_monday_is_replaced_and_nothing_before_it(self):
        t = self.weeks[50].t
        got = ls2._scrambled(self.bars, t, np.random.default_rng(0))
        for name in ("close", "high", "low", "volume_usd", "funding", "btc_close", "btc_funding"):
            old, new = getattr(self.bars, name), getattr(got, name)
            (pd.testing.assert_frame_equal if old.ndim == 2 else pd.testing.assert_series_equal)(old[:t], new[:t])
            self.assertFalse((old[t + DAY:] == new[t + DAY:]).to_numpy().any())
            self.assertTrue(new[t + DAY:].notna().to_numpy().any() and new[t + DAY:].isna().to_numpy().any())

    def test_entry_at_the_signal_close_fails_the_planted_gate(self):
        with mock.patch.object(ls, "week", early):
            got = ls2.gate_planted(self.bars, self.weeks)
        self.assertFalse(got["ok"])
        self.assertAlmostEqual(got["figures"]["before_points"], 2, delta=0.1)

    def test_an_exit_a_day_late_fails_it_too(self):
        real = ls._days
        late = functools.partial(lambda bars, t, w, h, beta, charges=True: {
            part: pd.Series(values.sum(axis=0), index=[*w.index, ls.BTC]) for part, values in real(
                bars, (t - bars.close.index[0]).days + 1, (t - bars.close.index[0]).days + 2,
                min((t - bars.close.index[0]).days + 9, len(bars.close) - 1), w, h, beta, charges).items()})
        with mock.patch.object(ls, "week", late):
            got = ls2.gate_planted(self.bars, self.weeks[:-1])
        self.assertFalse(got["ok"])
        self.assertGreater(abs(got["figures"]["after_points"]), 1.5)

    @staticmethod
    def held(first, last):
        """ls_core.week for a book that is held from the close of t+first to the close of t+last."""
        def week(bars, t, w, h, beta, charges=True):
            row = (pd.Timestamp(t) - bars.close.index[0]).days
            got = ls._days(bars, row + first, row + first + 1, row + last, w, h, beta, charges)
            return {part: pd.Series(values.sum(axis=0), index=[*w.index, ls.BTC]) for part, values in got.items()}
        return week

    def test_a_week_that_is_short_at_either_end_fails_it(self):
        """An exit a day early or a day after the entry, and an entry a day late: each lacks the planted return of its days."""
        for (first, last), points in (((1, 7), 2 * 6 / 7), ((1, 2), 2 / 7), ((2, 8), 2 * 6 / 7), ((1, 8), 2)):
            with mock.patch.object(ls, "week", self.held(first, last)):
                got = ls2.gate_planted(self.bars, self.weeks)
            self.assertEqual(got["ok"], points == 2, (first, last))
            self.assertAlmostEqual(got["figures"]["held_points"], points, delta=0.05)

    def test_planting_spreads_the_point_over_the_days_of_the_names_it_is_for(self):
        at = self.weeks[40]
        book = ls2.choose(pd.Series(np.arange(len(at.names), dtype=float), index=at.names), at)
        for start, stop in ((1, 8), (0, 1), (8, 9)):
            got = ls2.planted(self.bars, {at.t: book}, start, stop)
            old, new = (one.close.ffill().pct_change(fill_method=None).fillna(0) for one in (self.bars, got))
            row = (at.t - old.index[0]).days
            self.assertEqual(np.flatnonzero((abs(new - old) > 1e-9).any(axis=1)).tolist(), [*range(row + start + 1, row + stop + 1)])
            self.assertEqual({*old.columns[(abs(new - old) > 1e-9).any()]}, {*book.w.index})
            first = at.t + start * DAY
            for n in range(1, stop - start + 1):  # after n of the days, n parts of the point
                day = first + n * DAY
                more = got.close.loc[day] / got.close.loc[first] - self.bars.close.loc[day] / self.bars.close.loc[first]
                np.testing.assert_allclose(more[book.longs].dropna(), 0.01 * n / (stop - start), atol=1e-12)
                np.testing.assert_allclose(more[book.shorts].dropna(), -0.01 * n / (stop - start), atol=1e-12)

    def test_a_price_that_lost_nearly_all_stays_above_zero(self):
        at = self.weeks[40]
        book = ls2.choose(pd.Series(np.arange(len(at.names), dtype=float), index=at.names), at)
        crash = edited(self.bars, close=lambda f: f.loc.__setitem__((slice(at.t + 4 * DAY, None), book.shorts[0]),
                                                                    f.loc[at.t + 4 * DAY:, book.shorts[0]] * 1e-5))
        got = ls2.planted(crash, {at.t: book}, 1, 8).close[book.shorts[0]]
        self.assertTrue((got.dropna() > 0).all())

    def test_the_placebo_has_the_studys_own_accounts(self):
        """The first run goes both ways inside placebo(); here the others do, over a skipped Monday."""
        weeks = [dataclasses.replace(at, names=at.names[:39]) if i == 5 else at for i, at in enumerate(self.weeks[:12])]
        made = []
        real = ls2.choose

        def keep(score, at, held=ls2.NOBODY):
            made.append((at.t, real(score, at, held)))
            return made[-1][1]
        with mock.patch.object(ls2, "choose", keep):
            before, after = ls2.placebo(self.bars, weeks, 4)
        self.assertEqual(before.shape, (4, 11))
        for number in (1, 3):
            chosen = dict(made[week * 4 + number] for week in range(11))
            rows = ls2.results(self.bars, weeks, chosen, charges=False).rows
            np.testing.assert_allclose(before[number], rows["before"], atol=1e-12)
            np.testing.assert_allclose(after[number], rows["net"], atol=1e-12)

    def test_the_placebo_stops_when_the_two_ways_differ(self):
        real = ls2.results
        with mock.patch.object(ls2, "results", lambda *a, **k: real(*a, **k)._replace(
                rows=real(*a, **k).rows.assign(before=lambda r: r["before"] + 1e-6))):
            with self.assertRaises(ArithmeticError):
                ls2.placebo(self.bars, self.weeks[:3], 2)

    def test_what_the_placebo_gate_refuses(self):
        rng = np.random.default_rng(0)
        fair = rng.normal(0, 0.03, (2000, 310))
        cases = ((fair, fair - 0.001, True), (fair + 0.0003, fair - 0.001, False),  # an average of 0.03% for random scores
                 (fair * 0.5 + rng.normal(0, 0.0025, (2000, 1)), fair - 0.001, False),  # too many large t
                 (np.tile(rng.permutation([0.03, -0.03] * 155), (2000, 1)) + fair / 1e6, fair - 0.001, False),  # too few
                 (fair, np.vstack([fair[:11] + 0.01, fair[11:] - 0.001]), False))  # 11 of 2,000 pass: over 0.5%
        for before, after, ok in cases:
            with mock.patch.object(ls2, "placebo", return_value=(before, after)):
                self.assertEqual(ls2.gate_placebo(None, None, 2000)["ok"], ok)

    def test_the_data_gate(self):
        bars, names = self.bars, self.weeks[-1].names
        self.assertTrue(self.data()["ok"], self.data()["detail"])

        def detail(want, **kw):
            got = self.data(**kw)
            self.assertFalse(got["ok"])
            self.assertRegex(got["detail"], want)
        detail("110 Mondays have 40 eligible names, 111 are needed", need=111)
        out = dataclasses.replace(bars, left_out={"OLDUSDT": "traded in data/panel_xs"})
        detail("1 contracts are missing and not named .*OLDUSDT", bars=out)
        detail("1 of 71 contracts are left out, over 1%", bars=out, left_out={"OLDUSDT": "looked at"})
        closes = november(bars)
        shared = sum(len(one) for one in closes.values())
        for days, ok in ((int(shared * 0.01), True), (int(shared * 0.01) + 1, False)):
            off, left = {}, days
            for name, one in closes.items():
                wrong = one.copy()
                wrong.iloc[:left] *= 1.0002
                left -= min(left, len(one))
                off[name] = wrong
            got = self.data(closes=off)
            self.assertEqual((got["ok"], got["figures"]["november"]), (ok, {"shared": shared, "apart": days}))
        detail("0 of 0 November closes", closes={"OTHERUSDT": closes[names[0]]})
        late = [at for at in self.weeks if at.t.year == 2026]
        fewer = [dataclasses.replace(at, names=at.names[:-4]) if at in late else at for at in self.weeks]
        detail("missing funding removes .* of the name-weeks of 2026, over 5%", weeks=fewer)
        self.assertLess(self.data(weeks=fewer)["figures"]["unfunded_share"]["2025"], 0.05)
        gap = edited(bars, btc_close=lambda one: one.__setitem__(pd.Timestamp("2026-03-04"), np.nan))
        detail("BTC has no close on 1 days, first 2026-03-04", bars=gap)

    def test_a_live_contract_that_reads_as_settled_fails_the_data_gate(self):
        name = self.weeks[-2].risk.index[0]
        cut = edited(self.bars, **{f: lambda one: one.loc.__setitem__((slice("2026-12-03", None), name), np.nan)
                                   for f in ("close", "high", "low", "volume_usd", "funding")})
        weeks = weeks_of(cut, 110)
        self.assertTrue(self.data(bars=cut, weeks=weeks)["ok"])  # a contract that died in December is a death like any other
        got = self.data(bars=cut, weeks=weeks, trading=[name])
        self.assertFalse(got["ok"])
        self.assertIn(name, got["detail"])
        self.assertFalse(self.data(bars=dataclasses.replace(cut, no_tail=[name]), weeks=weeks)["ok"])

    def test_the_other_gates_do_not_run_on_bad_data(self):
        with mock.patch.object(ls2, "placebo", side_effect=AssertionError):
            got = ls2.gates(self.bars, self.weeks[:20], november(self.bars))
        self.assertEqual([one["ok"] for one in got], [False, None, None, None])

    def test_a_name_that_hardly_moves_is_shown(self):
        name = self.weeks[0].names[0]
        pegged = 1 + 0.0002 * np.random.default_rng(0).standard_normal(len(self.bars.close))
        bars = edited(self.bars, close=lambda one: one.__setitem__(name, pegged))
        self.assertEqual(list(self.data(bars=bars, weeks=weeks_of(bars, 110)[:60], need=1)["figures"]["quiet"]), [name])


class Study(unittest.TestCase):
    def test_the_score_has_every_figure_for_every_span(self):
        bars, weeks = small()
        got = ls2.score(bars, weeks)
        self.assertEqual((set(got["books"]), set(got["singles"])), ({"three", "funding"}, {"calm", "age"}))
        for one in got["books"].values():
            self.assertEqual(list(one["spans"]), ["all", "2026"])
            self.assertEqual(len(one["weekly"]), 30)
            self.assertIn(one["verdict"], ("PASS", "NOT PROVEN", "FAIL"))
            for figures in one["spans"].values():
                self.assertEqual(len(figures["capacity"]), 4)
                np.testing.assert_allclose(sum(figures["split_pct"].values()), figures["mean_pct"], atol=1e-10)
        # the two books and the two singles are what chain and results give for their scores
        table = {at.t: ls2.scores(ls2.signals(bars, at), at) for at in weeks}
        rows, _ = ls2.results(bars, weeks, ls2.chain(weeks, lambda at: table[at.t]["age"]))
        self.assertAlmostEqual(got["singles"]["age"]["mean_pct"], rows["net"].mean() * 100, delta=1e-10)

    def test_an_edge_in_the_prices_is_found_and_goes_the_right_way(self):
        """Coins that pay high funding fall: the funding book, long the low and short the high, has to gain."""
        bars, weeks = small()
        lean = bars.funding.mean()
        rank = (lean.rank() - 0.5) / len(lean) - 0.5
        drift = np.exp(np.outer(np.arange(len(bars.close)), -0.004 * rank))
        tilted = dataclasses.replace(bars, close=bars.close * drift, high=bars.high * drift, low=bars.low * drift)
        base, got = ls2.score(bars, weeks)["books"]["funding"], None
        got = ls2.score(tilted, weeks_of(tilted, 30))["books"]["funding"]
        self.assertGreater(got["spans"]["all"]["mean_pct"], base["spans"]["all"]["mean_pct"] + 0.5)
        fifths = got["spans"]["all"]["fifths_pct"]
        self.assertGreater(fifths[4], fifths[0])


# ---------------------------------------------------------------- the runner
NOW = datetime(2026, 12, 20, 2, 10, tzinfo=timezone.utc)
SHAPE = {"schema", "as_of", "stage", "data", "gates", "weeks", "first_week", "last_week", "bar", "held_by_desk", "books", "singles"}
BOOK = {"id", "name", "verdict", "mean_pct", "ci_pct", "t", "sharpe", "sd_pct", "worst_week_pct", "cost_pct", "periods", "conditions",
        "split", "quintiles_pct"}


def git(root, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "init.defaultBranch=main", *args], cwd=root,
                          check=True, capture_output=True, text=True).stdout.strip()


class Runner(unittest.TestCase):
    """The stages in a small repository of their own, on synthetic bars in place of ls_core.load's."""

    WEEKS = 30

    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        for rel in run.CODE:
            os.makedirs(os.path.join(self.root, os.path.dirname(rel)), exist_ok=True)
            shutil.copy(os.path.join(REPO, rel), os.path.join(self.root, rel))
        git(self.root, "init", "-q")
        git(self.root, "add", ".")
        git(self.root, "commit", "-q", "-m", "start")
        self.store(done=3)
        self.bars, self.weeks = small()
        self.loaded = self.bars
        first = f"{self.weeks[0].t:%Y-%m-%d}"
        self.patch(ls, "load", side_effect=self.load)
        self.patch(ls2, "mondays", side_effect=lambda: list(pd.date_range(first, ls2.LAST, freq="7D")))
        for name, value in (("MIN_WEEKS", 20), ("LOOK_WEEKS", 3), ("DRAWS", 500)):  # a small study, for speed
            self.patch(ls2, name, value)
        self.gates_are = True
        self.patch(ls2, "gate_placebo", side_effect=lambda *a: ls2.gate("Placebo", self.gates_are, "random", {"runs": 1}))

    def patch(self, target, name, *args, **kw):
        patcher = mock.patch.object(target, name, *args, **kw)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def load(self, root, classes, today=None, history=True):
        self.assertTrue(history)
        if isinstance(self.loaded, Exception):
            raise self.loaded
        return self.loaded

    def store(self, done, total=3, complete_to=None):
        folder = os.path.join(self.root, "data", "panel_xs_long")
        os.makedirs(folder, exist_ok=True)
        names = ["BTCUSDT", "ETHUSDT", "C0000USDT"][:total]
        with open(os.path.join(folder, "census.json"), "w") as handle:
            json.dump({"symbols": {name: {} for name in names}}, handle)
        with open(os.path.join(folder, "meta.json"), "w") as handle:
            json.dump({"target": "2026-12-16", "done": dict.fromkeys(names[:done], "2026-12-16"),
                       "complete_to": complete_to or ("2026-12-16" if done == total else None)}, handle)
        with open(os.path.join(folder, "index.csv"), "w") as handle:
            handle.write("id,symbol,state,last_day\nC0000USDT,C0000USDT,ok,2026-12-16\n")
        panel = os.path.join(self.root, "data", "panel_xs")
        os.makedirs(panel, exist_ok=True)
        bars, _ = small()
        for name in list(bars.close.columns[:5]):
            pd.DataFrame({"date": bars.close.index.strftime("%Y-%m-%d"), "close": bars.close[name].to_numpy()}).to_csv(
                os.path.join(panel, f"binance_{name}.csv"), index=False)

    def write(self, name, payload, **kw):
        return results_io.write_result(name, payload, root=self.root, argv0=os.path.join(self.root, "scripts", "ls2_run.py"), **kw)

    def appended(self, day, done=True):
        """panel_append's state: which day it is at, and whether it is through with it."""
        os.makedirs(os.path.join(self.root, "ops"), exist_ok=True)
        with open(os.path.join(self.root, "ops", "panel_append_state.json"), "w") as handle:
            json.dump({"day": day, "done": done, "tries": {}, "gaps": []}, handle)

    def go(self, stage="auto", now=NOW, write=None, done=True):
        """A run at that time, with the bars of the day before appended, or still being appended when not done."""
        self.appended(f"{now - DAY:%Y-%m-%d}", done)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = run.main(["--stage", stage], root=self.root, now=now, write=write or self.write)
        return code, out.getvalue()

    def key(self):
        def strict(value):
            raise AssertionError(f"{value} in the key")
        with open(os.path.join(self.root, run.KEY), encoding="utf-8") as handle:
            got = json.load(handle, parse_constant=strict)
        self.assertEqual(set(got), SHAPE)
        self.assertEqual(set(got["data"]), {"done", "total"})
        for one in got["gates"]:
            self.assertEqual(set(one), {"name", "ok", "detail"})
        for one in got["books"]:
            self.assertEqual(set(one), BOOK)
            self.assertEqual(set(one["split"]), set(ls2.PARTS))
            self.assertEqual([set(p) for p in one["periods"]], [{"name", "weeks", "mean_pct", "t"}] * len(one["periods"]))
            self.assertEqual([set(c) for c in one["conditions"]], [{"text", "ok"}] * 5)
            self.assertEqual((len(one["ci_pct"]), len(one["quintiles_pct"])), (2, 5))
        self.assertEqual([set(one) for one in got["singles"]], [{"name", "mean_pct", "t"}] * len(got["singles"]))
        return got

    def results(self, name="*"):
        return run.records(self.root, name)

    def test_auto_walks_the_study_through_one_step_a_run(self):
        self.loaded = ck.BadStore(["the first round is not finished (1 of 3 contracts built)"])
        self.store(done=1)
        code, out = self.go()
        self.assertEqual((code, self.results()), (75, []))
        self.assertIn("the first round is not finished", out)
        key = self.key()
        self.assertEqual((key["stage"], key["data"], key["gates"], key["books"]), ("data", {"done": 1, "total": 3}, [], []))

        self.loaded = self.bars
        self.store(done=3)
        code, out = self.go()
        self.assertEqual(code, 0, out)
        self.assertEqual([os.path.basename(p) for p in self.results()], ["2026-12-20_ls2_gates.json"])
        self.assertEqual(results_io.verify_result(self.results()[0], root=self.root), [])
        key = self.key()
        self.assertEqual((key["stage"], [g["name"] for g in key["gates"]], [g["ok"] for g in key["gates"]]),
                         ("gates_passed", ["Data", "Look-ahead", "Placebo", "Planted edge"], [True] * 4))
        self.assertEqual((key["weeks"], key["books"], key["held_by_desk"]), (None, [], None))

        code, out = self.go(now=datetime(2026, 12, 21, 2, 10, tzinfo=timezone.utc))
        self.assertEqual(code, 0, out)
        path = self.results("score")[0]
        self.assertEqual((os.path.basename(path), results_io.verify_result(path, root=self.root)), ("2026-12-21_ls2_score.json", []))
        record, key = run.read_json(path), self.key()
        self.assertEqual((key["stage"], key["weeks"], key["first_week"], key["last_week"], key["as_of"]),
                         ("scored", 30, "2026-05-18", "2026-12-07", "2026-12-21"))
        self.assertEqual((key["books"], key["held_by_desk"]), (record["books"], record["held_by_desk"]))
        self.assertEqual([b["id"] for b in key["books"]], ["three", "funding"])
        self.assertEqual(record["held_by_desk"], ls2.desk_book({b["id"]: b["verdict"] for b in key["books"]}))
        self.assertEqual([one["name"] for one in key["singles"]], ["Low volatility", "Listing age"])
        self.assertEqual(len(record["weekly"]["three"]), 30)
        self.assertIn("t ", out)

        before = {p: read(p) for p in self.results()}
        code, out = self.go(now=datetime(2026, 12, 22, 2, 10, tzinfo=timezone.utc))
        self.assertEqual((code, {p: read(p) for p in self.results()}), (0, before))
        self.assertIn("nothing left to do", out)
        self.assertEqual(self.key()["stage"], "scored")
        self.assertEqual(self.go("gates")[0], 3)
        self.assertEqual(self.go("score")[0], 3)

    def test_the_bars_have_to_reach_the_last_exit(self):
        self.loaded = run.replace(self.bars, **{f: getattr(self.bars, f)[:"2026-12-14"] for f in (
            "close", "high", "low", "volume_usd", "funding", "btc_close", "btc_funding")})
        code, out = self.go()
        self.assertEqual((code, self.results()), (75, []))
        self.assertIn("the bars end on 2026-12-14", out)

    def test_a_full_store_that_is_refused_shows_on_the_page(self):
        self.loaded = ck.BadStore(["XYZUSDT: refused by the puller: closes differ"])
        self.assertEqual(self.go()[0], 75)
        key = self.key()
        self.assertEqual((key["stage"], key["gates"][0]["name"], key["gates"][0]["ok"]), ("data", "Data", False))
        self.assertIn("XYZUSDT", key["gates"][0]["detail"])
        shutil.rmtree(os.path.join(self.root, "data"))
        self.go()
        self.assertEqual(self.key()["data"], {"done": None, "total": None})

    def test_failed_gates_stop_the_study_until_something_changes(self):
        self.gates_are = False
        code, out = self.go()
        self.assertEqual(code, 1)
        self.assertIn("FAIL Placebo", out)
        self.assertEqual(self.key()["stage"], "gates_failed")
        first = read(self.results()[0])
        self.assertEqual(self.go()[0], 1)  # the next night: the same answer, without a run
        self.assertEqual(read(self.results()[0]), first)
        code, out = self.go("score")
        self.assertEqual((code, self.results("score")), (3, []))
        self.assertIn("did not pass", out)
        # the cause is fixed on the same day: both runs are kept
        self.gates_are = True
        with open(os.path.join(self.root, run.CLASSES), "a") as handle:
            handle.write("\n")
        code, out = self.go()
        self.assertEqual((code, read(self.results()[0])), (3, first))
        self.assertIn(f"not as committed: {run.CLASSES}", out)
        git(self.root, "commit", "-q", "-a", "-m", "the cause")
        self.assertEqual(self.go()[0], 0)
        record = run.read_json(self.results()[0])
        self.assertEqual((record["passed"], [one["passed"] for one in record["earlier"]]), (True, [False]))
        self.assertEqual(record["earlier"][0], json.loads(first))
        self.go("gates")
        record = run.read_json(self.results()[0])
        self.assertEqual([one["passed"] for one in record["earlier"]], [False, True])
        self.assertEqual(results_io.verify_result(self.results()[0], root=self.root), [])

    def test_score_refuses_without_a_gates_record_or_with_an_edited_one(self):
        code, out = self.go("score")
        self.assertEqual(code, 3)
        self.assertIn("no gates record", out)
        self.gates_are = False
        self.go("gates")
        record = run.read_json(self.results()[0])
        record["passed"] = True
        with open(self.results()[0], "w") as handle:
            json.dump(record, handle)
        code, out = self.go("score")
        self.assertEqual((code, self.results("score")), (3, []))
        self.assertIn("payload edited", out)
        self.assertEqual(self.key()["stage"], "data")  # an edited record is no record on the page

    def test_score_refuses_after_any_change_of_code(self):
        self.go("gates")
        for rel in run.CODE:
            path = os.path.join(self.root, rel)
            kept = read(path)
            with open(path, "ab") as handle:
                handle.write(b"\n")
            code, out = self.go("score")
            self.assertEqual((code, self.results("score")), (3, []), rel)
            self.assertIn(rel, out)
            with open(path, "wb") as handle:
                handle.write(kept)
        self.assertEqual(self.go("score")[0], 0)

    def test_score_refuses_after_any_change_of_a_value(self):
        self.go("gates")
        name = self.weeks[0].names[0]
        for frame, day in (("close", "2026-06-01"), ("funding", "2026-11-30"), ("volume_usd", "2026-12-15")):
            self.loaded = edited(self.bars, **{frame: lambda f: f.loc.__setitem__((day, name), f.loc[day, name] * (1 + 1e-12))})
            code, out = self.go("score")
            self.assertEqual((code, self.results("score")), (3, []), (frame, day))
            self.assertIn("the data", out)
        self.loaded = edited(self.bars, btc_funding=lambda f: f.__setitem__(pd.Timestamp("2026-06-01"), np.nan))
        self.assertEqual(self.go("score")[0], 3)
        # auto runs the gates again instead
        self.assertEqual(self.go()[0], 0)
        self.assertEqual((len(self.results("gates")), self.results("score")), (1, []))
        self.assertEqual(self.go()[0], 0)
        self.assertEqual(len(self.results("score")), 1)

    def test_days_after_the_last_exit_and_coins_listed_after_it_change_nothing(self):
        self.go("gates")
        later = pd.date_range(self.bars.close.index[0] - DAY, "2026-12-25")  # a calendar that starts earlier, too
        longer = {f: getattr(self.bars, f).reindex(later) for f in (
            "close", "high", "low", "volume_usd", "funding", "btc_close", "btc_funding")}
        for f in ("close", "high", "low", "volume_usd", "funding"):
            longer[f].loc["2026-12-16":] = 1.0
            longer[f]["NEWUSDT"] = np.where(later > "2026-12-18", 1.0, np.nan)
        longer["btc_close"]["2026-12-16":] = 1.0
        self.loaded = run.replace(self.bars, **longer)
        self.assertEqual(self.go("score")[0], 0)

    def test_score_refuses_when_any_score_record_exists(self):
        self.go("gates")
        path = os.path.join(self.root, "results", "2026-12-01_ls2_score.json")
        with open(path, "w") as handle:
            handle.write("{}")  # not even a verified one
        code, out = self.go("score")
        self.assertEqual((code, self.results("score")), (3, [path]))
        self.assertIn("2026-12-01_ls2_score.json", out)
        code, out = self.go()
        self.assertEqual((code, self.results("score")), (3, [path]))
        self.assertIn("does not verify: no provenance stamp", out)
        self.assertEqual(self.key()["stage"], "gates_passed")
        os.remove(path)
        self.assertEqual(self.go("score")[0], 0)
        self.assertEqual(self.go("score")[0], 3)

    def test_a_score_record_that_is_lost_stops_everything_until_it_is_back(self):
        """Otherwise the next night would score the study a second time."""
        self.go("gates")
        self.assertEqual(self.go("score")[0], 0)
        path = self.results("score")[0]
        kept = read(path)
        os.remove(path)
        with open(os.path.join(self.root, "ops", "results_ledger.jsonl"), "a") as handle:
            handle.write('{"path": "results/cut o\n[1]\n')  # a line a crash cut off, and one that is no record
        later = datetime(2026, 12, 23, 2, 10, tzinfo=timezone.utc)
        with mock.patch.object(ls2, "gates", side_effect=AssertionError), mock.patch.object(ls2, "score", side_effect=AssertionError):
            for stage in ("auto", "gates", "score", "week"):
                code, out = self.go(stage, now=later)
                self.assertEqual((code, self.results("score")), (3, []), stage)
                self.assertIn("results/2026-12-20_ls2_score.json was written", out)
                self.assertIn("put the file back", out)
        with open(path, "wb") as handle:
            handle.write(kept)
        self.assertEqual(self.go("auto", now=later)[0], 0)

    def test_a_record_whose_line_in_the_ledger_is_gone_says_which_line_that_was(self):
        """The process died between the two writes, or the ledger was lost. Nothing mends it by itself, and nothing is scored
        again; the line that is printed is the one that was there."""
        self.go("gates")
        self.go("score")
        ledger = os.path.join(self.root, "ops", "results_ledger.jsonl")
        with open(ledger) as handle:
            lines = handle.read().splitlines(True)
        with open(ledger, "w") as handle:
            handle.writelines(lines[:-1])
        for stage in ("auto", "week"):
            code, out = self.go(stage)
            self.assertEqual(code, 3)
            self.assertIn("does not verify: no matching line in ops/results_ledger.jsonl", out)
            self.assertTrue(out.endswith(f"this line belongs at the end of that file: {lines[-1]}"), out)
        self.assertEqual(self.go("score")[0], 3)
        with open(ledger, "a") as handle:
            handle.write(lines[-1])
        self.assertEqual(self.go()[0], 0)
        # with anything else wrong there is no such line
        record = run.read_json(self.results("score")[0])
        with open(self.results("score")[0], "w") as handle:
            json.dump({**record, "weeks": 31}, handle)
        code, out = self.go()
        self.assertEqual((code, "belongs at the end" in out, "payload edited" in out), (3, False, True))

    def test_a_gates_record_that_cannot_be_read_is_kept_as_it_is(self):
        self.go("gates")
        path = self.results("gates")[0]
        with open(path, "a") as handle:
            handle.write("x")
        text = read(path).decode()
        code, out = self.go("gates")
        self.assertEqual(code, 0)
        self.assertIn("NOTE 2026-12-20_ls2_gates.json could not be read", out)
        self.assertEqual(run.read_json(path)["earlier"], [{"unreadable": text}])
        self.go("gates")  # and it stays with the runs after it
        self.assertEqual([set(one) == {"unreadable"} for one in run.read_json(path)["earlier"]], [True, False])
        self.assertEqual(results_io.verify_result(path, root=self.root), [])

    def test_no_figure_before_the_record_and_a_crash_allows_a_rerun(self):
        self.go("gates")
        page = read(os.path.join(self.root, run.KEY))
        seen = {}

        def full_disk(name, payload, **kw):
            seen["printed"], seen["payload"] = sys.stdout.getvalue(), payload
            raise OSError("No space left on device")
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), self.assertRaises(OSError):
            run.main(["--stage", "score"], root=self.root, now=NOW, write=full_disk)
        self.assertEqual((seen["printed"], out.getvalue()), ("", ""))
        self.assertTrue(seen["payload"]["books"][0]["mean_pct"])
        self.assertEqual(self.results("score"), [])
        self.assertEqual(read(os.path.join(self.root, run.KEY)), page)

        def check(name, payload, **kw):
            self.assertEqual(sys.stdout.getvalue(), "")
            path = self.write(name, payload, **kw)
            self.assertEqual(sys.stdout.getvalue(), "")
            return path
        code, text = self.go("score", write=check)
        self.assertEqual((code, len(self.results("score"))), (0, 1))
        self.assertRegex(text, r"Three signals: (PASS|NOT PROVEN|FAIL), [+-]\d+\.\d\d% of a side a week")

    def test_a_crash_in_the_middle_of_the_score_leaves_nothing(self):
        self.go("gates")
        out = io.StringIO()
        with mock.patch.object(ls2, "judge", side_effect=MemoryError), contextlib.redirect_stdout(out):
            with self.assertRaises(MemoryError):
                run.main(["--stage", "score"], root=self.root, now=NOW, write=self.write)
        self.assertEqual((out.getvalue(), self.results("score")), ("", []))
        self.assertEqual(self.go("score")[0], 0)

    def test_code_that_changes_under_a_run_writes_nothing(self):
        real = ls2.gates

        def pulled(*args):
            with open(os.path.join(self.root, "regime_tester", "ls2.py"), "a") as handle:
                handle.write("\n")
            return real(*args)
        with mock.patch.object(ls2, "gates", pulled):
            code, out = self.go("gates")
        self.assertEqual((code, self.results()), (75, []))
        self.assertIn("changed during the run", out)

    def test_nothing_runs_on_files_that_are_not_the_committed_ones(self):
        with mock.patch.object(ls2, "gates", side_effect=AssertionError), mock.patch.object(ls2, "score", side_effect=AssertionError):
            git(self.root, "rm", "-q", "--cached", run.CLASSES)
            self.assertEqual(self.go("gates")[0], 3)
            git(self.root, "reset", "-q")
            shutil.rmtree(os.path.join(self.root, ".git"))
            self.assertEqual(self.go("gates")[0], 3)
        self.assertEqual(self.results(), [])

    def test_a_record_that_does_not_verify_is_said_at_once(self):
        def no_ledger(name, payload, **kw):
            path = self.write(name, payload, **kw)
            os.remove(os.path.join(self.root, "ops", "results_ledger.jsonl"))
            return path
        code, out = self.go("gates", write=no_ledger)
        self.assertEqual(code, 1)
        self.assertIn("does not verify: no matching line in ops/results_ledger.jsonl", out)
        self.assertEqual(self.key()["stage"], "data")

    def test_one_run_at_a_time(self):
        os.makedirs(os.path.join(self.root, "ops", "locks"))
        with open(os.path.join(self.root, run.LOCK), "a") as lock:
            run.fcntl.flock(lock, run.fcntl.LOCK_EX)
            code, out = self.go()
        self.assertEqual((code, self.results()), (75, []))
        self.assertIn("another run", out)

    # ------------------------------------------------------------ the weekly list
    def scored(self, three="NOT PROVEN", funding="FAIL", day="2026-12-11"):
        for old in self.results("score"):
            os.remove(old)
        verdicts = {"three": three, "funding": funding}
        self.write("ls2_score", {"verdicts": verdicts, "held_by_desk": ls2.desk_book(verdicts)}, inputs=["scripts/ls2_run.py"], date=day)

    def ledger(self):
        with open(os.path.join(self.root, run.LEDGER), newline="") as handle:
            return list(csv.DictReader(handle))

    def through(self, day):
        """What the box has on the morning after `day`."""
        return run.replace(self.bars, **{f: getattr(self.bars, f)[:day] for f in (
            "close", "high", "low", "volume_usd", "funding", "btc_close", "btc_funding")})

    def test_the_weekly_list_once_and_never_again(self):
        self.scored()
        one, two = self.weeks[-2].t, self.weeks[-1].t  # 30 November and 7 December
        self.loaded = self.through(one)
        code, out = self.go("week", now=datetime(2026, 12, 1, 5, 0, tzinfo=timezone.utc))
        self.assertEqual(code, 0, out)
        rows = self.ledger()
        score = ls2.scores(ls2.signals(self.bars, self.weeks[-2]), self.weeks[-2])["three"]
        longs, shorts = ls.pick(score, (), ())  # the first list starts with none
        self.assertEqual([r["symbol"] for r in rows if r["side"] == "long"], [n[:-4] for n in longs])
        self.assertEqual([r["symbol"] for r in rows if r["side"] == "short"], [n[:-4] for n in shorts])
        self.assertEqual([int(r["rank"]) for r in rows], [*range(1, len(longs) + 1)] * 2)
        self.assertEqual({(r["book"], r["week"], r["listed_at"]) for r in rows}, {("three", "2026-11-30", "2026-12-01")})
        self.assertAlmostEqual(float(rows[0]["score"]), score[longs[0]], delta=1e-6)

        text = read(os.path.join(self.root, run.LEDGER))
        self.loaded = edited(self.through(one), funding=lambda f: f.__imul__(-1))  # refilled rows may not change the list
        code, out = self.go("week", now=datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc))
        self.assertEqual((code, read(os.path.join(self.root, run.LEDGER))), (0, text))
        self.assertIn("since 2026-12-01", out)

        # a week later the file's own list is what is held, also where the week's scores would not have picked it
        self.loaded = self.through(two)
        score = ls2.scores(ls2.signals(self.bars, self.weeks[-1]), self.weeks[-1])["three"]
        want = ls.pick(score, longs, shorts)
        self.assertNotEqual(want, ls.pick(score, (), ()))
        self.assertEqual(self.go("week", now=datetime(2026, 12, 8, 0, 50, tzinfo=timezone.utc))[0], 0)
        new = read(os.path.join(self.root, run.LEDGER))
        self.assertTrue(new.startswith(text) and len(new) > len(text))
        rows = [r for r in self.ledger() if r["week"] == "2026-12-07"]
        self.assertEqual([r["symbol"] for r in rows], [n[:-4] for n in want[0] + want[1]])
        order = score.sort_index().sort_values(ascending=False, kind="stable").index.tolist()
        self.assertEqual([int(r["rank"]) for r in rows], [order.index(n) + 1 for n in want[0]] + [order[::-1].index(n) + 1 for n in want[1]])

    def test_only_the_book_the_desk_takes_is_listed(self):
        tuesday = datetime(2026, 12, 8, 5, 0, tzinfo=timezone.utc)
        self.loaded = self.through("2026-12-07")
        code, out = self.go("week", now=tuesday)
        self.assertEqual(code, 75)
        self.assertIn("no score record", out)
        self.scored("FAIL", "FAIL")
        code, out = self.go("week", now=tuesday)
        self.assertEqual(code, 0)
        self.assertIn("both books failed", out)
        self.assertFalse(os.path.exists(os.path.join(self.root, run.LEDGER)))
        self.scored("NOT PROVEN", "PASS")
        self.go("week", now=tuesday)
        score = ls2.scores(ls2.signals(self.bars, self.weeks[-1]), self.weeks[-1])["funding"]
        self.assertEqual([(r["book"], r["symbol"]) for r in self.ledger() if r["side"] == "long"],
                         [("funding", n[:-4]) for n in ls.pick(score, (), ())[0]])

    def test_an_edited_score_record_puts_nothing_on_the_desk(self):
        self.scored("FAIL", "FAIL")
        record = run.read_json(self.results("score")[0])
        record["verdicts"]["three"] = "PASS"
        with open(self.results("score")[0], "w") as handle:
            json.dump(record, handle)
        self.assertEqual(self.go("week", now=datetime(2026, 12, 8, 5, 0, tzinfo=timezone.utc))[0], 3)
        self.assertFalse(os.path.exists(os.path.join(self.root, run.LEDGER)))

    def test_a_list_is_written_on_its_tuesday_or_not_at_all(self):
        self.scored()
        for now in (datetime(2026, 12, 9, 0, 0, tzinfo=timezone.utc), datetime(2026, 12, 14, 23, 0, tzinfo=timezone.utc)):
            code, out = self.go("week", now=now)
            self.assertEqual(code, 75)
            self.assertIn("The next one is written on 2026-12-15".lower(), out.lower())
        self.assertFalse(os.path.exists(os.path.join(self.root, run.LEDGER)))

    def test_after_a_week_without_a_list_nothing_is_held(self):
        self.scored()
        old = self.weeks[-3]
        names = ls2.scores(ls2.signals(self.bars, old), old)["three"].index[:10]
        os.makedirs(os.path.join(self.root, "results"), exist_ok=True)
        with open(os.path.join(self.root, run.LEDGER), "w") as handle:
            handle.write("book,week,side,symbol,rank,score,listed_at\n")
            handle.writelines(f"three,{old.t:%Y-%m-%d},long,{n[:-4]},1,0.1,2026-11-24\n" for n in names)
        self.loaded = self.through("2026-12-07")
        self.assertEqual(self.go("week", now=datetime(2026, 12, 8, 5, 0, tzinfo=timezone.utc))[0], 0)
        score = ls2.scores(ls2.signals(self.bars, self.weeks[-1]), self.weeks[-1])["three"]
        self.assertEqual([r["symbol"] for r in self.ledger() if r["week"] == "2026-12-07" and r["side"] == "long"],
                         [n[:-4] for n in ls.pick(score, (), ())[0]])

    def test_the_list_waits_for_mondays_bars(self):
        self.scored()
        tuesday = datetime(2026, 12, 8, 1, 0, tzinfo=timezone.utc)
        self.loaded = self.through("2026-12-06")
        self.assertEqual(self.go("week", now=tuesday)[0], 75)
        half = self.bars.close.columns[:30]
        self.loaded = edited(self.through("2026-12-07"), close=lambda f: f.loc.__setitem__(("2026-12-07", half), np.nan))
        code, out = self.go("week", now=tuesday, done=False)
        self.assertEqual(code, 75)
        self.assertRegex(out, r"Monday's bar \(2026-12-07\) is not complete on file: \d+ contracts have it, and up to \d+ had one")
        # nor is it enough that all have it at 01:00, as far as anyone can tell, while the appending goes on
        self.loaded = self.through("2026-12-07")
        self.assertEqual(self.go("week", now=tuesday, done=False)[0], 75)
        self.assertFalse(os.path.exists(os.path.join(self.root, run.LEDGER)))
        self.assertEqual(self.go("week", now=tuesday)[0], 0)

    def test_the_append_is_done_while_the_bars_are_being_read(self):
        self.scored()
        names = self.weeks[-1].names[:5]
        self.loaded = edited(self.through("2026-12-07"), close=lambda f: f.loc.__setitem__((pd.Timestamp("2026-12-07"), names), np.nan))
        real = run.load

        def load(*a):
            self.appended("2026-12-07")
            return real(*a)
        with mock.patch.object(run, "load", load):
            self.assertEqual(self.go("week", now=datetime(2026, 12, 8, 1, 0, tzinfo=timezone.utc), done=False)[0], 75)

    def test_the_list_waits_for_a_panel_that_is_half_caught_up_after_an_outage(self):
        """Down from 3 to 8 December: half the names have all the days since and the others none. Sunday is no yardstick."""
        self.scored()
        rest = self.bars.close.columns[35:]
        gone = lambda f: f.loc.__setitem__((slice(pd.Timestamp("2026-12-03"), None), rest), np.nan)  # noqa: E731
        self.loaded = edited(self.through("2026-12-07"), **dict.fromkeys(("close", "high", "low", "volume_usd", "funding"), gone))
        for hour, done in ((7, False), (17, False)):
            self.assertEqual(self.go("week", now=datetime(2026, 12, 8, hour, 0, tzinfo=timezone.utc), done=done)[0], 75)
        # Monday's bar came for all, and the days between are still missing for half of them
        gone = lambda f: f.loc.__setitem__((slice(pd.Timestamp("2026-12-03"), pd.Timestamp("2026-12-06")), rest), np.nan)  # noqa: E731
        self.loaded = edited(self.through("2026-12-07"), **dict.fromkeys(("close", "high", "low", "volume_usd", "funding"), gone))
        code, out = self.go("week", now=datetime(2026, 12, 8, 17, 0, tzinfo=timezone.utc))
        self.assertEqual(code, 75)
        self.assertRegex(out, r"days are missing from the bars of \d+ of \d+ contracts")
        self.assertFalse(os.path.exists(os.path.join(self.root, run.LEDGER)))

    def test_the_list_waits_for_mondays_funding(self):
        """The bars are in at 00:50 and the funding comes an hour later. From 16:00 on the list is made without it."""
        self.scored()
        full, monday = self.through("2026-12-07"), pd.Timestamp("2026-12-07")
        unpaid = edited(full, funding=lambda f: f.loc.__setitem__(monday, np.nan))
        for loaded in (unpaid, edited(unpaid, funding=lambda f: f.loc.__setitem__((monday, f.columns[:30]), 1e-4))):
            self.loaded = loaded
            code, out = self.go("week", now=datetime(2026, 12, 8, 0, 50, tzinfo=timezone.utc))
            self.assertEqual(code, 75)
            self.assertRegex(out, r"only \d+ of \d+ tradeable names have their funding of 2026-12-07")
        # nor does it say that under 40 names are eligible when that is for want of the funding
        self.loaded = edited(unpaid, funding=lambda f: f.loc.__setitem__((monday - DAY, f.columns[:60]), np.nan))
        self.assertLess(len(ls.eligible(self.loaded, monday)), 40)
        self.assertEqual(self.go("week", now=datetime(2026, 12, 8, 0, 50, tzinfo=timezone.utc))[0], 75)
        self.assertFalse(os.path.exists(os.path.join(self.root, run.LEDGER)))
        self.loaded = full
        code, out = self.go("week", now=datetime(2026, 12, 8, 1, 50, tzinfo=timezone.utc))
        self.assertEqual((code, "although" in out), (0, False), out)
        score = ls2.scores(ls2.signals(self.bars, self.weeks[-1]), self.weeks[-1])["three"]
        self.assertEqual([r["symbol"] for r in self.ledger() if r["side"] == "long"], [n[:-4] for n in ls.pick(score, (), ())[0]])
        os.remove(os.path.join(self.root, run.LEDGER))
        self.loaded = unpaid
        self.assertEqual(self.go("week", now=datetime(2026, 12, 8, 15, 59, tzinfo=timezone.utc))[0], 75)
        code, out = self.go("week", now=datetime(2026, 12, 8, 16, 0, tzinfo=timezone.utc))
        self.assertEqual(code, 0, out)
        self.assertRegex(out, r"made after 16:00 UTC although only 0 of \d+ tradeable names have their funding of 2026-12-07")
        self.assertTrue(self.ledger())

    def test_a_name_that_never_has_funding_holds_nothing_up(self):
        self.scored()
        never = self.weeks[-1].names[:3]
        self.loaded = edited(self.through("2026-12-07"), funding=lambda f: f.__setitem__(never, np.nan))
        self.assertEqual(self.go("week", now=datetime(2026, 12, 8, 2, 0, tzinfo=timezone.utc))[0], 0)
        self.assertFalse({n[:-4] for n in never} & {r["symbol"] for r in self.ledger()})

    def test_a_monday_under_forty_names_has_no_list(self):
        self.scored()
        few = self.weeks[-1].names[:39]
        bars = self.through("2026-12-07")
        self.loaded = run.replace(bars, **{f: getattr(bars, f)[few] for f in ("close", "high", "low", "volume_usd", "funding")})
        code, out = self.go("week", now=datetime(2026, 12, 8, 5, 0, tzinfo=timezone.utc))
        self.assertEqual(code, 0)
        self.assertIn("39 eligible names", out)
        self.assertFalse(os.path.exists(os.path.join(self.root, run.LEDGER)))

    def test_another_file_in_the_ledgers_place_is_left_alone(self):
        self.scored()
        path = os.path.join(self.root, run.LEDGER)
        for text in ("week,side\n2026-12-01,long\n", "book,week,side,symbol,rank,score,listed_at\nthree,2026-11-30,lo"):
            with open(path, "w") as handle:
                handle.write(text)
            self.loaded = self.through("2026-12-07")
            self.assertEqual(self.go("week", now=datetime(2026, 12, 8, 5, 0, tzinfo=timezone.utc))[0], 3)
            self.assertEqual(read(path), text.encode())


class QuickBinance(FakeBinance):
    """FakeBinance with many names: a request for one contract's files looks at that contract only."""

    def keys(self, prefix):
        one = copy.copy(self)  # the puller asks from several threads
        one.archived = {symbol for symbol in self.archived if f"/{symbol}/" in prefix + "/"} or self.archived
        return FakeBinance.keys(one, prefix)


class OnDisk(unittest.TestCase):
    """The whole way, from files: a long store made by its own puller from a fake Binance, a data/panel_xs that goes on from
    it, ls_core.load, the gates, the score and a weekly list. The placebo is replaced and G3's tolerance is wider: both
    need more weeks than the six here."""

    WEEKS = 6

    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        for rel in run.CODE:
            os.makedirs(os.path.join(self.root, os.path.dirname(rel)), exist_ok=True)
            shutil.copy(os.path.join(REPO, rel), os.path.join(self.root, rel))
        git(self.root, "init", "-q")
        git(self.root, "add", ".")
        git(self.root, "commit", "-q", "-m", "start")
        store, nowhere = os.path.join(self.root, "data", "panel_xs_long"), os.path.join(self.root, "none")
        mondays = list(pd.date_range(end=ls2.LAST, periods=self.WEEKS, freq="7D"))
        for target, name, value in (
                (pl, "STORE", store), (ap, "PANEL", nowhere), (px, "KNOWN", nowhere), (ur, "MIN_TRADING", 2),
                (px, "LOCK", os.path.join(self.root, "px.lock")), (ck, "SENTINELS", {"C003USDT": ("2026-11-18", "2026-11-18")}),
                (ck, "STARTS", {}), (ls2, "mondays", lambda: mondays), (ls2, "MIN_WEEKS", self.WEEKS), (ls2, "LOOK_WEEKS", 2),
                (ls2, "DRAWS", 200), (ls2, "PLANT_TOL", 0.5),  # six weeks of random books overlap by more than 0.10
                (ls2, "gate_placebo", lambda *a: ls2.gate("Placebo", True, "left out here", {}))):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.net = net = QuickBinance(datetime(2026, 12, 17, 8, 45, tzinfo=timezone.utc))
        rng = np.random.default_rng(2)
        market = rng.normal(0, 0.02, 400)
        for number, symbol in enumerate(["BTCUSDT", "ETHUSDT", *(f"C{i:03d}USDT" for i in range(46))]):
            first = pd.Timestamp("2026-03-01") + (number // 5) * DAY  # no more than fifteen may start on one day
            last = "2026-11-18" if symbol == "C003USDT" else "2026-12-16"
            net.add(symbol, f"{first:%Y-%m-%d}", last, listed=last > "2026-12", drift=0.0)
            close = 10.0
            for i, day in enumerate(sorted(net.bars[symbol])):
                close = round(close * (1 + market[i + number // 5] + (rng.normal(0, 0.03) if number else 0)), 6)
                base = float(round(rng.uniform(5e6, 2e7)))
                net.bars[symbol][day] = (close, round(close * 1.02, 8), round(close * 0.98, 8), base, round(base * close, 2))
            net.prints[symbol] = {stamp: round(rng.normal(1e-4, 2e-4), 8) for stamp in net.prints[symbol]}
        got = px.run(getter=net.get, now=net.now)
        self.assertTrue(got["completed"], got)
        self.panel()

    def panel(self, more=()):
        """data/panel_xs as the daily puller leaves it, with `more` days after the fake exchange's last one."""
        folder = os.path.join(self.root, "data", "panel_xs")
        os.makedirs(folder, exist_ok=True)
        for symbol, bars in self.net.bars.items():
            paid = {}
            for stamp, rate in self.net.prints[symbol].items():
                day = datetime.fromtimestamp(stamp / 1000, timezone.utc).strftime("%Y-%m-%d")
                paid[day] = paid.get(day, 0) + rate
            rows = [{"date": day, "close": b[0], "high": b[1], "low": b[2], "volume_base": b[3], "volume_usd": b[4],
                     "funding_rate": paid[day], "oi_usd": 1.0} for day, b in sorted(bars.items())]
            if symbol != "C003USDT":
                rows += [{**rows[-1], "date": day} for day in more]
            pd.DataFrame(rows).to_csv(os.path.join(folder, f"binance_{symbol}.csv"), index=False)

    def go(self, stage, *day):
        os.makedirs(os.path.join(self.root, "ops"), exist_ok=True)
        with open(os.path.join(self.root, "ops", "panel_append_state.json"), "w") as handle:
            json.dump({"day": f"{datetime(*day) - DAY:%Y-%m-%d}", "done": True}, handle)

        def write(name, payload, **kw):
            return results_io.write_result(name, payload, root=self.root, argv0=os.path.join(self.root, "scripts", "ls2_run.py"), **kw)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = run.main(["--stage", stage], root=self.root, now=datetime(*day, 2, 10, tzinfo=timezone.utc), write=write)
        return code, out.getvalue()

    def test_gates_score_and_a_list(self):
        code, out = self.go("auto", 2026, 12, 17)
        self.assertEqual(code, 0, out)
        record = run.read_json(run.records(self.root, "gates")[0])
        self.assertEqual((record["passed"], record["weeks"], record["first_week"]), (True, self.WEEKS, "2026-11-02"), out)
        self.assertEqual({one["kind"] for one in record["provenance"]["inputs"] if "listings" not in one["path"]}, {"file", "dir"})
        self.assertEqual(record["gates"][0]["figures"]["november"]["apart"], 0)
        self.assertEqual(record["gates"][0]["figures"]["november"]["shared"], 46 * 30 + 18)  # BTC and 45 coins, and the dead one's 18
        self.panel(more=[f"2026-12-{day}" for day in range(17, 22)])
        code, out = self.go("auto", 2026, 12, 18)  # new days do not touch the study's values
        self.assertEqual((code, len(run.records(self.root, "score"))), (0, 1), out)
        # whatever the verdict of random prices, a list needs a book: this one is put there by hand, through the stamp
        os.remove(run.records(self.root, "score")[0])
        results_io.write_result("ls2_score", {"verdicts": {"three": "NOT PROVEN", "funding": "FAIL"}}, inputs=["data/panel_xs"],
                                date="2026-12-18", root=self.root, argv0=os.path.join(self.root, "scripts", "ls2_run.py"))
        code, out = self.go("week", 2026, 12, 22)
        self.assertEqual(code, 0, out)
        _, rows = run.read_ledger(os.path.join(self.root, run.LEDGER))
        self.assertEqual({(row["book"], row["week"], row["listed_at"]) for row in rows}, {("three", "2026-12-21", "2026-12-22")})
        self.assertEqual(collections.Counter(row["side"] for row in rows), {"long": 9, "short": 9})  # a fifth of 45 live coins
        with open(os.path.join(self.root, run.KEY)) as handle:
            self.assertEqual(json.load(handle)["data"], {"done": 48, "total": 48})


class TheScript(unittest.TestCase):
    def test_it_runs_as_a_script_and_waits_for_the_history(self):
        """From the shell, in a copy of the repository without the long store."""
        with tempfile.TemporaryDirectory() as tmp:
            for folder in ("regime_tester", "scripts", "research/outside"):
                shutil.copytree(os.path.join(REPO, folder), os.path.join(tmp, folder), ignore=shutil.ignore_patterns("__pycache__"))
            got = subprocess.run([sys.executable, "scripts/ls2_run.py"], cwd=tmp, capture_output=True, text=True)
            self.assertEqual(got.returncode, 75, got.stderr)
            self.assertRegex(got.stdout, r"^SUMMARY ls2 auto .* waiting: the first round is not finished")
            with open(os.path.join(tmp, run.KEY)) as handle:
                self.assertEqual(json.load(handle)["stage"], "data")

    def test_no_dollar_size_of_the_book(self):
        for rel in ("regime_tester/ls2.py", "scripts/ls2_run.py", run.CLASSES):
            with open(os.path.join(REPO, rel), encoding="utf-8") as handle:
                self.assertIsNone(re.search(r"(?i)\$?10 ?(m|million)[^ a-z/]*\b(?! / adv)", handle.read()), rel)


@unittest.skipUnless(os.environ.get("LS2_FULL"), "LS2_FULL=1 runs the gates on 310 weeks and 900 names, for minutes")
class FullSize(unittest.TestCase):
    def test_the_gates_finish_inside_the_schedulers_timeout(self):
        bars = synthetic(900, 310, dead=0.2)
        start, cpu = time.monotonic(), time.process_time()
        weeks = [ls2.monday(bars, t) for t in ls2.mondays()]
        got = ls2.gates(bars, weeks, november(bars))
        spent = time.monotonic() - start
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1e6 if sys.platform == "darwin" else 1e3)
        print(f"\ngates on {len(weeks)} weeks, {bars.close.shape[1]} names, {np.mean([len(at.names) for at in weeks]):.0f} eligible a "
              f"week: {spent:.0f} s, {time.process_time() - cpu:.0f} s of processor time, {peak:.0f} MB peak")
        for one in got:
            print(one["name"], one["ok"], one["detail"])
        self.assertTrue(all(one["ok"] for one in got))
        self.assertLess(spent, 2400)


if __name__ == "__main__":
    unittest.main()
