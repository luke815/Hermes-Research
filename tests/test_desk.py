"""The paper desk: regime_tester/desk.py and scripts/desk_run.py (research/outside/LS2_PREREG.md, part 2).

Synthetic bars only: no real price, no network. The runner is tested on files in a temporary root, with a clock.

    python tests/test_desk.py --fixtures     writes tests/fixtures/desk_key.json and ls2_key.json again
"""

import ast
import contextlib
import copy
import csv
import dataclasses
import fcntl
import functools
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import timedelta
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
for path in (REPO, os.path.join(REPO, "scripts"), HERE):
    sys.path.insert(0, path)

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

import desk_run as dr  # noqa: E402
from regime_tester import desk as dk  # noqa: E402
from regime_tester import ls_core as ls  # noqa: E402
from regime_tester import results_io  # noqa: E402
from regime_tester.panel_long import shift  # noqa: E402
from test_ls_core import bars, changed, walk  # noqa: E402

FIXTURES = os.path.join(HERE, "fixtures")
CONFIG = {"enabled": True, "epoch": 1, "first_rule": "ALT_LS", "side_pct": 10, "brake_pct": 10}
MONDAY = "2026-06-01"
PRICED = ("price_pct", "btc_pct", "group_pct", "pick_pct", "funding_pct", "missing_pct", "settled_pct")


def at(day, hours=8):
    """A clock time: that day, by default past the hours in which a late price is waited for."""
    return dk.midnight(day) + timedelta(hours=hours)


def missed(day):
    return "missed"


def a_list(longs, shorts, week, **more):
    return [{"week": week, "side": side, "symbol": name, "rs30": "0.5000" if side == "long" else "-0.5000",
             "listed_at": shift(week, 1), **more} for side, names in (("long", longs), ("short", shorts)) for name in names]


def target(got, week, longs, shorts, config=CONFIG, rule="ALT_LS", epoch=1, verdict=None, **kw):
    """Frozen targets as they come back from their file."""
    made = dk.freeze(got, week, rule, a_list(longs, shorts, week), config, epoch, at(shift(week, 1)), verdict, **kw)
    return dk.Targets(json.loads(json.dumps(made, allow_nan=False)))


def held(got, weeks, until, idle=missed, desk=None):
    """A desk that held the given weeks, booked through the day before `until`, whose bars the append is done with."""
    desk = desk or dk.Desk({t.week: t for t in weeks})
    waits = desk.advance(got, at(until), idle, shift(until, -1))
    assert waits is None, waits
    return desk


def flat(names, length, first, moves=None, adv=200e6, btc=None):
    """Bars in which nothing moves but what `moves` ({contract: {date: factor}}) says, so every result is plain. Highs and
    lows are off by one percent, so each day counts as traded; funding is 0 and on file."""
    index = pd.date_range(first, periods=length, freq="D")
    close = {c: np.cumprod([(moves or {}).get(c, {}).get(str(d.date()), 1.0) for d in index]) * 10.0 for c in names}
    return bars(close, np.full(length, 50000.0) if btc is None else btc, pd.Timestamp(first), volume=adv, funding=0.0,
                btc_funding=0.0)


def wiggle(got, until, seed=0):
    """flat() bars with small independent noise through `until`, so each name has an s of its own above 0."""
    rng, cut = np.random.default_rng(seed), pd.Timestamp(until)
    close = got.close.copy()
    on = close.index <= cut
    close.loc[on] = close.loc[on] * (1 + rng.normal(0, 0.001, (on.sum(), close.shape[1])))
    close.loc[cut] = got.close.loc[cut]
    return dataclasses.replace(got, close=close, high=close * 1.01, low=close * 0.99)


SIXTEEN = [f"N{i:02d}USDT" for i in range(16)]
LONGS, SHORTS = [c[:-4] for c in SIXTEEN[:8]], [c[:-4] for c in SIXTEEN[8:]]


class Rule(unittest.TestCase):
    """Section 15."""

    def test_all_nine_pairs_of_verdicts(self):
        P, N, F = "PASS", "NOT PROVEN", "FAIL"
        want = {(P, P): "LS2_THREE", (P, N): "LS2_THREE", (P, F): "LS2_THREE", (N, P): "LS2_FUNDING", (N, N): "LS2_THREE",
                (N, F): "LS2_THREE", (F, P): "LS2_FUNDING", (F, N): "LS2_FUNDING", (F, F): None}
        for (three, funding), rule in want.items():
            for first in ("ALT_LS", None):  # once there is a verdict, the first rule is over
                self.assertEqual(dk.choose_rule({"three": three, "funding": funding}, first), rule, (three, funding))

    def test_before_a_verdict_the_first_rule_holds(self):
        self.assertEqual(dk.choose_rule(None, "ALT_LS"), "ALT_LS")
        self.assertIsNone(dk.choose_rule(None, None))

    def test_the_verdicts_of_a_record(self):
        record = {"books": [{"id": "three", "verdict": "FAIL"}, {"id": "funding", "verdict": "PASS"}]}
        self.assertEqual(dk.verdicts(record), {"three": "FAIL", "funding": "PASS"})
        self.assertEqual(dk.verdicts({"books": {"three": {"verdict": "FAIL"}, "funding": {"verdict": "PASS"}}}),
                         dk.verdicts(record))
        for bad in ({}, {"books": []}, {"books": record["books"][:1]}, {"books": [{"id": "three"}, {"id": "funding"}]}):
            with self.assertRaises(ValueError):
                dk.verdicts(bad)

    def test_labels(self):
        self.assertEqual([dk.label("ALT_LS"), dk.label("ALT_LS", confirmed=True), dk.label(None)],
                         ["failed_history"] * 2 + [None])
        self.assertEqual([dk.label("LS2_THREE", v, c) for v, c in (("PASS", False), ("NOT PROVEN", False), ("PASS", True),
                                                                 ("NOT PROVEN", True))],
                         ["on_trial", "not_proven", "confirmed", "confirmed"])

    def test_the_config_in_the_repository(self):
        with open(os.path.join(REPO, "ops", "desk.json"), encoding="utf-8") as handle:
            self.assertEqual(dk.read_config(handle.read()), CONFIG)

    def test_a_config_that_cannot_be_used(self):
        dk.read_config(json.dumps({**CONFIG, "first_rule": None, "side_pct": 2.5, "brake_pct": 5}))
        for change in ({"enabled": 1}, {"epoch": 0}, {"epoch": True}, {"epoch": "1"}, {"first_rule": "LS2_THREE"},
                       {"side_pct": 0},
                       {"side_pct": 10.1}, {"side_pct": "10"}, {"brake_pct": 12}, {"brake_pct": None}, {"more": 1}):
            with self.assertRaises(dk.BadConfig, msg=change):
                dk.read_config(json.dumps({**CONFIG, **change}))
        for text in ("", "[]", "{", json.dumps({k: v for k, v in CONFIG.items() if k != "brake_pct"})):
            with self.assertRaises(dk.BadConfig):
                dk.read_config(text)


class Freeze(unittest.TestCase):
    """Monday's list to weights."""

    @classmethod
    def setUpClass(cls):
        cls.bars = walk(40, 220, pd.Timestamp(MONDAY), seed=2)

    def test_weights_are_the_cores_times_the_side(self):
        rng = np.random.default_rng(5)
        table = ls.risk(self.bars, MONDAY)
        for trial in range(30):
            k, m = rng.integers(1, 13, 2)
            names = rng.permutation(table.index)[:k + m].tolist()
            side = [10, 10.0, 2.5][trial % 3]
            got = target(self.bars, MONDAY, [c[:-4] for c in names[:k]], names[k:], {**CONFIG, "side_pct": side})
            want = ls.weights(names[:k], names[k:], ls.clip_s(table["s"]))
            pd.testing.assert_series_equal(got.w, want * side, check_exact=True)
            self.assertEqual(got.h, ls.hedge(want * side, table["beta"]))
            self.assertLessEqual(got.w.abs().max(), 0.125 * side)
            self.assertAlmostEqual(got.w.sum(), 0, delta=1e-12)
        self.assertEqual((list(got.beta.index), got.entry, got.exit), (list(table.index), "2026-06-02", "2026-06-09"))
        pd.testing.assert_series_equal(got.beta, table["beta"], check_names=False, check_exact=True)

    def test_rows_that_are_not_traded_each_with_its_reason(self):
        t = pd.Timestamp(MONDAY)
        row = lambda n: slice(t - pd.Timedelta(days=n), None)  # noqa: E731
        got = changed(self.bars, close=lambda f: f.loc.__setitem__((slice(None, t - pd.Timedelta(days=100)), "C002USDT"), np.nan),
                      volume_usd=lambda f: (f.loc.__setitem__((row(3), "C003USDT"), 0.0),
                                            f.loc.__setitem__((row(20), "C004USDT"), 1e6)))
        rows = a_list(["C000", "C001", "C002", "C003", "C000USDT"], ["C004", "C005", "C006", "XYZ", "C007"], MONDAY)
        rows[1]["listed_at"], rows[6]["listed_at"], rows[9]["listed_at"] = "2026-06-03", "2026-06-02T23:10:00Z", ""
        late = {(MONDAY, "short", "C006")}
        made = dk.freeze(got, MONDAY, "ALT_LS", rows, CONFIG, 1, at("2026-06-02"), late=late)
        self.assertEqual([p["symbol"] for p in made["positions"]], ["C000", "C005", "C007"])
        self.assertEqual({d["symbol"]: d["reason"] for d in made["dropped"]}, {
            "C001": "listed on Wed 3 Jun, after the entry day", "C002": "listed 99 days ago, and 120 are needed",
            "C003": "it did not trade on every day it has to have", "C000": "on the list twice",
            "C004": "its 30-day volume is below the floor", "C006": "added to the list after its entry close",
            "XYZ": "no Binance contract of it on file, or not a coin"})
        self.assertEqual(made["listed"], 10)

    def test_the_late_row_of_the_real_ledger_is_known(self):
        self.assertIn(("2026-12-14", "long", "RIVER"), dr.LATE)

    def test_one_side_without_a_name_is_an_empty_book(self):
        got = target(self.bars, MONDAY, ["C001", "C002"], ["XYZ"])
        self.assertEqual((len(got.w), got.h, len(got.got["dropped"])), (0, 0.0, 3))
        desk = held(self.bars, [got], "2026-06-10")  # and it is a counted week of nothing
        self.assertEqual(([r["index"] for r in desk.nav], desk.results(1)[0]["pct"]), ([100.0] * 8, 0.0))
        self.assertFalse(desk.problems())

    def test_reasons(self):
        close = self.bars.close
        order = (close.loc[MONDAY] / close.loc[shift(MONDAY, -30)]).sort_values(ascending=False).index.tolist()
        rows = a_list([order[0], order[1]], [order[-2], order[-1]], MONDAY)
        rows[2]["rs30"] = "-0.5377"
        made = dk.freeze(self.bars, MONDAY, "ALT_LS", rows, CONFIG, 1, at("2026-06-02"))
        self.assertEqual([p["reason"] for p in made["positions"]], [
            "Up 50% against BTC in 30 days, strongest of 40.", "Up 50% against BTC in 30 days, 2nd strongest of 40.",
            "Down 54% against BTC in 30 days, 2nd weakest of 40.", "Down 50% against BTC in 30 days, weakest of 40."])
        for rank, words in (("1", ("Highest", "Lowest")), ("3", ("3rd highest", "3rd lowest"))):  # each side from its own end
            for rule, by in (("LS2_FUNDING", "funding alone"), ("LS2_THREE", "three rankings averaged")):
                made = dk.freeze(self.bars, MONDAY, rule, a_list(order[:1], order[-1:], MONDAY, rank=rank), CONFIG, 1,
                                 at("2026-06-02"))
                self.assertEqual([p["reason"] for p in made["positions"]], [f"{word} by {by}." for word in words])
        for rule, field in (("ALT_LS", "rs30"), ("LS2_THREE", "rank")):  # a number that is missing costs the words, not the week
            made = dk.freeze(self.bars, MONDAY, rule, a_list(order[:1], order[-1:], MONDAY, **{field: ""}), CONFIG, 1,
                             at("2026-06-02"))
            self.assertEqual([p["reason"] for p in made["positions"]], ["On the list of Mon 1 Jun."] * 2)
        self.assertEqual([dk.ordinal(n) for n in (1, 2, 3, 4, 11, 12, 13, 21, 22, 101, 111)],
                         ["1st", "2nd", "3rd", "4th", "11th", "12th", "13th", "21st", "22nd", "101st", "111th"])

    def test_nothing_after_monday_matters(self):
        cut = (slice(pd.Timestamp("2026-06-02"), None), slice(None))
        wreck = lambda f: f.loc.__setitem__(cut if f.ndim == 2 else cut[0], 7.0)  # noqa: E731
        other = changed(self.bars, close=wreck, volume_usd=wreck, funding=wreck, btc_close=wreck)
        self.assertEqual(target(self.bars, MONDAY, ["C001", "C002"], ["C003", "C004"]).got,
                         target(other, MONDAY, ["C001", "C002"], ["C003", "C004"]).got)

    def test_a_name_without_a_bar_is_not_called_untraded(self):
        day = (pd.Timestamp("2026-05-30"), "C001USDT")
        hole = changed(self.bars, close=lambda f: f.loc.__setitem__(day, np.nan))
        quiet = changed(self.bars, volume_usd=lambda f: f.loc.__setitem__(day, 0.0))
        for got, want in ((hole, "its daily bar of 2026-05-30 is not on file"),
                          (quiet, "it did not trade on every day it has to have")):
            self.assertEqual(target(got, MONDAY, ["C001", "C002"], ["C003"]).got["dropped"],
                             [{"symbol": "C001", "side": "long", "reason": want}])

    def test_coins_that_only_missing_bars_keep_out(self):
        """The hole of 2026-11-29..12-05: seven days without a bar start a name's life anew, and §4 then calls it too young."""
        frames = ("close", "high", "low", "volume_usd", "funding")

        def without(got, names, first, last):
            days = slice(pd.Timestamp(first), pd.Timestamp(last))
            return changed(got, **dict.fromkeys(frames, lambda f: f.loc.__setitem__((days, names), np.nan)))

        def through_files(got):  # load() numbers the lives, as on the box
            box = Box(got)
            self.addCleanup(shutil.rmtree, box.root)
            return ls.load(box.root, {"exclude": {"BTC": "the hedge", "ETH": "a benchmark"}}, history=False, today="2026-06-02")
        everyone = len(ls.tradeable(self.bars, MONDAY))
        week = through_files(without(self.bars, ["C001USDT", "C004USDT"], "2026-05-14", "2026-05-20"))
        self.assertIn("C001USDT__life2", week.close.columns)
        self.assertEqual(len(ls.tradeable(week, MONDAY)), everyone - 2)
        want = [{"symbol": c, "reason": "7 of its daily bars are not on file, the first of 2026-05-14 and the last of 2026-05-20"}
                for c in ("C001", "C004")]
        self.assertEqual(dk.lost_to_holes(week, MONDAY), (want, everyone))
        made = target(week, MONDAY, ["C001", "C002"], ["C003"]).got
        self.assertEqual((made["lost"], made["dropped"]), (want, [{"side": "long", **want[0]}]))
        for names, first, last, lost in ((["C001USDT"], "2026-05-25", "2026-05-25", 0),  # it can lack two days of the month
                                         (["C001USDT"], "2026-05-28", "2026-05-28", 1),  # and none of the last week
                                         (["C001USDT"], "2026-05-14", "2026-05-19", 1),  # six days do not split a life: 24 of 30
                                         (["C001USDT"], "2026-04-01", "2026-04-07", 1),  # seven do, long after
                                         (["C001USDT"], MONDAY, MONDAY, 0),  # no bar of Monday by then: it did not trade
                                         ([], MONDAY, MONDAY, 0)):
            got = through_files(without(self.bars, names, first, last))
            self.assertEqual([len(dk.lost_to_holes(got, MONDAY)[0]), dk.lost_to_holes(got, MONDAY)[1]],
                             [lost, everyone - (first == MONDAY and len(names))], (names, first))
        # what is really so is not called a hole: too young, untraded, a new unit, a volume below the floor
        young = changed(self.bars, **dict.fromkeys(frames, lambda f: f.loc.__setitem__(
            (slice(None, pd.Timestamp("2026-03-01")), "C001USDT"), np.nan)))
        quiet = changed(self.bars, volume_usd=lambda f: f.loc.__setitem__((slice("2026-05-14", "2026-05-22"), "C001USDT"), 0.0))
        unit = changed(self.bars, **dict.fromkeys(("close", "high", "low"), lambda f: f.loc.__setitem__(
            (slice("2026-05-14", None), "C001USDT"), f.loc["2026-05-14":, "C001USDT"] * 1000)))
        thin = without(changed(self.bars, volume_usd=lambda f: f.__setitem__("C001USDT", 1e6)), ["C001USDT"], "2026-05-28",
                       "2026-05-28")
        for got in (young, unit, thin):
            got = through_files(got)
            self.assertNotIn("C001USDT", [c.split("__life")[0] for c in ls.tradeable(got, MONDAY)])
            self.assertEqual(dk.lost_to_holes(got, MONDAY), ([], everyone - 1))
        self.assertEqual(dk.lost_to_holes(quiet, MONDAY), ([], everyone - 1))

    def test_a_list_waits_for_the_coins_it_can_have(self):
        """Most contracts are below the volume floor. The share that the core asks of all of them would let a hole in the few
        that count pass: here 3 of 60 contracts, and 3 of the 12 that are tradeable."""
        got = walk(72, 180, pd.Timestamp(MONDAY), seed=8, after=3)
        small = list(got.close.columns[12:])
        got = changed(got, volume_usd=lambda f: f.__setitem__(small, 1e6))
        of, few = len(ls.tradeable(got, MONDAY)), ls.tradeable(got, MONDAY)[:3]
        hole = changed(got, close=lambda f: f.loc.__setitem__((pd.Timestamp("2026-05-29"), few[:1]), np.nan))
        self.assertIsNone(ls.list_waits_for(hole, MONDAY, at("2026-06-02", 8), MONDAY))
        self.assertEqual(dk.list_waits_for(hole, MONDAY, at("2026-06-02", 8), MONDAY),
                         f"1 of {of} coins are kept off the list of 2026-06-01 by missing daily bars alone: {few[0][:-4]}")
        self.assertIsNone(dk.list_waits_for(hole, MONDAY, at("2026-06-02", 16), MONDAY))  # made on what there is, and it says so
        self.assertIsNone(dk.list_waits_for(got, MONDAY, at("2026-06-02", 1), MONDAY))
        hole = changed(got, close=lambda f: f.loc.__setitem__((pd.Timestamp("2026-05-29"), few), np.nan))
        self.assertIn("missing daily bars alone", dk.list_waits_for(hole, MONDAY, at("2026-06-02", 23), MONDAY))
        self.assertEqual(dk.some([{"symbol": f"A{n}"} for n in range(12)]), "A0, A1, A2, A3, A4, A5, A6, A7, A8, A9 and 2 more")


class Fixture(unittest.TestCase):
    """The build spec's accounting fixture, all the way through the desk: percent of book, one week."""

    def test_every_column_of_the_index(self):
        desk, _ = fixture_week()
        want = {"2026-12-22": (0, 0, 0, 0, 0, 0, -0.005925, -0.005925),
                "2026-12-23": (-0.006250, 0.076250, 0.006250, 0.076250, 0.000000, -0.0036000, 0, 0.1489000),
                "2026-12-24": (0.013500, -0.031100, -0.011875, -0.257125, -0.003200, -0.0051315, 0, -0.2949315)}
        self.assertEqual([row["date"] for row in desk.nav], list(want))
        for row in desk.nav:
            for part, stated in zip((*dk.PARTS, "total"), want[row["date"]]):
                self.assertAlmostEqual(row[part], stated, delta=1e-7, msg=f"{row['date']} {part}")
        self.assertAlmostEqual(desk.last["index"], 100 - 0.1519565, delta=1e-7)
        self.assertAlmostEqual(desk.last["peak"], 100 - 0.005925 + 0.1489, delta=1e-7)
        for part, stated in zip((*dk.PARTS, "pct"), (0.007250, 0.045150, -0.005625, -0.180875, -0.003200, -0.0087315, -0.005925,
                                                     -0.1519565)):
            got = desk.results(1)[0]
            self.assertAlmostEqual({**got["parts"], "pct": got["pct"]}[part], stated, delta=1e-7)
        self.assertEqual([(t["symbol"], t["action"], t["kind"], t["rate_bps"]) for t in desk.trades],
                         [("AAA", "buy", "entry", 15.0), ("BBB", "sell", "entry", 30.0), ("BTC", "sell", "entry", 6.0)])
        self.assertFalse(desk.problems())

    def test_the_page_says_what_the_spec_says(self):
        key = running_key()
        bbb = next(p for p in key["positions"] if p["symbol"] == "BBB")
        self.assertEqual({k: bbb[k] for k in ("side", "weight_pct", "entry", "mark", "mark_date", "moved_pct", "funding_bps_day",
                                              "funding_estimated", "exit_text", "flags")},
                         {"side": "short", "weight_pct": 1.25, "entry": 4.0, "mark": 4.6, "mark_date": "2026-12-24",
                          "moved_pct": 15.0,
                          "funding_bps_day": -30.0, "funding_estimated": False,
                          "exit_text": "Tue 29 Dec close unless Monday's list keeps it", "flags": []})
        self.assertEqual(round(bbb["pnl_pct"], 3), -0.197)
        self.assertEqual((key["status"], key["week"], key["entry_date"], key["exit_date"], key["as_of"]),
                         ("running", "2026-12-21", "2026-12-22", "2026-12-29", "2026-12-24"))
        self.assertEqual((round(key["book"]["index"], 2), round(key["alerts"]["peak_index"], 2)), (99.85, 100.14))
        self.assertAlmostEqual(sum(p["pnl_pct"] for p in key["positions"]) - key["book"]["week_pct"],
                               -(-0.5 * (99960 / 100000 - 1) + 0.5 * 0.0003 + 0.51 * 0.0001 - 0.0003), delta=2e-6)  # the hedge's
        self.assertEqual(key["alerts"]["legs"][1], {"symbol": "BBB", "side": "short", "weight_pct": 1.25, "entry": 4.0})
        self.assertEqual(key["history"]["notes"], ["2026 is -1.31% a week without its best week",
                                                   "2026 is -0.24% a week without the funding filter"])
        for block in ("day", "week", "start"):
            got = key["attribution"][block]
            self.assertAlmostEqual(sum(got[p] for p in dk.PARTS), got["total"], delta=1e-5)
        self.assertAlmostEqual(key["attribution"]["day"]["total"], key["book"]["day_pct"], delta=1e-9)

    def test_stress(self):
        held_now = [{"symbol": "A", "size": 1.25, "gamma": 1.0}, {"symbol": "B", "size": -1.25, "gamma": 1.5},
                    {"symbol": "C", "size": -0.5, "gamma": 0.2}]
        self.assertEqual([(s["who"], s["pct"]) for s in dk.stress(held_now)],
                         [("B", -10.0), (None, -0.875), (None, -0.145), (None, 0.145)])
        self.assertEqual(dk.stress([]), [])


class Weeks(unittest.TestCase):
    """The desk against ls_core.week, and what happens between weeks."""

    @classmethod
    def setUpClass(cls):
        cls.runs = []
        for seed in range(10):
            got = walk(14, 150, pd.Timestamp(MONDAY), seed=seed, after=160)
            rng = np.random.default_rng(100 + seed)
            names = list(got.close.columns)

            def holes(frame, share=0.08):
                frame.iloc[150:] = frame.iloc[150:].where(rng.random(frame.iloc[150:].shape) > share)

            def stops(volume):
                for c in rng.choice(names, 8, replace=False):
                    first = rng.integers(152, 290)
                    volume.iloc[first:first + rng.integers(2, 6), names.index(c)] = 0.0
            got = changed(got, funding=holes, volume_usd=stops)
            weeks = []
            for n in range(21):
                week = shift(MONDAY, 7 * n)
                inside = ls.tradeable(got, week)
                k = int(rng.integers(1, len(inside) // 2 + 1))
                chosen = rng.permutation(inside).tolist()
                weeks.append(target(got, week, chosen[:k], chosen[k:k + int(rng.integers(1, len(inside) // 2 + 1))]))
            cls.runs.append((got, weeks, held(got, weeks, shift(weeks[-1].exit, 1))))

    def test_two_hundred_random_weeks_equal_the_cores(self):
        compared = unfunded = settled = 0
        for got, weeks, desk in self.runs:
            self.assertFalse(desk.problems())
            for targets in weeks:
                want = ls.week(got, targets.week, targets.w / 10, targets.h / 10, targets.beta)
                rows = desk.rows(targets.week)
                for part in ("price", "btc", "group", "pick", "funding"):
                    for c in want[part].index:
                        have = sum(r[f"{part}_pct"] for r in rows if r["contract"] == c)
                        self.assertAlmostEqual(have, 10 * want[part][c], delta=1e-9)
                have = sum(r["missing_pct"] + r["settled_pct"] for r in rows)
                self.assertAlmostEqual(have, 10 * want["charges"].sum(), delta=1e-9)
                compared, unfunded, settled = compared + 1, unfunded + want["unfunded"].sum(), settled + want["settled"].sum()
        self.assertEqual(compared, 210)
        self.assertGreater(unfunded, 300)
        self.assertGreater(settled, 20)

    def test_costs_are_the_change_from_the_drifted_book(self):
        for got, weeks, desk in self.runs[:3]:
            for old, new in zip(weeks, weeks[1:]):
                w_old, h_old = ls.drifted(got, new.entry, old.entry, old.w, old.h)
                scale = desk.base[old.week] / desk.base[new.week]
                volume = got.volume_usd.loc[shift(new.week, -29):new.week].median()  # also of a name that left the list
                want = ls.trade_cost(new.w, new.h, w_old * scale, h_old * scale, volume)
                fills = {t["contract"]: t for t in desk.trades if t["week"] == new.week and t["kind"] == "rebalance"}
                self.assertAlmostEqual(sum(t["cost_pct"] for t in fills.values()), want.sum(), delta=1e-9)
                for c, t in fills.items():
                    self.assertAlmostEqual(t["to_pct"], new.h if c == ls.BTC else new.w.get(c, 0.0), delta=1e-11)
                    self.assertAlmostEqual(t["cost_pct"], abs(t["to_pct"] - t["from_pct"]) * t["rate_bps"] / 1e4, delta=1e-11)

    def test_the_index_is_the_weeks_compounded(self):
        for _, weeks, desk in self.runs[:3]:
            level = 100.0
            for got in desk.results(1):
                self.assertAlmostEqual(desk.base[got["week"]], level, delta=1e-9)  # the next week's book, before its costs
                level = desk.base[got["week"]] * (1 + got["pct"] / 100)
            self.assertAlmostEqual(desk.last["index"], level, delta=1e-8)

    def test_a_name_held_at_the_same_size_costs_nothing(self):
        got = wiggle(flat(SIXTEEN, 260, "2025-11-01"), MONDAY)
        weeks = [target(got, shift(MONDAY, 7 * n), LONGS, SHORTS) for n in range(2)]
        for t in weeks:  # every name is at the cap, so the two books are the same but for the index
            np.testing.assert_allclose(t.w.abs(), 1.25, atol=1e-12)
        desk = held(got, weeks, shift(weeks[1].entry, 1))
        self.assertLess(sum(t["cost_pct"] for t in desk.trades if t["kind"] == "rebalance"), 1e-5)

    def test_a_missed_week_is_flat_and_counted_and_nothing_is_filled_in(self):
        got, weeks, _ = self.runs[0]
        desk = held(got, [weeks[0], weeks[3]], shift(weeks[3].entry, 2))
        by_day = {row["date"]: row for row in desk.nav}
        out = by_day[weeks[0].exit]
        self.assertEqual((out["status"], out["week"]), ("missed", ""))
        exits = [t for t in desk.trades if t["date"] == weeks[0].exit]
        self.assertEqual({t["kind"] for t in exits}, {"exit"})
        self.assertTrue(all(t["to_pct"] == 0 and t["week"] == weeks[0].week for t in exits))
        flat_days = [by_day[shift(weeks[0].exit, n)] for n in range(1, 14)]
        self.assertEqual({(r["index"], r["total"], r["status"], r["week"]) for r in flat_days},
                         {(out["index"], 0.0, "missed", "")})
        key = dk.page(desk, got, at(shift(weeks[3].entry, 2)), "ALT_LS", None, CONFIG)
        self.assertEqual((key["live"]["weeks"], key["live"]["missed"]), (1, 2))
        self.assertEqual([w["status"] for w in key["weeks"]], ["closed", "missed", "missed", "open"])
        self.assertEqual([w["week"] for w in key["weeks"]], [w.week for w in weeks[:4]])

    def test_days_booked_one_by_one_or_after_an_outage_are_the_same(self):
        got, weeks, _ = self.runs[1]
        once = held(got, weeks[:4], shift(weeks[3].exit, 1))
        daily = dk.Desk({w.week: w for w in weeks[:4]})
        for n in range(2, 32):
            today = shift(MONDAY, n)
            view = dataclasses.replace(got, **{k: getattr(got, k).loc[:shift(today, -1)] for k in (
                "close", "high", "low", "volume_usd", "funding", "btc_close", "btc_funding")})
            held(view, None, today, desk=daily)
            self.assertEqual(daily.last["date"], shift(today, -1))
        self.assertEqual((daily.nav, daily.trades, daily.positions)[0][:29], once.nav[:29])
        self.assertEqual(daily.trades, [t for t in once.trades if t["date"] <= daily.last["date"]])

    def test_a_new_rule_starts_at_a_hundred_and_the_old_book_leaves_in_full(self):
        got, weeks, _ = self.runs[2]
        sides = [[p["symbol"] for p in weeks[1].got["positions"] if p["side"] == side] for side in ("long", "short")]
        new = target(got, weeks[1].week, *sides, rule="LS2_THREE", verdict="PASS",
                     epoch=dk.next_epoch(weeks[0], CONFIG, "LS2_THREE"))
        self.assertEqual(new.epoch, 2)
        desk = held(got, [weeks[0], new], shift(new.exit, 1))
        rows = [r for r in desk.nav if r["date"] == new.entry]
        self.assertEqual([(r["epoch"], r["status"], r["week"]) for r in rows], [(1, "closed", ""), (2, "running", new.week)])
        self.assertEqual({t["kind"] for t in desk.trades if t["date"] == new.entry and t["epoch"] == 1}, {"exit"})
        self.assertEqual({t["kind"] for t in desk.trades if t["date"] == new.entry and t["epoch"] == 2}, {"entry"})
        self.assertEqual(rows[1]["base"], 100.0)
        self.assertAlmostEqual(rows[1]["index"],
                               100 - sum(t["cost_pct"] for t in desk.trades if t["epoch"] == 2 and t["kind"] == "entry"),
                               delta=1e-9)
        key = dk.page(desk, got, at(shift(new.entry, 1)), "LS2_THREE", {"three": "PASS", "funding": "FAIL"}, CONFIG)
        self.assertEqual((key["epoch"], key["live"]["weeks"], len(key["nav"]["index"]), key["label"]), (2, 1, 8, "on_trial"))
        self.assertFalse(desk.problems())

    def test_epochs(self):
        one = target(*self.runs[0][0:1], MONDAY, ["C001"], ["C002"])
        self.assertEqual(dk.next_epoch(None, {**CONFIG, "epoch": 3}, "ALT_LS"), 3)
        self.assertEqual([dk.next_epoch(one, {**CONFIG, "epoch": e}, r) for e, r in (
            (1, "ALT_LS"), (1, "LS2_THREE"), (2, "ALT_LS"), (5, "ALT_LS"))], [1, 2, 2, 5])


class Missing(unittest.TestCase):
    """The table "When something is missing"."""

    def setUp(self):
        self.bars = walk(12, 200, pd.Timestamp(MONDAY), seed=8)
        self.one = target(self.bars, MONDAY, ["C001", "C002", "C003"], ["C004", "C005", "C006"])
        self.two = target(self.bars, shift(MONDAY, 7), ["C001", "C002", "C007"], ["C004", "C005", "C008"])

    def edit(self, frame, day, name, value, got=None):
        return changed(got or self.bars, **{frame: lambda f: f.__setitem__(pd.Timestamp(day), value) if name is None
                                            else f.loc.__setitem__((pd.Timestamp(day), name), value)})

    def row(self, desk, day, name):
        return next(r for r in desk.positions if r["date"] == day and r["contract"] == name)

    def test_a_late_price_is_waited_for_and_then_carried(self):
        gone = self.edit("close", "2026-06-05", "C004USDT", np.nan)
        desk = dk.Desk({MONDAY: self.one})
        for hours in (1, 7, 40):  # however late it is, until the append is through with that day
            self.assertEqual(desk.advance(gone, at("2026-06-06", hours), missed, "2026-06-04"),
                             "not on file yet for 2026-06-05: C004")
        self.assertEqual(desk.last["date"], "2026-06-04")
        self.assertIsNone(desk.advance(gone, at("2026-06-06", 1), missed, "2026-06-05"))
        row = self.row(desk, "2026-06-05", "C004USDT")
        self.assertEqual((row["mark"], row["mark_date"], row["price_pct"], row["flags"]),
                         (self.row(desk, "2026-06-04", "C004USDT")["mark"], "2026-06-04", 0.0,
                          "no close that day, the last one is carried"))
        # the close arrives a day late: the booked day stands and the next one has the whole move
        self.assertIsNone(desk.advance(self.bars, at("2026-06-07"), missed))
        after = self.row(desk, "2026-06-06", "C004USDT")
        close, w = self.bars.close["C004USDT"], self.one.w["C004USDT"]
        self.assertAlmostEqual(after["price_pct"], w * (close["2026-06-06"] - close["2026-06-04"]) / close["2026-06-02"],
                               delta=1e-9)
        self.assertEqual((self.row(desk, "2026-06-05", "C004USDT"), after["flags"]), (row, ""))
        self.assertFalse(desk.problems())

    def test_a_day_that_half_the_panel_has_is_not_booked(self):
        """The names of the book are in and others are not: the group's mean would be over those alone."""
        others = [c for c in self.bars.close.columns if c not in self.one.held]
        part = changed(self.bars, close=lambda f: f.loc.__setitem__((pd.Timestamp("2026-06-05"), others), np.nan))
        desk = dk.Desk({MONDAY: self.one})
        self.assertEqual(desk.advance(part, at("2026-06-06", 5.9), missed, "2026-06-04"),
                         "the daily bars of 2026-06-05 are still being stored")
        self.assertIsNone(desk.advance(part, at("2026-06-06", 6), missed, "2026-06-04"))  # then the book is marked all the same

    def test_an_outage_that_is_half_caught_up_settles_nothing(self):
        """Four days without bars, and the append has been through half the names. Three missing days are not three without a
        trade while the other half has none either."""
        late = [c for n, c in enumerate(self.bars.close.columns) if n % 2]
        gone = lambda f: f.loc.__setitem__((slice(pd.Timestamp("2026-06-04"), None), late), np.nan)  # noqa: E731
        part = changed(self.bars, **dict.fromkeys(("close", "high", "low", "volume_usd", "funding"), gone))
        desk = held(self.bars, [self.one, self.two], "2026-06-04")
        before = copy.deepcopy(desk)
        for hours in (9, 30):
            self.assertEqual(desk.advance(part, at("2026-06-08", hours), missed),
                             "not on file yet for 2026-06-04: C001, C003, C005")
        self.assertEqual((desk.nav, desk.positions, desk.trades), (before.nav, before.positions, before.trades))
        held(self.bars, None, "2026-06-12", desk=desk)
        clean = held(self.bars, [self.one, self.two], "2026-06-12")
        self.assertEqual((desk.nav, desk.positions, desk.trades), (clean.nav, clean.positions, clean.trades))

    def test_an_entry_waits_for_its_price(self):
        gone = self.edit("close", "2026-06-02", "C001USDT", np.nan)
        desk = dk.Desk({MONDAY: self.one})
        for now, done in ((at("2026-06-03", 1), "2026-06-02"), (at("2026-06-03", 20), "2026-06-02"), (at("2026-06-04", 1), "")):
            self.assertEqual(desk.advance(gone, now, missed, done),
                             "no close of 2026-06-02 on file for C001, and it is the entry price")
        self.assertEqual(desk.nav, [])
        came = copy.deepcopy(desk)
        self.assertIsNone(came.advance(self.bars, at("2026-06-04", 1), missed, "2026-06-03"))
        self.assertEqual(came.nav, held(self.bars, [self.one], "2026-06-04").nav)
        # with the next day on file too it is not coming any more
        self.assertIsNone(desk.advance(gone, at("2026-06-04", 1), missed, "2026-06-03"))
        row = self.row(desk, "2026-06-02", "C001USDT")
        self.assertEqual((row["entry"], row["mark_date"], row["flags"]),
                         (self.bars.close.loc[MONDAY, "C001USDT"], MONDAY, "no close on the entry day, the last one is carried"))
        self.assertFalse(desk.problems())

    def test_a_name_pays_for_its_exit_by_the_volume_it_has_then(self):
        """90 million a day until sixteen days before the exit's Monday, then 500: dear to enter, cheap to leave. And the other
        way round for a short."""
        def volume(frame):
            frame[:] = 5e8
            frame.loc[:pd.Timestamp("2026-05-23"), "C001USDT"] = 9e7
            frame.loc[pd.Timestamp("2026-05-24"):, "C004USDT"] = 9e7
        got = changed(self.bars, volume_usd=volume)
        one, two = (target(got, week, ["C001", "C002"], ["C004", other]) for week, other in (
            (MONDAY, "C005"), (shift(MONDAY, 7), "C006")))
        fresh = target(got, shift(MONDAY, 7), ["C002", "C003"], ["C005", "C006"])
        for weeks, stop in (([one], None), ([one, fresh], None), ([one, two], None), ([one], "2026-06-06")):
            weeks = copy.deepcopy(weeks)
            if stop:
                weeks[0].config["brake_pct"] = 1e-6
            desk = held(got, weeks, "2026-06-11")
            rate = {(r["symbol"], r["kind"] == "entry"): round(r["rate_bps"], 9) for r in desk.trades}
            self.assertEqual((rate["C001", True], rate["C004", True]), (30, 15))
            # the brake's exit comes after four days, when the months' medians have not turned yet
            self.assertEqual((rate["C001", False], rate["C004", False]), (30, 15) if stop else (15, 30))

    def test_late_funding_is_waited_for_charged_and_replaced(self):
        gone = self.edit("funding", "2026-06-05", "C001USDT", np.nan)
        desk = dk.Desk({MONDAY: self.one, shift(MONDAY, 7): self.two})
        self.assertEqual(desk.advance(gone, at("2026-06-06", 2), missed), "not on file yet for 2026-06-05: C001")
        held(gone, None, "2026-06-12", desk=desk)  # the exit was on the 9th
        before = copy.deepcopy(desk)
        row = self.row(desk, "2026-06-05", "C001USDT")
        median = gone.funding.loc["2026-06-05", list(self.one.beta.index)].abs().median()
        size = self.one.w["C001USDT"] * gone.close.loc["2026-06-04", "C001USDT"] / gone.close.loc["2026-06-02", "C001USDT"]
        self.assertEqual((row["unfunded"], row["funding_pct"], row["funding_rate"]), (1, 0.0, None))
        self.assertAlmostEqual(row["missing_pct"], -abs(size) * median, delta=1e-12)
        self.assertEqual(desk.refund(gone, at("2026-06-12")), [])
        late = copy.deepcopy(desk)
        # from the third day after the exit close on, what was charged stays
        self.assertEqual(late.refund(self.bars, at("2026-06-13", 0)), [])
        self.assertEqual(late.nav, before.nav)
        self.assertEqual(desk.refund(self.bars, at("2026-06-12", 23.9)), ["C001 2026-06-05"])
        row = self.row(desk, "2026-06-05", "C001USDT")
        rate = self.bars.funding.loc["2026-06-05", "C001USDT"]
        self.assertEqual((row["unfunded"], row["missing_pct"], row["funding_rate"]), (0, 0.0, rate))
        self.assertAlmostEqual(row["funding_pct"], -size * rate, delta=1e-12)
        self.assertEqual([r["index"] for r in desk.nav[:3]], [r["index"] for r in before.nav[:3]])
        self.assertTrue(all(a["index"] != b["index"] for a, b in zip(desk.nav[3:], before.nav[3:])))
        self.assertFalse(desk.problems())
        # and the result is what it would have been had nothing been missing, but for the size of the second week's costs
        clean = held(self.bars, [self.one, self.two], "2026-06-12")
        self.assertAlmostEqual(desk.results(1)[0]["pct"], clean.results(1)[0]["pct"], delta=1e-9)
        self.assertAlmostEqual(desk.last["index"], clean.last["index"], delta=1e-6)

    def test_a_charge_made_at_an_earlier_day_s_median_takes_its_own_day_s_once_that_is_on_file(self):
        # the 2026-12-18 review: with no funding of that day for any name, a missing day is charged at the last earlier day's
        # median (ls_core.mark); a held name whose own funding never comes kept that charge after the others' came in
        day, names = "2026-06-05", list(self.one.beta.index)
        dark = changed(self.bars, funding=lambda f: f.loc.__setitem__(pd.Timestamp(day), np.nan))
        lone = self.edit("funding", day, "C001USDT", np.nan)
        desk = held(dark, [self.one], "2026-06-08")
        size = self.one.w["C001USDT"] * self.bars.close.loc["2026-06-04", "C001USDT"] / self.bars.close.loc["2026-06-02", "C001USDT"]
        before = self.row(desk, day, "C001USDT")["missing_pct"]
        self.assertAlmostEqual(before, -abs(size) * self.bars.funding.loc["2026-06-04", names].abs().median(), delta=1e-12)
        self.assertEqual(desk.refund(lone, at("2026-06-08")), [f"C00{i} 2026-06-05" for i in range(1, 7)])
        row = self.row(desk, day, "C001USDT")
        self.assertEqual(row["unfunded"], 1)  # its own funding is still missing, and charged
        self.assertAlmostEqual(row["missing_pct"], -abs(size) * lone.funding.loc[day, names].abs().median(), delta=1e-12)
        self.assertNotEqual(row["missing_pct"], before)
        self.assertEqual(desk.refund(lone, at("2026-06-08", 9)), [])  # once
        self.assertFalse(desk.problems())
        self.assertEqual(desk.nav, held(lone, [self.one], "2026-06-08").nav)  # as if it had been on file at the time

    def test_three_days_without_trading(self):
        stop = changed(self.bars, volume_usd=lambda f: f.loc.__setitem__((slice(pd.Timestamp("2026-06-04"), None), "C005USDT"),
                                                                         0.0))
        desk = held(stop, [self.one], "2026-06-09")
        rows = [r for r in desk.rows(MONDAY) if r["contract"] == "C005USDT"]
        self.assertEqual([r["date"] for r in rows], ["2026-06-02", "2026-06-03", "2026-06-04", "2026-06-05", "2026-06-06"])
        w = self.one.w["C005USDT"]
        self.assertEqual((rows[-1]["settled_pct"], rows[-1]["mark_date"]), (dk.tidy(-0.05 * abs(w)), "2026-06-03"))
        fill = next(t for t in desk.trades if t["kind"] == "settled")
        self.assertEqual((fill["symbol"], fill["date"], fill["to_pct"], fill["cost_pct"], fill["action"]),
                         ("C005", "2026-06-06", 0.0, 0.0, "buy"))
        self.assertEqual(desk.nav[4]["costs"], dk.tidy(-0.05 * abs(w)))
        key = dk.page(desk, stop, at("2026-06-09"), "ALT_LS", None, CONFIG)
        self.assertNotIn("C005", [p["symbol"] for p in key["positions"]] + [p["symbol"] for p in key["alerts"]["legs"]])
        self.assertIn("C005 stopped trading and left on Sat 6 Jun at its last traded close, charged 5% of its weight.",
                      key["notes"])
        self.assertFalse(desk.problems())
        # bars that turn up for those days later do not bring it back
        held(self.bars, None, "2026-06-11", desk=desk)
        self.assertEqual(len([r for r in desk.rows(MONDAY) if r["contract"] == "C005USDT"]), 5)
        self.assertNotIn("C005", [t["symbol"] for t in desk.trades if t["kind"] == "exit"])

    def test_no_btc_close_no_mark(self):
        gone = self.edit("btc_close", "2026-06-05", None, np.nan)
        desk = dk.Desk({MONDAY: self.one, shift(MONDAY, 7): self.two})
        through = dataclasses.replace(gone, **{k: getattr(gone, k).loc[:"2026-06-05"] for k in (
            "close", "high", "low", "volume_usd", "funding", "btc_close", "btc_funding")})
        self.assertEqual(desk.advance(through, at("2026-06-06", 23), missed), "BTC has no close of 2026-06-05 on file")
        self.assertEqual(desk.last["date"], "2026-06-04")
        held(gone, None, "2026-06-07", desk=desk)  # a later close is there and that day's never came
        self.assertEqual([r["date"] for r in desk.nav[-2:]], ["2026-06-04", "2026-06-06"])
        clean = held(self.bars, [self.one, self.two], "2026-06-07")

        def coins(d, part):
            return sum(r[f"{part}_pct"] for r in d.positions if part == "price" or r["contract"] != ls.BTC)
        for part in ("price", "funding"):  # the two days' moves are in the one row
            self.assertAlmostEqual(coins(desk, part), coins(clean, part), delta=1e-9)
        hedge = [next(r for r in reversed(d.positions) if r["contract"] == ls.BTC) for d in (desk, clean)]
        self.assertEqual(hedge[0]["mark"], hedge[1]["mark"])  # its funding of the second day is on the last close there was
        self.assertFalse(desk.problems())

    def test_no_btc_close_on_the_day_of_the_trades(self):
        gone = self.edit("btc_close", "2026-06-09", None, np.nan)
        desk = held(gone, [self.one, self.two], "2026-06-12")
        row = self.row(desk, "2026-06-09", ls.BTC)
        self.assertEqual((row["mark"], row["mark_date"]), (gone.btc_close["2026-06-08"], "2026-06-08"))
        self.assertEqual(desk.nav[7]["week"], self.two.week)
        key = dk.page(desk, gone, at("2026-06-10"), "ALT_LS", None, CONFIG)
        self.assertFalse(desk.problems())
        self.assertEqual(key["status"], "running")

    def test_a_coin_that_moves_more_than_five_times_in_a_day(self):
        for factor, flagged in ((5.2, True), (4.9, False), (1 / 5.2, True)):
            got = changed(self.bars, **{k: lambda f: f.loc.__setitem__((slice(pd.Timestamp("2026-06-04"), None), "C006USDT"),
                                                                        f.loc["2026-06-04":, "C006USDT"] * factor)
                                                                        for k in ("close", "high", "low")})
            got = self.edit("close", "2026-06-04", "C006USDT", got.close.loc["2026-06-03", "C006USDT"] * factor, got)
            desk = held(got, [self.one], "2026-06-05")
            row = self.row(desk, "2026-06-04", "C006USDT")
            self.assertEqual(row["flags"], "moved 5.2 times in a day, check the contract" if flagged else "")
            self.assertAlmostEqual(row["mark"] / row["entry"], got.close.loc["2026-06-04", "C006USDT"] / row["entry"],
                                   delta=1e-12)
            self.assertFalse(desk.problems())

    def test_the_booked_price_stands(self):
        desk = held(self.bars, [self.one], "2026-06-05")
        entry = self.row(desk, "2026-06-02", "C002USDT")["entry"]
        for off, flagged in ((1.01, True), (1.004, False)):
            later = self.edit("close", "2026-06-02", "C002USDT", entry * off)
            later = self.edit("close", "2026-06-04", "C003USDT", self.bars.close.loc["2026-06-04", "C003USDT"] * 1.3, later)
            on = held(later, None, "2026-06-07", desk=copy.deepcopy(desk))
            row = self.row(on, "2026-06-06", "C002USDT")
            self.assertEqual(row["entry"], entry)
            total = sum(r["price_pct"] for r in on.positions if r["contract"] == "C002USDT")
            self.assertAlmostEqual(total, self.one.w["C002USDT"] * (later.close.loc["2026-06-06", "C002USDT"] / entry - 1),
                                   delta=1e-9)
            clean = held(self.bars, [self.one], "2026-06-07")  # C003's changed close of a booked day changes nothing either
            self.assertAlmostEqual(self.row(on, "2026-06-05", "C003USDT")["price_pct"],
                                   self.row(clean, "2026-06-05", "C003USDT")["price_pct"],
                                   delta=1e-12)
            key = dk.page(on, later, at("2026-06-07"), "ALT_LS", None, CONFIG)
            flags = next(p for p in key["positions"] if p["symbol"] == "C002")["flags"]
            self.assertEqual(bool(flags), flagged, flags)
            self.assertFalse(on.problems())

    def test_the_booked_btc_close_stands(self):
        desk = held(self.bars, [self.one], "2026-06-05")
        booked = self.row(desk, "2026-06-04", ls.BTC)["mark"]
        later = self.edit("btc_close", "2026-06-04", None, booked * 1.02)
        held(later, None, "2026-06-07", desk=desk)
        self.assertEqual(self.row(desk, "2026-06-04", ls.BTC)["mark"], booked)
        hedge = [r for r in desk.positions if r["contract"] == ls.BTC]
        self.assertAlmostEqual(sum(r["price_pct"] for r in hedge),
                               self.one.h * (later.btc_close["2026-06-06"] / hedge[0]["entry"] - 1), delta=1e-9)
        self.assertFalse(desk.problems())

    def test_a_file_that_vanishes_and_a_life_that_is_numbered_anew(self):
        desk = held(self.bars, [self.one], "2026-06-05")
        frames = ("close", "high", "low", "volume_usd", "funding")
        without = dataclasses.replace(self.bars, **{k: getattr(self.bars, k).drop(columns="C002USDT") for k in frames})
        gone = held(without, None, "2026-06-08", desk=copy.deepcopy(desk))
        self.assertEqual(self.row(gone, "2026-06-07", "C002USDT")["flags"],
                         "no close that day, the last one is carried; stopped trading, left at its last traded close")
        dk.page(gone, without, at("2026-06-08"), "ALT_LS", None, CONFIG)
        renamed = dataclasses.replace(self.bars, **{k: getattr(self.bars, k).rename(columns={"C002USDT": "C002USDT__life2"})
                                                    for k in frames})
        same = held(renamed, None, "2026-06-08", desk=copy.deepcopy(desk))
        clean = held(self.bars, None, "2026-06-08", desk=desk)
        self.assertEqual(same.nav, clean.nav)
        dk.page(same, renamed, at("2026-06-08"), "ALT_LS", None, CONFIG)


class Brake(unittest.TestCase):
    """Section 17: the brake, the looks, and that nothing here starts the desk again."""

    WEEKS = 6

    def fall(self, size, day="2026-06-04"):
        """Sixteen names at the cap; the eight shorts rise on one day so that the book closes `size` percent below its
        peak of 100. The entry costs 15 bps on 20% of the book, and BTC does not move."""
        rise = 1 + (size - 0.03) / 10
        got = wiggle(flat(SIXTEEN, 320, "2025-11-01", {c: {day: rise} for c in SIXTEEN[8:]}), MONDAY)
        weeks = [target(got, shift(MONDAY, 7 * n), LONGS, SHORTS) for n in range(self.WEEKS)]
        self.assertAlmostEqual(weeks[0].h, 0, delta=1e-6)
        weeks[0].h = 0.0
        return got, weeks

    def test_it_fires_at_ten_percent_and_not_at_nine_point_nine(self):
        for size, fires in ((9.9, False), (10.0, True), (9.999, False), (11, True)):
            got, weeks = self.fall(size)
            desk = held(got, weeks[:1], "2026-06-07")
            row = next(r for r in desk.nav if r["date"] == "2026-06-04")
            self.assertAlmostEqual(row["drawdown_pct"], size, delta=1e-7)
            self.assertEqual(row["event"], "brake" if fires else "")
            self.assertEqual([(r["week"], r["status"]) for r in desk.nav[-2:]],
                             [("", "stopped")] * 2 if fires else [(MONDAY, "running")] * 2)
        self.assertEqual([dk.brake_hit(x, 10) for x in (9.9, 9.99999, 10.0, 10.1)], [False, False, True, True])

    def test_a_peak_after_the_start_counts(self):
        up = {c: {"2026-06-03": 1.5} for c in SIXTEEN[:8]}  # the longs make 5% and then lose 10.3% of the book's start
        down = {c: {"2026-06-05": 1 - 0.103 / 0.15} for c in SIXTEEN[:8]}
        got = wiggle(flat(SIXTEEN, 260, "2025-11-01", {c: {**up[c], **down[c]} for c in up}), MONDAY)
        desk = held(got, [target(got, MONDAY, LONGS, SHORTS)], "2026-06-07")
        self.assertEqual([r["event"] for r in desk.nav[:4]], ["", "", "", ""])
        self.assertAlmostEqual(desk.nav[3]["drawdown_pct"], 100 * 10.3 / 104.97, delta=0.01)  # 9.8%, with the index at 94.7

    def test_an_epoch_that_was_raised_before_the_brake_does_not_get_past_it(self):
        """Someone asked for a smaller book on Wednesday. The brake fires on Thursday, and its restart is another decision."""
        got, weeks = self.fall(12)
        small = {**CONFIG, "epoch": 2, "side_pct": 5}
        desk = held(got, weeks[:1], "2026-06-04")
        self.assertIsNone(desk.advance(got, at("2026-06-05"), missed, "2026-06-04", 2))
        self.assertEqual([(r["event"], r["config_epoch"]) for r in desk.nav[-2:]], [("", 1), ("brake", 2)])
        self.assertEqual([desk.held_back(e) for e in (1, 2, 3)], [True, True, False])
        key = dk.page(desk, got, at("2026-06-05"), "ALT_LS", None, small)
        self.assertEqual(key["status"], "stopped")
        self.assertIn("It starts again with an epoch of 3 or more in ops/desk.json.", key["notes"])
        desk.weeks[weeks[1].week] = target(got, weeks[1].week, LONGS, SHORTS, small, epoch=2)
        desk.weeks[weeks[2].week] = target(got, weeks[2].week, LONGS, SHORTS, {**small, "epoch": 3}, epoch=3)
        again = dk.Desk(desk.weeks, desk.trades, desk.positions, desk.nav)  # as the next run reads it
        self.assertIsNone(again.advance(got, at(shift(weeks[2].entry, 2)), missed, shift(weeks[2].entry, 1), 3))
        self.assertEqual({r["week"] for r in again.nav if r["date"] > "2026-06-05"}, {"", weeks[2].week})
        self.assertEqual({r["epoch"] for r in again.nav if r["week"] == weeks[2].week}, {3})
        self.assertFalse(again.problems())

    def test_everything_leaves_at_the_next_close_and_stays_out(self):
        got, weeks = self.fall(12)
        desk = held(got, weeks, shift(weeks[-1].exit, 1))  # lists go on being frozen, as if nobody looked
        fills = [t for t in desk.trades if t["date"] > "2026-06-04"]
        self.assertEqual(({t["date"] for t in fills}, {t["kind"] for t in fills}), ({"2026-06-05"}, {"exit"}))
        self.assertEqual(len(fills), 16)
        self.assertEqual({(r["status"], r["week"]) for r in desk.nav if r["date"] >= "2026-06-05"}, {("stopped", "")})
        self.assertEqual(len({r["index"] for r in desk.nav if r["date"] >= "2026-06-05"}), 1)
        for rule, verdict in (("ALT_LS", None), ("LS2_THREE", {"three": "PASS", "funding": "PASS"})):  # a verdict does not either
            key = dk.page(desk, got, at(shift(weeks[-1].exit, 1)), rule, verdict, CONFIG)
            self.assertEqual((key["status"], key["status_text"], key["live"]["stopped"], key["planned"]["trades"], key["label"]),
                             ("stopped", "Stopped on Thu 4 Jun: the book was 12.0% below its peak. Only you can restart it.",
                              "2026-06-04", [],
                              "failed_history"))
        self.assertEqual([desk.held_back(e) for e in (1, 2)], [True, False])

    def test_the_day_between(self):
        got, weeks = self.fall(12)
        desk = held(got, weeks, "2026-06-05")
        key = dk.page(desk, got, at("2026-06-05"), "ALT_LS", None, CONFIG)
        self.assertEqual((key["status"], key["exit_date"], key["planned"]["for_close"]), ("stopped", "2026-06-05", "2026-06-05"))
        self.assertEqual(len(key["planned"]["trades"]), 16)
        self.assertTrue(all(t["to_pct"] == 0 for t in key["planned"]["trades"]))
        self.assertIn("Everything leaves at the Fri 5 Jun close. Only you can restart it.", key["status_text"])
        self.assertEqual(key["positions"][0]["exit_text"], "Fri 5 Jun close: the desk is stopped")

    def test_only_a_new_epoch_in_the_config_starts_it_again(self):
        got, weeks = self.fall(12)
        again = target(got, weeks[2].week, LONGS, SHORTS, {**CONFIG, "epoch": 2},
                       epoch=dk.next_epoch(weeks[0], {**CONFIG, "epoch": 2}, "ALT_LS"))
        desk = held(got, [weeks[0], weeks[1], again], shift(again.entry, 3))
        first = next(r for r in desk.nav if r["epoch"] == 2)
        self.assertEqual((first["date"], first["base"], first["week"], first["status"]),
                         (again.entry, 100.0, again.week, "running"))
        self.assertEqual(dk.page(desk, got, at(shift(again.entry, 3)), "ALT_LS", None, {**CONFIG, "epoch": 2})["status"],
                         "running")
        self.assertFalse(desk.problems())

    def test_a_stop_on_the_day_of_the_trades(self):
        got, weeks = self.fall(12, day="2026-06-09")  # the old book's last day: the new list is entered at that close
        desk = held(got, weeks, shift(weeks[1].exit, 1))
        self.assertEqual([(r["date"], r["week"], r["event"]) for r in desk.nav[7:9]],
                         [("2026-06-09", weeks[1].week, "brake"), ("2026-06-10", "", "")])

    def test_a_short_at_the_cap_that_rises_799_percent(self):
        """The worst squeeze on file: with eight names a side it is one short of 1.25%, held to the end of its week."""
        path = {"2026-06-03": 2.0, "2026-06-05": 2.0, "2026-06-08": 8.99 / 4}
        got = wiggle(flat(SIXTEEN, 260, "2025-11-01", {"N09USDT": path}), MONDAY)
        one = target(got, MONDAY, LONGS, SHORTS)
        self.assertEqual(one.w["N09USDT"], -1.25)
        one.h = 0.0
        one.config = {**one.config, "brake_pct": 100}
        desk = held(got, [one], shift(one.exit, 1))
        loss = -sum(r["price_pct"] for r in desk.positions if r["contract"] == "N09USDT")
        self.assertAlmostEqual(loss, 1.25 * 7.99, delta=1e-9)
        self.assertLessEqual(loss, 10.0)
        row = next(r for r in desk.nav if r["date"] == "2026-06-08")
        self.assertLess(100 - row["index"], 10.02)  # with the entry's costs; nothing else moved

    def test_looks(self):
        bars_ = {26: 4.05, 52: 2.86, 78: 2.34, 104: 2.02}
        for n in range(1, 130):
            for t in (9.0, -9.0):
                got = dk.look(n, t, t)
                self.assertEqual(got, None if n not in bars_ else "confirmed" if t > 0 else "stopped" if n >= 52 else None, n)
        for n, bar in bars_.items():
            self.assertEqual([dk.look(n, 1.0, t) for t in (bar, bar - 0.001)], ["confirmed", None])
            self.assertEqual([dk.look(n, mean, -0.1) for mean in (0.0, 1e-9)], ["stopped" if n >= 52 else None, None])
        self.assertIsNone(dk.look(26, 0.1, None))

    def test_the_record(self):
        got = dk.live_record([1.0, 2.0, 3.0, -2.0])
        self.assertAlmostEqual(got["t"], 1.0 / (np.sqrt((0 + 1 + 4 + 9) / 3) / 2))
        self.assertEqual((got["weeks"], got["mean_pct"], got["mean_ex_best_pct"], got["hit"]), (4, 1.0, 1 / 3, 0.75))
        self.assertEqual(dk.live_record([]), {"weeks": 0, "mean_pct": None, "mean_ex_best_pct": None, "t": None, "hit": None})
        self.assertEqual((dk.live_record([1.0])["t"], dk.live_record([0.0, 0.0])["t"]), (None, None))

    def long_run(self, drift, weeks, seed=1, miss=()):
        """Two names a side at the cap and a weekly drift of the longs, with noise."""
        names = [f"N{i:02d}USDT" for i in range(4)]
        length = 140 + 7 * weeks + 10
        rng = np.random.default_rng(seed)
        moves = rng.normal(0, 0.01, (length, 4))
        moves[140:, :2] += drift
        first = shift(MONDAY, -140)
        close = {c: 10 * np.cumprod(1 + moves[:, i]) for i, c in enumerate(names)}
        got = bars(close, np.full(length, 5e4), pd.Timestamp(first), volume=2e8, funding=0.0, btc_funding=0.0)
        made = [target(got, shift(MONDAY, 7 * n), ["N00", "N01"], ["N02", "N03"]) for n in range(weeks) if n not in miss]
        return got, held(got, made, shift(made[-1].exit, 1))

    def test_a_good_run_is_confirmed_once_and_the_label_of_the_first_rule_stays(self):
        got, desk = self.long_run(0.006, 30, miss=(3, 9))
        events = [(r["date"], r["event"]) for r in desk.nav if r["event"]]
        # two weeks were missed, so the 26th counted week is the 28th on the calendar
        self.assertEqual(events, [(shift(MONDAY, 7 * 27 + 8), "look26_confirmed")])
        key = dk.page(desk, got, at(shift(MONDAY, 7 * 30 + 3)), "ALT_LS", None, CONFIG)
        self.assertEqual((key["label"], key["live"]["weeks"], key["live"]["missed"], key["live"]["next_look"]),
                         ("failed_history", 28, 2 + 1, {"week": 52, "bar": 2.86}))
        self.assertIn("The live record crossed its bar at week 26. The label stays: this rule has already failed its history "
                      "test.", key["notes"])

    def test_a_bad_run_is_stopped_at_week_52_not_before(self):
        got, desk = self.long_run(-0.0015, 56)
        events = [(r["date"], r["event"]) for r in desk.nav if r["event"]]
        self.assertEqual(events, [(shift(MONDAY, 7 * 51 + 8), "look52_stopped")])
        self.assertEqual([r["status"] for r in desk.nav[-2:]], ["stopped"] * 2)
        self.assertEqual(desk.trades[-1]["date"], shift(MONDAY, 7 * 51 + 9))  # week 53 had been entered at that close
        key = dk.page(desk, got, at(shift(desk.last["date"], 1)), "ALT_LS", None, CONFIG)
        self.assertIn("its mean over 52 live weeks was not above 0. Only you can restart it.", key["status_text"])


class Sums(unittest.TestCase):
    def setUp(self):
        self.bars = walk(12, 200, pd.Timestamp(MONDAY), seed=8)
        self.desk = held(self.bars, [target(self.bars, MONDAY, ["C001", "C002"], ["C004", "C005"])], "2026-06-08")

    def test_a_change_anywhere_is_seen(self):
        self.assertEqual(self.desk.problems(), [])
        fields = {"nav": (*dk.PARTS, "total", "index", "peak", "drawdown_pct"), "trades": ("cost_pct",), "positions": (
            "price_pct", "group_pct", "pick_pct", "btc_pct", "funding_pct", "missing_pct", "settled_pct", "mark", "entry",
            "weight_pct")}
        for name, field in ((name, field) for name, some in fields.items() for field in some):
            row = getattr(self.desk, name)[-1 if name == "trades" else 5 if name == "nav" else 7]
            for off, seen in ((2e-5, True), (1e-10, field == "settled_pct")):  # a settled name has no later rows
                with mock.patch.dict(row, {field: row[field] + off}):
                    self.assertEqual(bool(self.desk.problems()), seen, (field, off))

    def test_a_row_that_is_gone_is_seen(self):
        for name in ("positions", "trades"):
            rows = getattr(self.desk, name)
            for n in (0, 3, len(rows) - 1):
                lost = rows.pop(n)
                self.assertTrue(self.desk.problems(), (name, n))
                rows.insert(n, lost)
        self.assertEqual(self.desk.problems(), [])

    def test_rows_after_the_index_are_booked_again(self):
        """A run cut off between two files: the index is the record of which days are booked."""
        weeks = [*self.desk.weeks.values(), target(self.bars, shift(MONDAY, 7), ["C001", "C003"], ["C004", "C006"])]
        whole = held(self.bars, weeks, "2026-06-12")
        for days in (1, 3, 5, len(whole.nav)):  # the trades of the 9th are within the last three
            again = dk.Desk(whole.weeks, copy.deepcopy(whole.trades), copy.deepcopy(whole.positions),
                            copy.deepcopy(whole.nav[:-days]))
            self.assertLess(len(again.positions), len(whole.positions))
            self.assertFalse(again.problems())
            held(self.bars, None, "2026-06-12", desk=again)
            self.assertEqual((again.nav, again.positions, again.trades), (whole.nav, whole.positions, whole.trades))


# ---------------------------------------------------------------- the runner, on files
STATE = os.path.join("ops", "panel_append_state.json")


class Box:
    """A temporary repository root with what desk_run.py reads."""

    def __init__(self, got, config=CONFIG):
        self.root = tempfile.mkdtemp(prefix="desk_")
        for folder in ("data/panel_xs", "results", "ops", "research/outside", "dashboard/keys", "scripts", "signals"):
            os.makedirs(os.path.join(self.root, folder))
        shutil.copy(dr.__file__, os.path.join(self.root, "scripts", "desk_run.py"))
        self.panel(got)
        self.write("ops/desk.json", json.dumps(config))
        self.write("research/outside/ls2_classes.json",
                   json.dumps({"exclude": {"BTC": "the hedge", "ETH": "a benchmark"}, "left_out": {}}))
        self.write("data/binance_listings.csv", "symbol,underlying_type\n" + "".join(f"{c},COIN\n" for c in got.close.columns))
        self.write("signals/book.csv", "the owner's book\n")
        self.maker("")

    def write(self, name, text):
        os.makedirs(os.path.dirname(os.path.join(self.root, name)), exist_ok=True)
        with open(os.path.join(self.root, name), "w", encoding="utf-8") as handle:
            handle.write(text)

    def panel(self, got):
        for c in [*got.close.columns, "BTCUSDT"]:
            on = {"date": [str(d.date()) for d in got.close.index]}
            if c == "BTCUSDT":
                on.update(close=got.btc_close, high=got.btc_close * 1.01, low=got.btc_close * 0.99, volume_usd=1e9,
                          funding_rate=got.btc_funding)
            else:
                on.update(close=got.close[c], high=got.high[c], low=got.low[c], volume_usd=got.volume_usd[c],
                          funding_rate=got.funding[c])
            frame = pd.DataFrame({k: v if np.isscalar(v) else np.asarray(v) for k, v in on.items()})
            frame["volume_base"] = frame["volume_usd"]
            frame.to_csv(os.path.join(self.root, "data", "panel_xs", f"binance_{c}.csv"), index=False)

    def maker(self, body):
        """The board script of this root: it notes each call, then does what body says."""
        self.write("scripts/alt_ls_board.py", "import os, sys\nos.makedirs('ops', exist_ok=True)\n"
                   "open('ops/made', 'a').write(' '.join(sys.argv[1:]) + '\\n')\n" + body + "\nprint('made nothing new')\n")

    def list(self, week, longs, shorts, name="ls_ledger.csv", **more):
        path = os.path.join(self.root, "results", name)
        rows = a_list(longs, shorts, week, **more)
        new = not os.path.exists(path)
        with open(path, "a", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, rows[0])
            if new:
                writer.writeheader()
            writer.writerows(rows)

    def run(self, now, done=True, **patches):
        """(exit code, what it printed). write_result stamps as if the script had been started by name. done: whether the
        append is through with the day before, None for no word of it."""
        if done is None:
            with contextlib.suppress(FileNotFoundError):
                os.remove(os.path.join(self.root, STATE))
        else:
            when = now() if callable(now) else now
            self.write(STATE, json.dumps({"day": shift(str(when.date()), -1), "done": done, "tries": {}, "gaps": [], "at": ""}))
        stamped = functools.partial(results_io.write_result, argv0=os.path.join(self.root, "scripts", "desk_run.py"))
        clock = now if callable(now) else lambda: now
        out = io.StringIO()
        with mock.patch.multiple(dr, **{"write_result": stamped, **patches}), contextlib.redirect_stdout(out):
            code = dr.main([], clock=clock, root=self.root)
        return code, out.getvalue()

    def read(self, name):
        with open(os.path.join(self.root, name), "rb") as handle:
            return handle.read()

    def key(self):
        return json.loads(self.read("dashboard/keys/desk.json"))

    def files(self):
        """Every file of the root but the locks, the append's state and the faults that stand (Standing), with its bytes."""
        names = [os.path.relpath(os.path.join(at_, f), self.root) for at_, _, files in os.walk(self.root) for f in files]
        return {name: self.read(name) for name in names
                if not name.endswith(".lock") and "__pycache__" not in name and name not in (STATE, dr.STANDING)}


class Runner(unittest.TestCase):
    def setUp(self):
        self.bars = walk(12, 180, pd.Timestamp(MONDAY), seed=8, after=40)
        self.box = Box(self.bars)
        self.addCleanup(shutil.rmtree, self.box.root)

    def start(self):
        self.box.list(MONDAY, ["C001", "C002", "C003"], ["C004", "C005", "C006"])
        return self.box.run(at("2026-06-02"))

    def test_the_first_weeks(self):
        self.assertEqual(self.box.run(at("2026-06-01"))[0], 0)  # a Monday: nothing to size yet
        key = self.box.key()
        self.assertEqual((key["status"], key["status_text"], key["as_of"], key["label"]),
                         ("waiting", dk.WAITING, None, "failed_history"))
        self.assertFalse(os.path.exists(os.path.join(self.box.root, "results", "desk_nav.csv")))
        code, said = self.start()
        self.assertEqual(code, 0)
        self.assertIn("FROZEN results/desk_targets/2026-06-01.json: ALT_LS, 3 long, 3 short, 0 left out", said)
        key = self.box.key()
        self.assertEqual((key["status"], key["planned"]["for_close"], len(key["planned"]["trades"]), key["week"]),
                         ("waiting", "2026-06-02", 7, MONDAY))
        self.assertEqual((key["planned"]["trades"][0]["from_pct"], key["planned"]["trades"][0]["to_pct"]), (0.0, 1.25))
        self.assertEqual(self.box.run(at("2026-06-03", 1))[0], 0)  # entered an hour after the close, everything on file
        self.assertEqual((self.box.key()["status"], self.box.key()["as_of"], self.box.key()["planned"]["for_close"]),
                         ("running", "2026-06-02", None))
        self.box.list("2026-06-08", ["C001", "C002", "C007"], ["C004", "C005", "C008"])
        for n in range(4, 25):
            self.assertIn(self.box.run(at(f"2026-06-{n:02d}"))[0], (0, 75))
        key = self.box.key()
        self.assertEqual((key["status"], key["live"]["weeks"], key["live"]["missed"], key["as_of"]),
                         ("missed", 2, 2, "2026-06-23"))
        self.assertIn(f"DESK 2026-06-23: missed, rule ALT_LS, index {key['book']['index']:.2f}, ",
                      self.box.run(at("2026-06-24"))[1])
        self.assertEqual(key["status_text"], "No book this week: the list was not ready before the close.")
        # the same days in one go
        with mock.patch.object(dr.ls, "load", wraps=dr.ls.load) as load:
            for name in ("trades", "positions", "nav"):
                os.rename(os.path.join(self.box.root, "results", f"desk_{name}.csv"), os.path.join(self.box.root, f"{name}.csv"))
            self.box.run(at("2026-06-24"))
            self.assertEqual(load.call_args.kwargs["history"], False)
        for name in ("trades", "positions", "nav"):
            self.assertEqual(self.box.read(f"results/desk_{name}.csv"), self.box.read(f"{name}.csv"), name)

    def test_frozen_targets_are_never_written_again(self):
        self.start()
        first = self.box.read("results/desk_targets/2026-06-01.json")
        self.assertEqual(json.loads(first)["frozen_at"], "2026-06-02T08:00:00Z")
        self.box.list(MONDAY, ["C009"], ["C010"])  # the list changes
        self.box.panel(changed(self.bars, close=lambda f: f.mul(1.1)))  # and the prices
        for now in (at("2026-06-02"), at("2026-06-02", 23.9), at("2026-06-03"), at("2026-06-09")):
            self.box.run(now)
            self.assertEqual(self.box.read("results/desk_targets/2026-06-01.json"), first)

    def test_rows_known_to_be_late_are_not_traded(self):
        self.box.list(MONDAY, ["C001", "C002"], ["C004", "C005"])
        self.assertEqual(self.box.run(at("2026-06-02"), LATE={(MONDAY, "long", "C002")})[0], 0)
        key = self.box.key()
        self.assertEqual(key["planned"]["dropped"], [{"symbol": "C002", "reason": "added to the list after its entry close"}])
        self.assertNotIn("C002", [t["symbol"] for t in key["planned"]["trades"]])

    def test_two_runs_leave_the_same_files(self):
        self.start()
        self.box.run(at("2026-06-05"))
        before = self.box.files()
        self.assertEqual(self.box.run(at("2026-06-05"))[0], 0)
        self.assertEqual(self.box.files(), before)

    def test_nothing_is_frozen_from_the_entry_close_on(self):
        self.box.list(MONDAY, ["C001", "C002"], ["C004", "C005"])
        for now in (at("2026-06-03", 0), at("2026-06-03"), at("2026-06-08")):
            self.assertEqual(self.box.run(now)[0], 0)
        # nor when the clock passes it while the list is being made
        os.remove(os.path.join(self.box.root, "results", "ls_ledger.csv"))
        times = iter([at("2026-06-02", 23.9)] * 3 + [at("2026-06-03", 0)])  # the first is for the append's state
        rows = "week,side,symbol,rs30,listed_at\n2026-06-01,long,C001,0.1,\n2026-06-01,short,C002,0.1,\n"
        self.box.maker(f"open('results/ls_ledger.csv', 'w').write({rows!r})")
        self.box.run(lambda: next(times))
        self.assertFalse(os.path.exists(os.path.join(self.box.root, "results", "desk_targets")))

    def test_a_missed_week_exits_on_schedule_and_is_counted(self):
        self.start()
        code, said = self.box.run(at("2026-06-09"))
        self.assertEqual(code, 75)
        self.assertIn("WAIT there is no list for 2026-06-08; alt_ls_board.py exit 0: made nothing new", said)
        self.assertIn("There is no list for 2026-06-08; alt_ls_board.py exit 0: made nothing new.", self.box.key()["notes"])
        self.assertEqual(self.box.run(at("2026-06-10"))[0], 0)
        key = self.box.key()
        self.assertEqual((key["status"], key["week"], key["positions"], key["live"]["missed"], key["live"]["weeks"]),
                         ("missed", "2026-06-08", [], 1, 1))
        self.box.list("2026-06-08", ["C001"], ["C002"])  # the list turns up on Wednesday: the week stays missed
        self.box.run(at("2026-06-10", 12))
        self.assertEqual(os.listdir(os.path.join(self.box.root, "results", "desk_targets")), ["2026-06-01.json"])

    def test_the_list_is_made_only_when_it_is_missing(self):
        self.start()
        self.assertFalse(os.path.exists(os.path.join(self.box.root, "ops", "made")))
        rows = "2026-06-08,long,C001,0.1,2026-06-09\n2026-06-08,short,C002,0.1,2026-06-09\n"
        self.box.maker(f"open('results/ls_ledger.csv', 'a').write({rows!r})")
        # the maker's columns are the ledger's: week, side, symbol, rs30, listed_at
        code, said = self.box.run(at("2026-06-09"))
        self.assertEqual((code, self.box.read("ops/made")), (0, b"--mode xs\n"), said)
        self.box.run(at("2026-06-09", 9))
        self.assertEqual(self.box.read("ops/made"), b"--mode xs\n")

    def test_it_writes_no_ledger_and_no_book(self):
        self.box.list(MONDAY, ["C001"], ["C002"], name="ls2_ledger.csv", book="three", rank="1")
        before = None
        for now in (at("2026-06-02"), at("2026-06-03"), at("2026-06-09"), at("2026-06-10")):
            if before is None:
                self.box.list(MONDAY, ["C001", "C002"], ["C003", "C004"])
                before = {name: self.box.read(name)
                          for name in ("results/ls_ledger.csv", "results/ls2_ledger.csv", "signals/book.csv")}
            self.box.run(now)
            self.assertEqual({name: self.box.read(name) for name in before}, before)
        wrote = {name for name in self.box.files() if re.match(r"results|dashboard|signals", name)}
        self.assertEqual(wrote, {*before, "dashboard/keys/desk.json", "results/desk_targets/2026-06-01.json",
                                 "results/desk_trades.csv",
                                 "results/desk_positions.csv", "results/desk_nav.csv"})

    def test_parts_that_do_not_add_up(self):
        self.start()
        self.box.run(at("2026-06-04"))
        before, real = self.box.files(), ls.mark

        def off(part, name):
            def mark(*a, **kw):
                got = real(*a, **kw)
                got[part][name] += 1e-5
                return got
            return mark
        for part, name in (("pick", "C001USDT"), ("price", "C004USDT"), ("group", "C002USDT"), ("btc", "C005USDT")):
            with mock.patch.object(dk.ls, "mark", off(part, name)):
                code, said = self.box.run(at("2026-06-09"))  # a Tuesday, so a list could be frozen too
            self.assertEqual(code, 3, part)
            self.assertTrue(said.startswith("DESK-REFUSED "), said)
            self.assertEqual(self.box.files(), before)
        self.assertEqual(self.box.run(at("2026-06-08"))[0], 0)

    def test_files_changed_by_hand(self):
        self.start()
        self.box.run(at("2026-06-06"))
        good = self.box.files()
        edits = (("results/desk_nav.csv", lambda t: t.replace(",100.0,", ",101.0,", 1), "the files on disk do not add up"),
                 ("results/desk_positions.csv", lambda t: "\n".join(t.split("\n")[:-4]) + "\n",
                  "the files on disk do not add up"),
                 ("results/desk_targets/2026-06-01.json", lambda t: t.replace('"listed": 6', '"listed": 7'),
                  "was changed after it was frozen"),
                 ("results/desk_targets/2026-06-01.json", lambda t: t.replace("ALT_LS", "LS2_THREE"),
                  "was changed after it was frozen"),
                 ("results/desk_trades.csv", lambda t: t.replace("epoch,", "era,", 1), "has other columns"))
        for name, edit, why in edits:
            text = good[name].decode()
            self.assertNotEqual(edit(text), text, name)
            self.box.write(name, edit(text))
            before = self.box.files()
            code, said = self.box.run(at("2026-06-07"))
            self.assertEqual((code, said.startswith("DESK-REFUSED"), why in said), (3, True, True), (name, said))
            self.assertEqual(self.box.files(), before)
            self.box.write(name, text)
        os.remove(os.path.join(self.box.root, "results", "desk_targets", "2026-06-01.json"))
        code, said = self.box.run(at("2026-06-07"))
        self.assertEqual((code, "the index has a week whose targets file is gone" in said), (3, True), said)

    def test_a_bad_config_takes_no_list_and_the_book_goes_on(self):
        self.start()
        self.box.run(at("2026-06-08"))
        self.box.list("2026-06-08", ["C001"], ["C002"])
        self.box.write("ops/desk.json", json.dumps({**CONFIG, "side_pct": 50}))
        code, said = self.box.run(at("2026-06-09"))
        self.assertEqual((code, "DESK-CONFIG side_pct has to be above 0 and at most 10" in said), (2, True))
        key = self.box.key()
        self.assertEqual((key["status"], key["as_of"], key["book"]["brake_pct"], len(key["positions"])),
                         ("running", "2026-06-08", 10, 6))
        self.assertIn("ops/desk.json cannot be used", key["notes"][0])
        self.assertFalse(os.path.exists(os.path.join(self.box.root, "results", "desk_targets", "2026-06-08.json")))
        os.remove(os.path.join(self.box.root, "ops", "desk.json"))
        self.assertEqual(self.box.run(at("2026-06-10"))[0], 2)
        self.assertEqual(self.box.key()["status"], "missed")
        self.box.write("ops/desk.json", json.dumps(CONFIG))
        self.assertEqual(self.box.run(at("2026-06-10"))[0], 0)

    def test_an_epoch_never_goes_back(self):
        self.box.write("ops/desk.json", json.dumps({**CONFIG, "epoch": 2}))
        self.start()
        self.box.write("ops/desk.json", json.dumps(CONFIG))
        self.box.list("2026-06-08", ["C001"], ["C002"])
        code, said = self.box.run(at("2026-06-09"))
        self.assertEqual((code, "lower than one already used" in said), (2, True))
        self.assertEqual(os.listdir(os.path.join(self.box.root, "results", "desk_targets")), ["2026-06-01.json"])

    def test_switched_off_or_nothing_to_hold(self):
        for change, want in (({"enabled": False}, ("flat", "Flat: the desk is switched off in ops/desk.json.")),
                             ({"first_rule": None}, ("waiting", "No book yet: the desk holds nothing until LS2 has a verdict."))):
            self.box.write("ops/desk.json", json.dumps({**CONFIG, **change}))
            code, _ = self.start()
            key = self.box.key()
            self.assertEqual((code, key["status"], key["status_text"]), (0, *want))
            self.assertFalse(os.path.exists(os.path.join(self.box.root, "results", "desk_targets")))
        self.assertIsNone(key["label"])

    def test_what_is_waited_for(self):
        self.box.list(MONDAY, ["C001", "C002"], ["C004", "C005"])
        monday = pd.Timestamp(MONDAY)
        self.box.panel(changed(self.bars, close=lambda f: f.loc.__setitem__((slice(monday, None), "C009USDT"), np.nan)))
        for hours, done in ((2, False), (7, False), (2, None), (7, None)):  # one of twelve is missing
            code, said = self.box.run(at("2026-06-02", hours), done=done)
            self.assertEqual((code, "WAIT Monday's bar (2026-06-01) is not complete on file: 11 contracts have it, and up to 12 "
                              "had one" in said), (75, True), said)
        self.assertEqual(self.box.run(at("2026-06-02", 2))[0], 0)  # it did not trade: frozen without it
        btc = self.bars.btc_close
        self.box.panel(dataclasses.replace(self.bars, btc_close=btc.where(btc.index < "2026-06-03")))
        self.assertEqual(self.box.run(at("2026-06-03"))[0], 0)
        code, said = self.box.run(at("2026-06-04"))
        self.assertEqual((code, "WAIT BTC has no close of 2026-06-03 on file" in said), (75, True), said)
        self.assertEqual(self.box.key()["as_of"], "2026-06-02")

    def test_no_list_is_sized_on_a_panel_that_lacks_days(self):
        """The list is there, made by its own job. Frozen now, it would lose names that the bars of the next hour bring back,
        and a book without one side is still a week that counts."""
        self.box.list(MONDAY, ["C001", "C002", "C003"], ["C004", "C005", "C006"])
        late, none = ["C001USDT", "C002USDT", "C003USDT", "C007USDT"], self.bars.close.columns
        frames = ("close", "high", "low", "volume_usd", "funding")
        for names, first, last in ((late, MONDAY, MONDAY), (late, "2026-05-28", MONDAY), (late, "2026-05-27", "2026-05-30"),
                                   (late, "2026-04-20", "2026-04-27"), (none, "2026-05-27", "2026-05-30")):
            days = slice(pd.Timestamp(first), pd.Timestamp(last))
            hole = lambda f: f.loc.__setitem__((days, names), np.nan)  # noqa: E731, B023
            self.box.panel(changed(self.bars, **dict.fromkeys(frames, hole)))
            for hours, want in ((2, 75), (7, 75), (23, 2)):  # from 17:00 on it is told as a fault
                code, said = self.box.run(at("2026-06-02", hours), done=last != MONDAY)
                self.assertEqual((code, "WAIT " in said), (want, True), (first, last, said))
                self.assertFalse(os.path.exists(os.path.join(self.box.root, "results", "desk_targets")))
            self.assertRegex(self.box.key()["notes"][0], "(is not complete on file|Days are missing from the bars of)")
        self.box.panel(self.bars)
        self.assertEqual(self.box.run(at("2026-06-02", 23))[0], 0)
        self.assertEqual((len(self.box.key()["planned"]["trades"]), self.box.key()["planned"]["dropped"]), (7, []))

    def test_the_append_is_done_while_the_bars_are_being_read(self):
        """What it stored meanwhile is not in them, so its word does not count for them."""
        self.start()
        self.box.run(at("2026-06-08"))
        self.box.list("2026-06-08", ["C001"], ["C002"])
        real, gone = ls.load, (pd.Timestamp("2026-06-08"), ["C005USDT", "C009USDT"])
        self.box.panel(changed(self.bars, close=lambda f: f.loc.__setitem__(gone, np.nan)))

        def load(*a, **kw):
            got = real(*a, **kw)
            self.box.write(STATE, '{"day": "2026-06-08", "done": true}')
            return got
        with mock.patch.object(dr.ls, "load", load):
            code, said = self.box.run(at("2026-06-09", 7), done=False)
        self.assertEqual((code, "WAIT not on file yet for 2026-06-08: C005" in said), (75, True), said)
        self.assertEqual(self.box.key()["as_of"], "2026-06-07")

    def test_no_list_is_sized_when_nothing_is_tradeable(self):
        self.box.list(MONDAY, ["C001", "C002", "C003"], ["C004", "C005", "C006"])
        self.box.panel(changed(self.bars, volume_usd=lambda f: f.loc.__setitem__((pd.Timestamp("2026-05-30"), slice(None)), 0.0)))
        code, said = self.box.run(at("2026-06-02"))
        self.assertEqual((code, "WAIT no contract on file is tradeable on 2026-06-01" in said), (75, True), said)
        self.assertFalse(os.path.exists(os.path.join(self.box.root, "results", "desk_targets")))

    def squeeze(self, factor, gap=0, name="C004USDT"):
        """The panel with a coin that stands `factor` higher after `gap` days without a bar, from 4 June on. The vendor's bar
        of that day has no high and low, so ls_core ends the life there."""
        day, columns = pd.Timestamp("2026-06-04"), ("close", "high", "low")
        got = changed(self.bars, **{k: lambda f: f.loc.__setitem__((slice(day, None), name), f.loc[day:, name] * factor)
                                    for k in columns})
        got = changed(got, **{k: lambda f: f.loc.__setitem__((day + pd.Timedelta(days=gap), name), np.nan) for k in columns[1:]})
        return changed(got, **{k: lambda f: f.loc.__setitem__((slice(day, day + pd.Timedelta(days=gap - 1)), name), np.nan)
                               for k in (*columns, "volume_usd") if gap})

    def test_a_squeeze_that_reads_as_a_new_contract_is_booked(self):
        """Up 2.6 times on one day. It is the move a short is most hurt by, so it is neither a settlement nor nothing."""
        for factor, gap in ((2.6, 0), (2.6, 2), (0.3, 0), (2.6, 3)):
            box = Box(self.bars)
            self.addCleanup(shutil.rmtree, box.root)
            box.list(MONDAY, ["C001", "C002", "C003"], ["C004", "C005", "C006"])
            box.run(at("2026-06-02"))
            got = self.squeeze(factor, gap)
            box.panel(got)
            loaded = ls.load(box.root, json.loads(box.read("research/outside/ls2_classes.json")), False, "2026-06-10")
            self.assertIn("C004USDT__life2", loaded.close.columns)  # the case this is about
            for n in range(3, 11):
                self.assertEqual(box.run(at(f"2026-06-{n:02d}"))[0], 75 if n == 9 else 0)  # no list on the 9th
            rows = [r for r in dr.read_rows(os.path.join(box.root, "results", "desk_positions.csv"), dk.POSITION_FIELDS)
                    if r["symbol"] == "C004"]
            frozen = json.loads(box.read(f"results/desk_targets/{MONDAY}.json"))
            w = next(p["weight_pct"] for p in frozen["positions"] if p["symbol"] == "C004")
            if gap == ls.SETTLE_DAYS:
                self.assertEqual((rows[-1]["date"], rows[-1]["settled_pct"]), ("2026-06-06", dk.tidy(-0.05 * abs(w))))
                continue
            close, after = got.close["C004USDT"], next(r for r in rows if r["date"] == shift("2026-06-04", gap))
            made = sum(r["price_pct"] for r in rows)
            self.assertAlmostEqual(made, w * (close["2026-06-09"] / close["2026-06-02"] - 1), delta=1e-9)
            self.assertRegex(after["flags"], r"moved \d\.\d times in a day, check the contract")
            self.assertEqual([r["flags"] for r in rows if r["date"] > after["date"]], [""] * (5 - gap))
            self.assertEqual({r["settled_pct"] for r in rows}, {0.0})
            fills = dr.read_rows(os.path.join(box.root, "results", "desk_trades.csv"), dk.TRADE_FIELDS)
            self.assertIn(("C004", "exit", close["2026-06-09"]), [(t["symbol"], t["kind"], t["price"]) for t in fills])

    def test_a_change_of_unit_of_a_coin_that_is_not_held_moves_nothing(self):
        self.start()
        self.box.panel(self.squeeze(1000, name="C009USDT"))
        self.assertEqual(self.box.run(at("2026-06-06"))[0], 0)
        rows = dr.read_rows(os.path.join(self.box.root, "results", "desk_positions.csv"), dk.POSITION_FIELDS)
        self.assertLess(max(abs(r["group_pct"]) for r in rows), 1.0)

    def test_the_brake_sees_such_a_squeeze(self):
        got = flat(SIXTEEN, 220, "2025-12-01", {c: {"2026-06-04": 2.3} for c in SIXTEEN[8:]})
        got = wiggle(got, "2026-06-02")
        box = Box(changed(got, **{k: lambda f: f.loc.__setitem__(pd.Timestamp("2026-06-04"), np.nan) for k in ("high", "low")}))
        self.addCleanup(shutil.rmtree, box.root)
        box.list(MONDAY, LONGS, SHORTS)
        self.assertEqual(box.run(at("2026-06-02"))[0], 0)
        self.assertEqual(box.run(at("2026-06-05"))[0], 0)
        key = box.key()
        self.assertEqual((key["status"], key["live"]["stopped"]), ("stopped", "2026-06-04"))
        self.assertAlmostEqual(key["book"]["day_pct"], -13.0, delta=0.1)

    def test_a_smaller_size_asked_for_before_the_brake_does_not_restart_the_desk(self):
        up = {"2026-06-03": 1.5, "2026-06-04": 1.5}
        box = Box(wiggle(flat(SIXTEEN, 220, "2025-12-01", {c: up for c in SIXTEEN[8:]}), "2026-06-02"))
        self.addCleanup(shutil.rmtree, box.root)
        box.list(MONDAY, LONGS, SHORTS)
        box.list("2026-06-08", LONGS, SHORTS)
        for day in ("2026-06-02", "2026-06-04"):
            self.assertEqual(box.run(at(day))[0], 0)
        box.write("ops/desk.json", json.dumps({**CONFIG, "epoch": 2, "side_pct": 5}))
        for day in ("2026-06-05", "2026-06-09"):  # it fell below the brake on the 4th
            self.assertEqual(box.run(at(day))[0], 0)
            self.assertEqual((box.key()["status"], box.key()["live"]["stopped"]), ("stopped", "2026-06-04"), day)
        self.assertEqual(os.listdir(os.path.join(box.root, "results", "desk_targets")), ["2026-06-01.json"])
        self.assertIn("It starts again with an epoch of 3 or more in ops/desk.json.", box.key()["notes"])
        box.write("ops/desk.json", json.dumps({**CONFIG, "epoch": 3, "side_pct": 5}))
        for now in (at("2026-06-09", 12), at("2026-06-10")):  # the list of that Monday, now that someone has decided
            self.assertEqual(box.run(now)[0], 0)
        self.assertEqual((box.key()["status"], box.key()["epoch"], box.key()["week"]), ("running", 3, "2026-06-08"))

    def test_what_is_held_is_marked_whatever_the_class_lists_say_by_then(self):
        """A pull request on Thursday takes two held names and one of the group out of the coins."""
        self.start()
        self.box.run(at("2026-06-04"))
        with tempfile.TemporaryDirectory() as folder:
            clean = os.path.join(folder, "clean")
            shutil.copytree(self.box.root, clean)
            self.box.write("research/outside/ls2_classes.json", json.dumps({
                "exclude": {"BTC": "the hedge", "ETH": "a benchmark", "C001": "a stablecoin after all"},
                "left_out": {"C004USDT": "a broken file"}}))
            self.box.write("data/binance_listings.csv", "symbol,underlying_type\n" + "".join(
                f"{c},{'EQUITY' if c == 'C009USDT' else 'COIN'}\n" for c in self.bars.close.columns))
            rows = [["C001", "C002"], ["C004", "C005"]]
            for root in (self.box.root, clean):
                box = copy.copy(self.box)
                box.root = root
                box.list("2026-06-08", *rows)
                for day in ("2026-06-06", "2026-06-09"):
                    code, said = box.run(at(day))
                    self.assertEqual(code, 0, said)
            for name in ("nav", "positions", "trades"):
                with open(os.path.join(clean, "results", f"desk_{name}.csv"), "rb") as handle:
                    self.assertEqual(self.box.read(f"results/desk_{name}.csv"), handle.read(), name)
        # and the new list goes by the new classes
        self.assertEqual([(d["symbol"], d["reason"]) for d in self.box.key()["planned"]["dropped"]],
                         [(c, "no Binance contract of it on file, or not a coin") for c in ("C001", "C004")])
        frozen = json.loads(self.box.read("results/desk_targets/2026-06-08.json"))
        self.assertFalse({"C001USDT", "C004USDT", "C009USDT"} & set(frozen["tradeable"]))

    def test_switched_off_after_the_freeze(self):
        """The switch acts from the next list on (§16 has no exit before the time), and the page says so."""
        self.start()
        self.box.write("ops/desk.json", json.dumps({**CONFIG, "enabled": False}))
        note = ("The desk is switched off in ops/desk.json, so no new list is taken. What is held or sized already runs to its "
                "exit.")
        self.box.list("2026-06-08", ["C001"], ["C002"])
        for day, status in (("2026-06-02", "waiting"), ("2026-06-03", "running"), ("2026-06-09", "running"),
                            ("2026-06-10", "flat")):
            self.assertEqual(self.box.run(at(day))[0], 0)
            key = self.box.key()
            self.assertEqual((key["status"], note in key["notes"]), (status, status != "flat"), day)
        self.assertEqual(os.listdir(os.path.join(self.box.root, "results", "desk_targets")), ["2026-06-01.json"])
        self.assertEqual([w["status"] for w in key["weeks"]], ["closed", "switched off"])

    def test_no_list_is_taken_before_the_book_is_marked_through_monday(self):
        """A brake that fires on Monday's close has to be seen before Tuesday's list is frozen."""
        self.start()
        self.box.list("2026-06-08", ["C001"], ["C002"])
        self.box.panel(changed(self.bars, funding=lambda f: f.loc.__setitem__((pd.Timestamp("2026-06-08"), "C001USDT"), np.nan)))
        code, said = self.box.run(at("2026-06-09", 3))
        self.assertEqual((code, "the book is not marked through Monday yet" in said), (75, True), said)
        self.assertEqual(self.box.run(at("2026-06-09", 6))[0], 0)
        self.assertTrue(os.path.exists(os.path.join(self.box.root, "results", "desk_targets", "2026-06-08.json")))

    def test_the_charge_is_replaced_on_file(self):
        self.start()
        hole = changed(self.bars, funding=lambda f: f.loc.__setitem__((pd.Timestamp("2026-06-04"), "C001USDT"), np.nan))
        self.box.panel(hole)
        self.box.run(at("2026-06-06"))
        key = self.box.key()
        c1 = next(p for p in key["positions"] if p["symbol"] == "C001")
        self.assertEqual((c1["flags"], c1["funding_estimated"]), (["funding missing on 1 day, charged at the median"], False))
        self.box.panel(self.bars)
        code, said = self.box.run(at("2026-06-06", 9))
        self.assertEqual((code, "FUNDED C001 2026-06-04" in said), (0, True), said)
        have = self.box.read("results/desk_nav.csv")
        for name in ("trades", "positions", "nav"):
            os.remove(os.path.join(self.box.root, "results", f"desk_{name}.csv"))
        self.box.run(at("2026-06-06"))
        self.assertEqual(self.box.read("results/desk_nav.csv"), have)

    def test_a_freeze_that_fails_still_marks_the_book(self):
        self.start()
        self.box.list("2026-06-08", ["C001"], ["C002"])

        def full(*a, **kw):
            raise OSError("No space left on device")
        code, said = self.box.run(at("2026-06-09"), write_result=full)
        self.assertEqual((code, "DESK-FREEZE OSError" in said, self.box.key()["as_of"]), (2, True, "2026-06-08"))
        self.assertEqual(self.box.run(at("2026-06-09", 9))[0], 0)

    def test_targets_written_after_the_close_are_not_used(self):
        self.start()
        path = "results/desk_targets/2026-06-01.json"
        got = json.loads(self.box.read(path))
        got.pop("provenance")
        got["frozen_at"] = "2026-06-03T00:00:00Z"
        self.box.write(path, json.dumps({**got, "provenance": {"payload_sha256": results_io.payload_sha256(got)}}))
        self.assertEqual(self.box.run(at("2026-06-05"))[0], 0)
        self.assertEqual((self.box.key()["status"], self.box.key()["notes"]),
                         ("waiting", ["The targets of 2026-06-01 were written after their entry close and are not used."]))

    def test_a_second_copy_and_missing_inputs(self):
        import fcntl
        os.makedirs(os.path.join(self.box.root, "ops", "locks"))
        with open(os.path.join(self.box.root, "ops", "locks", "desk.lock"), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(self.box.run(at("2026-06-02")), (75, "WAIT another desk_run.py is at work\n"))
        os.remove(os.path.join(self.box.root, "research", "outside", "ls2_classes.json"))
        code, said = self.box.run(at("2026-06-02"))
        self.assertEqual((code, said.startswith("DESK-REFUSED research/outside/ls2_classes.json is not there")), (3, True))

    def test_a_full_disk_leaves_the_old_files(self):
        self.start()
        self.box.run(at("2026-06-05"))
        before, real, calls = self.box.files(), os.fsync, []

        def full(fd):
            if os.path.isdir(f"/dev/fd/{fd}") or not os.fstat(fd).st_size:  # a folder has no bytes of its own to write
                return real(fd)
            calls.append(fd)
            if len(calls) == at_file:
                raise OSError("No space left on device")
            return real(fd)
        for at_file in (1, 2, 3, 4, 5):  # trades have no new row, so: positions, nav, the page's key, and the list of the three
            calls.clear()
            with mock.patch.object(dr.os, "fsync", full):
                code, said = self.box.run(at("2026-06-07"), stand=mock.Mock())  # which has a test of its own
            if at_file <= 4:
                self.assertEqual((code, said.startswith("DESK-REFUSED OSError"), len(calls)), (3, True, at_file), said)
                self.assertEqual(self.box.files(), before)
        self.assertEqual((code, len(calls)), (0, 4))
        self.assertFalse([name for name in self.box.files() if "desk_commit" in name or name.endswith(".next")])

    @unittest.skipUnless(hasattr(os, "fork"), "needs fork")
    def test_killed_at_any_point_the_next_run_ends_with_the_same_files(self):
        """The run of a Tuesday: it replaces a charge of Thursday by the funding that has come, which changes every row since,
        books a day, freezes a list and writes every file. It is killed before its first write to the disk, then before its
        second, and so on. The next run leaves what one run would have left."""
        self.start()
        self.box.panel(changed(self.bars, funding=lambda f: f.loc.__setitem__((pd.Timestamp("2026-06-04"), "C001USDT"), np.nan)))
        self.box.run(at("2026-06-08"))
        self.box.panel(self.bars)
        self.box.list("2026-06-08", ["C001", "C002"], ["C004", "C005"])
        self.box.write(STATE, "{}")
        start = self.box.root + "_start"
        shutil.copytree(self.box.root, start)
        self.addCleanup(shutil.rmtree, start)

        def desk_files():  # the targets without their stamp, which has the time of the real clock
            return {name: {**json.loads(text), "provenance": None} if "desk_targets" in name else text
                    for name, text in self.box.files().items()
                    if name.startswith(("results/desk", "dashboard")) or name.endswith(".next") or "desk_commit" in name}
        before = desk_files()
        self.assertEqual(self.box.run(at("2026-06-09"))[0], 0)
        want, seen, point = desk_files(), set(), 0
        while True:
            point += 1
            shutil.rmtree(self.box.root)
            shutil.copytree(start, self.box.root)
            child = os.fork()
            if not child:
                left = [point]

                def killed(real):
                    def call(*a, **kw):
                        left[0] -= 1
                        if not left[0]:
                            os._exit(9)
                        return real(*a, **kw)
                    return call
                try:
                    with mock.patch.multiple(os, replace=killed(os.replace), fsync=killed(os.fsync), remove=killed(os.remove)):
                        os._exit(self.box.run(at("2026-06-09"))[0])
                finally:
                    os._exit(99)
            code = os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
            if code == 0:
                break
            self.assertEqual(code, 9)
            now = desk_files()
            seen.add(sum(now.get(name) == want[name] != before.get(name) for name in want if "targets" not in name))
            self.assertEqual(self.box.run(at("2026-06-09"))[0], 0, point)
            self.assertEqual(desk_files(), want, point)
        self.assertGreater(point, 15)
        self.assertEqual(seen, {0, 1, 2, 3})  # it was also cut off between the files, with one or two of them in place

    def test_a_file_that_was_changed_after_the_cut_stops_the_renames(self):
        self.start()
        self.box.run(at("2026-06-05"))
        before = self.box.files()
        plan = {name: "0" * 64 for name in ("results/desk_nav.csv", "dashboard/keys/desk.json")}
        for name, text in ((dr.COMMIT, json.dumps(plan)), ("results/desk_nav.csv.next", "half"), (dr.COMMIT, "{"),
                           (dr.COMMIT, json.dumps({"ops/desk.json": "0" * 64})), ("ops/locks/desk_commit.json.next", "{")):
            self.box.write(name, text)
            self.assertEqual(self.box.run(at("2026-06-05"))[0], 0)
            self.assertEqual(self.box.files(), before, name)


class Standing(unittest.TestCase):
    """ops/desk_refused.json: what the health check posts once for an exit 2 or 3, however many hours it stands."""

    def setUp(self):
        self.box = Box(walk(12, 180, pd.Timestamp(MONDAY), seed=8, after=40))
        self.addCleanup(shutil.rmtree, self.box.root)
        self.box.list(MONDAY, ["C001", "C002", "C003"], ["C004", "C005", "C006"])

    def stands(self):
        path = os.path.join(self.box.root, "ops", "desk_refused.json")
        if not os.path.exists(path):
            return {}
        with open(path, encoding="utf-8") as handle:
            return {name: (row["since"], row["why"]) for name, row in json.load(handle).items()}

    def test_each_fault_stands_under_its_name_from_its_first_day(self):
        self.assertEqual((self.box.run(at("2026-06-02"))[0], self.stands()), (0, {}))
        good = self.box.read("ops/desk.json").decode()
        self.box.write("ops/desk.json", json.dumps({**CONFIG, "side_pct": 50}))
        for now in (at("2026-06-03"), at("2026-06-03", 9), at("2026-06-04")):
            self.assertEqual(self.box.run(now)[0], 2)
            self.assertEqual(self.stands(), {"config": ("2026-06-03", "ops/desk.json cannot be used: side_pct has to be above 0 "
                                                        "and at most 10, the pre-registered size")})
        book = "results/desk_nav.csv"
        kept = self.box.read(book).decode()
        self.box.write(book, kept.replace("running", "runing", 1).replace(",100.0,", ",101.0,", 1))
        self.assertEqual(self.box.run(at("2026-06-05"))[0], 3)
        both = self.stands()
        self.assertEqual(({name: row[0] for name, row in both.items()}), {"config": "2026-06-03", "book": "2026-06-05"})
        self.assertIn("the files on disk do not add up", both["book"][1])
        self.box.write(book, kept)
        self.box.write("ops/desk.json", good)
        with open(os.path.join(self.box.root, "ops", "locks", "desk.lock"), "a") as lock:  # another run: nothing is cleared by it
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual((self.box.run(at("2026-06-05")), len(self.stands())),
                             ((2, "WAIT another desk_run.py is at work; still refused: book, config\n"), 2))
        self.assertEqual((self.box.run(at("2026-06-05"))[0], self.stands()), (0, {}))

    def test_a_list_that_still_waits_late_on_tuesday(self):
        self.box.list("2026-06-08", ["C001"], ["C002"])
        self.assertEqual(self.box.run(at("2026-06-02"))[0], 0)
        self.assertEqual(self.box.run(at("2026-06-08"))[0], 0)
        os.remove(os.path.join(self.box.root, "results", "ls_ledger.csv"))
        for hours, want in ((8, 75), (16.9, 75), (17.9, 2), (23.9, 2)):
            code, said = self.box.run(at("2026-06-09", hours))
            self.assertEqual((code, "DESK-LATE" in said, "WAIT there is no list for 2026-06-08" in said), (want, want == 2, True))
        self.assertEqual(self.stands(), {"list": ("2026-06-09", "none yet for 2026-06-08, to be entered at 24:00 UTC: there is no "
                                                  "list for 2026-06-08; alt_ls_board.py exit 0: made nothing new")})
        self.assertEqual((self.box.run(at("2026-06-10"))[0], self.stands()), (0, {}))  # the week is missed, as the page says
        self.assertEqual(self.box.key()["status"], "missed")

    def test_a_list_that_cannot_be_sized_and_a_score_record_that_is_gone(self):
        with mock.patch.object(dr.dk, "freeze", side_effect=KeyError("beta")):
            self.assertEqual(self.box.run(at("2026-06-02"))[0], 2)
        self.assertEqual(self.stands(), {"list": ("2026-06-02", "it could not be sized: KeyError: 'beta'")})
        self.box.write("ops/results_ledger.jsonl", '{"path": "results/2026-06-01_ls2_score.json"}\n')
        self.assertEqual(self.box.run(at("2026-06-03"))[0], 2)
        self.assertEqual(self.stands(), {"score_record": ("2026-06-03", "results/2026-06-01_ls2_score.json was written and is "
                                                          "gone.")})

    def test_a_damaged_or_unwritable_file_stops_nothing(self):
        self.box.write("ops/desk.json", "{")
        for text in ("{", "[]", '{"config": 3, "x": {"why": "old"}}'):
            self.box.write("ops/desk_refused.json", text)
            self.assertEqual(self.box.run(at("2026-06-03"))[0], 2)
            self.assertEqual({name: row[0] for name, row in self.stands().items()}, {"config": "2026-06-03"})
        real = dr._write

        def full(path, data):
            if "desk_refused" in path:
                raise OSError(28, "No space left on device")
            return real(path, data)
        os.remove(os.path.join(self.box.root, "ops", "desk_refused.json"))
        with mock.patch.object(dr, "_write", full):
            self.assertEqual(self.box.run(at("2026-06-04"))[0], 2)  # the exit code and the printed line are still there
        with mock.patch.object(dr.os, "replace", side_effect=OSError(28, "No space left on device")):
            dr.stand(self.box.root, {"config": "why"}, "2026-06-04")
        self.assertEqual([name for name in self.box.files() if name.endswith(".next")], [])


class Look(unittest.TestCase):
    """--check, the look on the day before a list."""

    def setUp(self):
        self.bars = walk(12, 180, pd.Timestamp(MONDAY), seed=8, after=40)
        self.box = Box(self.bars)
        self.addCleanup(shutil.rmtree, self.box.root)
        self.box.list("2026-05-25", ["C001", "C002", "C003"], ["C004", "C005", "C006"])

    def state(self, day, done=True):
        self.box.write(STATE, json.dumps({"day": day, "done": done, "tries": {}, "gaps": [], "at": ""}))

    def look(self, now, **patches):
        """(exit code, {the first word of a line: the line}); the root has to be the same afterwards, to the byte and the second."""
        def everything():
            return {os.path.join(at_, f): (os.stat(os.path.join(at_, f)).st_mtime_ns, os.path.getsize(os.path.join(at_, f)))
                    for at_, folders, files in os.walk(self.box.root) for f in [*folders, *files]}
        before, out = everything(), io.StringIO()
        with mock.patch.multiple(dr, **patches) if patches else contextlib.nullcontext(), contextlib.redirect_stdout(out):
            code = dr.main(["--check"], clock=lambda: now, root=self.box.root)
        self.assertEqual(everything(), before)
        return code, {line.split()[0]: line for line in out.getvalue().splitlines()}

    def test_the_day_before(self):
        self.state("2026-05-31")
        code, said = self.look(at(MONDAY, 10))
        self.assertEqual(code, 0, said)
        self.assertEqual(list(said), ["CHECK", "config", "rule", "book", "panel", "coins", "holes", "list", "trial", "run"])
        n = len(ls.tradeable(self.bars, "2026-05-31"))
        self.assertEqual(said["config"], "config   switched on, epoch 1, 10% of the book a side, brake at 10%")
        self.assertEqual(said["rule"], "rule     ALT_LS, label failed_history; LS2 is not scored yet")
        self.assertEqual(said["book"], "book     not started")
        self.assertEqual(said["panel"], "panel    last whole day 2026-05-31: 12 contracts have its bar; none with one in the week "
                                        "before lack it; the append is done through 2026-05-31")
        self.assertEqual(said["coins"], f"coins    {n} tradeable on it, {n} of them eligible (funding too); none lack funding")
        self.assertEqual(said["holes"], f"holes    none of {n} are lost to missing daily bars alone")
        self.assertEqual(said["list"], "list     one of 2026-05-31 could be frozen; the next is of Monday 2026-06-01, frozen on "
                                       "Tuesday 2026-06-02, entered at its close")
        self.assertRegex(said["trial"], r"^trial    the list of 2026-05-25 sized on 2026-05-31: 3 long, 3 short, BTC hedge "
                                        r"[+-]\d\.\d\d% of the book; none left out$")
        self.assertRegex(said["run"], r"^run      \d+\.\d s, \d+ MB at the peak$")
        self.assertFalse(os.path.exists(os.path.join(self.box.root, "ops", "locks")))

    def test_on_the_tuesday_and_beside_a_run(self):
        self.state(MONDAY)
        self.box.list(MONDAY, ["C001"], ["C004"])
        os.makedirs(os.path.join(self.box.root, "ops", "locks"))
        with open(os.path.join(self.box.root, "ops", "locks", "desk.lock"), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)  # the run that the scheduler started
            code, said = self.look(at("2026-06-02"))
        self.assertEqual((code, said["list"]), (0, "list     one of 2026-06-01 could be frozen; the next is of Monday 2026-06-01, "
                                                   "frozen on Tuesday 2026-06-02, entered at its close, and its rows are on file"))
        self.assertFalse(os.path.exists(os.path.join(self.box.root, "ops", "made")))  # and no list maker was started
        self.box.run(at("2026-06-02"))
        self.assertIn("entered at its close, and it is frozen", self.look(at("2026-06-02"))[1]["list"])
        self.box.run(at("2026-06-04"))
        self.assertEqual(self.look(at("2026-06-04"))[1]["book"], "book     booked through 2026-06-03, running")

    def test_what_is_missing_is_counted_and_named(self):
        days = slice(pd.Timestamp("2026-05-14"), pd.Timestamp("2026-05-20"))
        frames = ("close", "high", "low", "volume_usd", "funding")
        got = changed(self.bars, **dict.fromkeys(frames, lambda f: f.loc.__setitem__((days, ["C001USDT", "C004USDT"]), np.nan)))
        got = changed(got, funding=lambda f: f.loc.__setitem__((slice("2026-05-28", None), "C002USDT"), np.nan),
                      close=lambda f: f.loc.__setitem__((pd.Timestamp("2026-05-31"), "C009USDT"), np.nan))
        self.box.panel(got)
        self.state("2026-05-31")
        code, said = self.look(at(MONDAY, 10))
        self.assertEqual(code, 75)
        self.assertIn("1 with one in the week before lack it (C009)", said["panel"])
        self.assertIn("1 lack funding (C002)", said["coins"])
        self.assertRegex(said["holes"], r"^holes    2 of \d+ are lost to missing daily bars alone \(C001, C004\)$")
        self.assertIn("one of 2026-05-31 would have to wait: days are missing from the bars of 2 of 11 contracts", said["list"])
        self.assertIn("2 left out: C001 (7 of its daily bars are not on file, the first of 2026-05-14 and the last of 2026-05-20); "
                      "C004 (", said["trial"])
        self.state("2026-05-30")  # the append has not got to Sunday: half of it is written
        half = changed(self.bars, close=lambda f: f.loc.__setitem__((pd.Timestamp("2026-05-31"), slice("C006USDT", None)), np.nan))
        self.box.panel(half)
        self.assertIn("last whole day 2026-05-30, which is not yesterday (2026-05-31): 12 contracts", self.look(at(MONDAY, 1))[1][
            "panel"])

    def test_what_stands_in_the_way(self):
        self.state("2026-05-31")
        for change, code, word, want in (
                ({"enabled": False}, 75, "list", "none will be taken: the desk is switched off; the next is of Monday 2026-06-01"),
                ({"first_rule": None}, 75, "list", "none will be taken: there is no rule to hold;"),
                ({"side_pct": 50}, 2, "DESK-CONFIG", "side_pct has to be above 0"),
                ({"side_pct": 50}, 2, "list", "none will be taken: ops/desk.json or the score record cannot be used;")):
            self.box.write("ops/desk.json", json.dumps({**CONFIG, **change}))
            got, said = self.look(at(MONDAY, 10))
            self.assertEqual((got, want in said[word]), (code, True), said)
        self.box.write("ops/desk.json", json.dumps(CONFIG))
        with mock.patch.object(dr.dk, "freeze", side_effect=KeyError("beta")):
            code, said = self.look(at(MONDAY, 10))
        self.assertEqual((code, said["trial"]), (2, "trial    DESK-FREEZE KeyError: 'beta'"))
        os.remove(os.path.join(self.box.root, "results", "ls_ledger.csv"))
        self.assertEqual(self.look(at(MONDAY, 10))[1]["trial"], "trial    no earlier list of ALT_LS to size")
        os.remove(os.path.join(self.box.root, "research", "outside", "ls2_classes.json"))
        code, said = self.look(at(MONDAY, 10))
        self.assertEqual((code, "ls2_classes.json is not there" in said["DESK-REFUSED"]), (3, True))

    def test_a_run_that_is_renaming_its_files(self):
        self.state("2026-05-31")
        real, calls = dr.open_book, []

        def halfway(root):
            calls.append(1)
            if len(calls) < 3:
                raise dr.Refused("the files on disk do not add up")
            return real(root)
        with mock.patch.object(dr.time, "sleep") as sleep:
            self.assertEqual((self.look(at(MONDAY, 10), open_book=halfway)[0], sleep.call_count), (0, 2))
            calls[:] = [1] * -9
            code, said = self.look(at(MONDAY, 10), open_book=mock.Mock(side_effect=dr.Refused("the files do not add up")))
        self.assertEqual((code, said["DESK-REFUSED"]), (3, "DESK-REFUSED the files do not add up"))


class Score(unittest.TestCase):
    """The LS2 record, its list and the change of rule, with real stamps in a real repository."""

    def setUp(self):
        self.box = Box(walk(12, 180, pd.Timestamp(MONDAY), seed=8, after=40))
        self.addCleanup(shutil.rmtree, self.box.root)
        self.box.write("scripts/ls2_run.py", "open('ops/made', 'a').write('ls2\\n')\n")
        for args in (("init", "-q"), ("add", "scripts"),
                     ("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "scripts")):
            subprocess.run(["git", *args], cwd=self.box.root, check=True)

    def score(self, three, funding, day):
        periods = [{"name": "early", "weeks": 100, "mean_pct": 0.1, "t": 0.5}]
        return results_io.write_result("ls2_score", {"books": [{"id": "three", "verdict": three, "periods": periods},
                                                               {"id": "funding", "verdict": funding, "periods": []}]},
                                       inputs=["results"], date=day, root=self.box.root,
                                       argv0=os.path.join(self.box.root, "scripts", "ls2_run.py"))

    def test_the_rule_changes_with_the_newest_record_that_verifies(self):
        self.box.list(MONDAY, ["C001", "C002"], ["C004", "C005"])
        self.assertEqual(self.box.run(at("2026-06-02"))[0], 0)
        self.score("NOT PROVEN", "FAIL", "2026-06-04")
        self.score("FAIL", "FAIL", "2026-06-05")
        later = "results/2026-06-05_ls2_score.json"
        self.box.write(later, self.box.read(later).decode().replace('"FAIL"', '"PASS"'))  # edited by hand: not used
        self.box.list("2026-06-08", ["C001", "C007"], ["C004", "C008"])  # the board's list is not asked any more
        more = {"book": "three", "rank": "2"}
        self.box.list("2026-06-08", ["C002USDT", "C007USDT"], ["C005USDT", "C008USDT"], name="ls2_ledger.csv", **more)
        self.box.list("2026-06-08", ["C003USDT"], ["C009USDT"], name="ls2_ledger.csv", **{**more, "book": "funding"})
        code, said = self.box.run(at("2026-06-09"))
        self.assertEqual(code, 0, said)
        key = self.box.key()
        self.assertEqual((key["status"], key["rule"], key["label"], key["epoch"]), ("running", "ALT_LS", "failed_history", 1))
        self.assertIn("2026-06-05_ls2_score.json does not verify and is not used: payload edited after it was written.",
                      key["notes"])
        self.assertIn("A new epoch opens at the Tue 9 Jun close: the book held now leaves in full, and the index starts again "
                      "at 100.", key["notes"])
        planned = key["planned"]["trades"]
        self.box.run(at("2026-06-11"))
        # the page had every fill of that close: two accounts, so a name in both leaves the one and enters the other in full
        fills = [t for t in dr.read_rows(os.path.join(self.box.root, "results", "desk_trades.csv"), dk.TRADE_FIELDS)
                 if t["date"] == "2026-06-09"]
        self.assertEqual([(t["symbol"], t["action"], t["to_pct"]) for t in planned],
                         [(t["symbol"], t["action"], dk.figure(t["to_pct"])) for t in fills])
        self.assertEqual([t["symbol"] for t in planned].count("C002"), 2)
        for have, want in zip(planned, fills):
            self.assertAlmostEqual(have["from_pct"], want["from_pct"], delta=0.2)  # one more day's drift
        key = self.box.key()
        self.assertEqual((key["rule"], key["label"], key["epoch"], key["headline"]),
                         ("LS2_THREE", "not_proven", 2, "This rule is not proven."))
        self.assertEqual([p["symbol"] for p in key["positions"]], ["C002", "C007", "C005", "C008"])
        self.assertEqual(key["positions"][0]["reason"], "2nd highest by three rankings averaged.")
        self.assertEqual(key["history"]["periods"], [{"name": "early", "weeks": 100, "mean_pct": 0.1, "t": 0.5}])
        self.assertEqual(key["nav"]["date"][0], "2026-06-09")
        self.assertFalse(os.path.exists(os.path.join(self.box.root, "ops", "made")))

    def test_both_failed_and_the_ls2_maker(self):
        self.score("FAIL", "PASS", "2026-06-01")
        code, said = self.box.run(at("2026-06-02"))
        self.assertEqual((code, self.box.read("ops/made")), (75, b"ls2\n"), said)
        os.remove(os.path.join(self.box.root, "results", "2026-06-01_ls2_score.json"))
        os.remove(os.path.join(self.box.root, "ops", "results_ledger.jsonl"))  # as if nothing had been scored
        self.box.list(MONDAY, ["C001", "C002"], ["C004", "C005"])
        self.assertEqual(self.box.run(at("2026-06-02"))[0], 0)
        self.score("FAIL", "FAIL", "2026-06-04")
        self.box.run(at("2026-06-09"))
        self.assertEqual(self.box.key()["status"], "running")  # until its exit
        self.assertEqual(self.box.run(at("2026-06-10"))[0], 0)
        key = self.box.key()
        self.assertEqual((key["status"], key["status_text"], key["rule"], key["label"], key["positions"], key["live"]["missed"]),
                         ("flat", "Flat: both LS2 books failed their history test.", None, None, [], 0))

    def test_a_tuesday_is_flat_only_from_the_verdict_on(self):
        """The box was down for two Tuesdays, and LS2 failed between them: the first was missed, the second was flat."""
        self.box.list(MONDAY, ["C001", "C002"], ["C004", "C005"])
        self.assertEqual(self.box.run(at("2026-06-02"))[0], 0)
        self.score("FAIL", "FAIL", "2026-06-12")
        self.assertEqual(self.box.run(at("2026-06-18"))[0], 0)
        key = self.box.key()
        self.assertEqual([(w["week"], w["status"]) for w in key["weeks"]],
                         [("2026-06-01", "closed"), ("2026-06-08", "missed"), ("2026-06-15", "flat")])
        self.assertEqual((key["live"]["weeks"], key["live"]["missed"], key["status"]), (1, 1, "flat"))

    def test_a_record_without_verdicts(self):
        results_io.write_result("ls2_score", {"books": []}, inputs=["results"], date="2026-06-01", root=self.box.root,
                                argv0=os.path.join(self.box.root, "scripts", "ls2_run.py"))
        self.box.list(MONDAY, ["C001", "C002"], ["C004", "C005"])
        code, said = self.box.run(at("2026-06-02"))
        self.assertEqual((code, "DESK-CONFIG the LS2 score record cannot be used: the score record does not give" in said),
                         (2, True), said)

    def test_a_score_record_that_cannot_be_used_does_not_bring_the_old_rule_back(self):
        """The record, its line in the ledger, or both are lost. The desk holds what it has, takes no list and says so."""
        self.score("PASS", "FAIL", "2026-06-01")
        more = {"book": "three", "rank": "2"}
        self.box.list(MONDAY, ["C002USDT", "C007USDT"], ["C005USDT", "C008USDT"], name="ls2_ledger.csv", **more)
        self.assertEqual(self.box.run(at("2026-06-02"))[0], 0)
        self.assertEqual(self.box.run(at("2026-06-08"))[0], 0)
        self.box.list("2026-06-08", ["C001", "C002"], ["C004", "C005"])
        self.box.list("2026-06-08", ["C003USDT", "C007USDT"], ["C005USDT", "C008USDT"], name="ls2_ledger.csv", **more)
        record, ledger = "results/2026-06-01_ls2_score.json", "ops/results_ledger.jsonl"
        kept = {name: self.box.read(name) for name in (record, ledger)}
        for gone, why in (((ledger,), "2026-06-01_ls2_score.json does not verify and is not used: no matching line in "),
                          ((record,), f"{record} was written and is gone."),
                          ((record, ledger), "a frozen week holds an LS2 rule, and results has no score record.")):
            for name in gone:
                os.remove(os.path.join(self.box.root, name))
            code, said = self.box.run(at("2026-06-09"))
            self.assertEqual((code, f"DESK-CONFIG the LS2 score record cannot be used: {why}" in said), (2, True), said)
            key = self.box.key()
            self.assertEqual((key["status"], key["rule"], key["as_of"], len(key["positions"])),
                             ("running", "LS2_THREE", "2026-06-08", 4))
            self.assertTrue(key["notes"][0].startswith(f"The LS2 score record cannot be used ({why}"), key["notes"])
            self.assertTrue(key["notes"][0].endswith("): no new list is taken until it is back as it was written."))
            self.assertEqual(os.listdir(os.path.join(self.box.root, "results", "desk_targets")), ["2026-06-01.json"])
            for name in gone:
                self.box.write(name, kept[name].decode())
        self.assertEqual(self.box.run(at("2026-06-09"))[0], 0)
        self.assertEqual(json.loads(self.box.read("results/desk_targets/2026-06-08.json"))["rule"], "LS2_THREE")


class NothingElse(unittest.TestCase):
    def test_no_network_module_and_no_key(self):
        """Everything the script brings in, not only what it names. results_io takes the host's name from socket."""
        code = ("import sys; sys.path[:0] = ['.', 'scripts']; import desk_run; from regime_tester import ls_core; "
                "ls_core._script('universe_rank'); print(*sorted(sys.modules))")
        got = subprocess.run([sys.executable, "-c", code], cwd=REPO, capture_output=True, text=True, check=True).stdout.split()
        net = {"ssl", "http.client", "http.server", "urllib.request", "urllib3", "requests", "httpx", "aiohttp", "websocket",
               "websockets",
               "ftplib", "smtplib", "telnetlib", "asyncio", "http_get", "rate_budget", "append_panel_xs", "ccxt"}
        self.assertEqual(net & set(got), set())
        for name in ("scripts/desk_run.py", "regime_tester/desk.py"):
            with open(os.path.join(REPO, name), encoding="utf-8") as handle:
                text = handle.read()
            tree = ast.parse(text)
            named = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names} | {
                n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
            self.assertEqual(named & {"socket", "http", "urllib", "ssl", "requests", "asyncio"}, set())
            for word in ("environ", "getenv", "API_KEY", "TOKEN", "dotenv"):
                self.assertNotIn(word, text)

    def test_from_the_command_line(self):
        """The script itself, with the real clock and the real writer, in a root of its own; off, so any weekday will do."""
        box = Box(walk(3, 10, pd.Timestamp(MONDAY), seed=1, after=0), {**CONFIG, "enabled": False})
        self.addCleanup(shutil.rmtree, box.root)
        for folder in ("scripts", "regime_tester"):
            shutil.copytree(os.path.join(REPO, folder), os.path.join(box.root, folder), dirs_exist_ok=True,
                            ignore=lambda at_, names: [n for n in names if not n.endswith(".py")])
        got = subprocess.run([sys.executable, "scripts/desk_run.py"], cwd=box.root, capture_output=True, text=True)
        self.assertEqual((got.returncode, got.stdout, got.stderr), (0, "DESK not started: flat, rule ALT_LS\n", ""))
        self.assertEqual(box.key()["status_text"], "Flat: the desk is switched off in ops/desk.json.")
        box.write("ops/desk.json", "{")
        got = subprocess.run([sys.executable, "scripts/desk_run.py"], cwd=box.root, capture_output=True, text=True)
        self.assertEqual((got.returncode, got.stdout[:11]), (2, "DESK-CONFIG"))

    def test_the_engine_writes_nothing(self):
        with open(dk.__file__, encoding="utf-8") as handle:
            tree = ast.parse(handle.read())
        calls = [n.func for n in ast.walk(tree) if isinstance(n, ast.Call)]
        called = {f.id for f in calls if isinstance(f, ast.Name)} | {f"a.{f.attr}" for f in calls if isinstance(f, ast.Attribute)}
        self.assertEqual(called & {"open", "a.write", "a.to_csv", "a.now", "a.utcnow", "a.today", "a.run", "a.dump"}, set())

    def test_no_dollar_size_anywhere(self):
        for name in ("scripts/desk_run.py", "regime_tester/desk.py", "ops/desk.json", "tests/fixtures/desk_key.json",
                     "tests/fixtures/ls2_key.json"):
            with open(os.path.join(REPO, name), encoding="utf-8") as handle:
                self.assertNotRegex(handle.read(), r"\$\s?\d")


# ---------------------------------------------------------------- the two fixtures
BOARD = {"history": {"periods": {  # the three figures of the board's history test as section 15 states them, weeks beside them
    "train": {"weeks": 38, "spread_mean": -0.0025, "spread_t": -0.22},
    "validation": {"weeks": 79, "spread_mean": 0.0019, "spread_t": 0.18},
    "test": {"weeks": 49, "spread_mean": 0.0168279, "spread_t": 0.45, "spread_hit": 25 / 48, "best_week": 1.4235909,
             "spread_raw_mean": -0.0024156}}}}
SCORED = {"books": [{"id": "three", "periods": [{"name": "to Jun 2024", "weeks": 182, "mean_pct": 0.41, "t": 1.9},
                                                {"name": "Jul 2024 to Dec 2025", "weeks": 79, "mean_pct": 0.28, "t": 1.1},
                                                {"name": "2026", "weeks": 49, "mean_pct": 0.12, "t": 0.3}]}]}


def past(rule):
    return dk.history(rule, BOARD, SCORED)


def fixture_week(rule="ALT_LS", verdict=None, until="2026-12-25"):
    """(desk, bars): the accounting fixture of the build spec as the week of 2026-12-21. CCC, a third coin of the list, makes
    the group's mean -0.5% and then +1.0%."""
    btc, beta = [100000.0, 100000.0, 102000.0, 99960.0], {"AAA": 1.2, "BBB": 0.8, "CCC": 1.0}
    paths = {"AAA": [10, 10, 10.8, 10.4], "BBB": [4, 4, 3.8, 4.6], "CCC": [7.0, 7.0]}
    for n, mean in ((2, -0.005), (3, 0.010)):
        r_btc = btc[n] / btc[n - 1] - 1
        others = sum(paths[c][n] / paths[c][n - 1] - 1 - beta[c] * r_btc for c in ("AAA", "BBB"))
        paths["CCC"].append(paths["CCC"][-1] * (1 + 3 * mean - others + beta["CCC"] * r_btc))
    got = bars({f"{c}USDT": v for c, v in paths.items()}, btc, pd.Timestamp("2026-12-21"),
               btc_funding=[0.0001, 0.0001, 0.0003, 0.0001],
               funding={"AAAUSDT": [0.001, 0.001, 0.0010, 0.0012], "BBBUSDT": [-0.002, -0.002, -0.0020, -0.0030],
                        "CCCUSDT": [0.0001] * 4})
    why = {"AAA": "Up 71% against BTC in 30 days, strongest of 62.", "BBB": "Down 54% against BTC in 30 days, 2nd weakest of 62."}
    if rule != "ALT_LS":
        why = {"AAA": "Highest by three rankings averaged.", "BBB": "2nd lowest by three rankings averaged."}

    def place(c, side, w, b, g):
        return {"symbol": c, "contract": f"{c}USDT", "side": side, "reason": why[c], "weight_pct": w, "beta": b, "gamma": g,
                "s": 0.05}
    week = dk.Targets({"schema": 1, "week": "2026-12-21", "entry_date": "2026-12-22", "exit_date": "2026-12-29",
                       "frozen_at": "2026-12-22T01:50:00Z",
                       "epoch": 1, "rule": rule, "verdict": verdict, "config": dict(CONFIG), "listed": 3, "hedge_pct": -0.5,
                       "positions": [place("AAA", "long", 1.25, 1.2, 1.1), place("BBB", "short", -1.25, 0.8, 1.4)],
                       "dropped": [{"symbol": "DDD", "side": "long", "reason": "its 30-day volume is below the floor"}],
                       "tradeable": {"AAAUSDT": {"beta": 1.2, "adv": 150e6}, "BBBUSDT": {"beta": 0.8, "adv": 20e6},
                                     "CCCUSDT": {"beta": 1.0, "adv": 50e6}}})
    return held(got, [week], until), got


def running_key(rule="ALT_LS", verdict=None):
    desk, got = fixture_week(rule, (verdict or {}).get("three"))
    return dk.page(desk, got, at("2026-12-25", 6.6361), rule, verdict, CONFIG, past)


def desk_cases():
    """One key per state of the desk, made by the desk itself from invented prices."""
    three = {v: {"three": v, "funding": "FAIL"} for v in ("PASS", "NOT PROVEN")}
    out = {"waiting": dk.page(dk.Desk({}), None, at("2026-12-21", 6.6), "ALT_LS", None, CONFIG, past),
           "waiting_for_ls2": dk.page(dk.Desk({}), None, at("2026-12-21", 6.6), None, None, {**CONFIG, "first_rule": None}, past),
           "running": running_key(), "running_not_proven": running_key("LS2_THREE", three["NOT PROVEN"]),
           "running_on_trial": running_key("LS2_THREE", three["PASS"])}

    first = "2026-12-21"
    down = {"2027-01-07": 1.4, "2027-01-08": 1.25, "2027-01-09": 1.3}  # every short, three days in a row
    got = wiggle(flat(SIXTEEN, 260, "2026-06-01", {c: down for c in SIXTEEN[8:]}), "2027-01-06", seed=3)
    got = changed(got, funding=lambda f: (f.__setitem__(slice(None), 0.0002),
                                          f.loc.__setitem__((pd.Timestamp("2026-12-30"), "N01USDT"), np.nan)),
                  close=lambda f: f.loc.__setitem__((pd.Timestamp("2026-12-30"), "N12USDT"), np.nan))
    weeks = [target(got, first, LONGS, SHORTS), target(got, shift(first, 7), LONGS[1:] + ["XYZ"], SHORTS),
             target(got, shift(first, 14), LONGS, SHORTS)]
    page = lambda desk, now, rule="ALT_LS", verdict=None: dk.page(desk, got, now, rule, verdict, CONFIG, past)  # noqa: E731
    out["frozen"] = page(dk.Desk({first: weeks[0]}), at("2026-12-22", 1.85))
    desk = held(got, weeks[:1], "2026-12-29")
    desk.weeks[weeks[1].week] = weeks[1]
    out["running_with_next_list"] = page(desk, at("2026-12-29", 1.85))
    out["running_with_flags"] = page(held(got, None, "2026-12-31", desk=desk), at("2026-12-31", 6.6))
    out["missed"] = page(held(got, weeks[:1], "2026-12-31"), at("2026-12-31", 6.6))
    out["flat"] = page(held(got, weeks[:1], "2026-12-31", idle=lambda day: "flat"), at("2026-12-31", 6.6), None,
                       {"three": "FAIL", "funding": "FAIL"})
    out["missed_and_the_rule_changed"] = page(held(got, weeks[:1], "2026-12-31"), at("2026-12-31", 6.6), "LS2_THREE", three["PASS"])
    desk = held(got, weeks[:1], "2027-01-05")  # one rule's record, and the first list of another
    desk.weeks["2027-01-04"] = target(got, "2027-01-04", LONGS, SHORTS, rule="LS2_THREE", epoch=2, verdict="PASS")
    out["missed_then_a_list_of_another_rule"] = page(desk, at("2027-01-05", 1.85), "LS2_THREE", three["PASS"])
    holes = changed(got, close=lambda f: f.loc.__setitem__((slice(pd.Timestamp("2026-12-01"), pd.Timestamp("2026-12-05")),
                                                            ["N07USDT", "N15USDT"]), np.nan))
    out["frozen_without_the_coins_that_lack_bars"] = page(dk.Desk({first: target(holes, first, LONGS, SHORTS)}),
                                                          at("2026-12-22", 16.85))
    desk = held(got, weeks, "2027-01-10")
    out["stopped_leaving"] = page(desk, at("2027-01-10", 6.6))
    out["stopped"] = page(held(got, None, "2027-01-13", desk=desk), at("2027-01-13", 6.6))

    names, length = [f"N{i:02d}USDT" for i in range(4)], 140 + 7 * 27 + 12
    moves = np.random.default_rng(1).normal(0, 0.01, (length, 4))
    moves[140:, :2] += 0.006
    steady = bars({c: 10 * np.cumprod(1 + moves[:, i]) for i, c in enumerate(names)}, np.full(length, 5e4),
                  pd.Timestamp(shift(first, -140)), volume=2e8)
    end = shift(first, 7 * 26 + 5)
    for case, verdict in (("running_confirmed", "PASS"), ("running_confirmed_not_proven", "NOT PROVEN")):
        weeks = [target(steady, shift(first, 7 * n), ["N00", "N01"], ["N02", "N03"], rule="LS2_THREE", verdict=verdict)
                 for n in range(27)]
        out[case] = dk.page(held(steady, weeks, end), steady, at(end, 6.6), "LS2_THREE", three[verdict], CONFIG, past)
    return out


def ls2_cases():
    """One key per stage of the study, in the shape of the build spec's section 7. Every figure is invented."""
    def texts(t, recent, year, weeks, coin, alpha):
        return [f"t after costs of at least 3.6 over all weeks: {t:.2f}",
                f"t after costs of at least 2 since July 2024: {recent:.2f}",
                f"Mean above zero in 2026: {year:+.2f}% a week",
                f"Mean above zero without the best 3 weeks: {weeks:+.2f}%, and without the "
                f"best coin: {coin:+.2f}%", f"t of at least 2 for what BTC and the alts as a group do not explain: {alpha:.2f}"]

    def book(id_, name, verdict, ok, mean, t, sd, split, periods, rest):
        return {"id": id_, "name": name, "verdict": verdict, "mean_pct": mean,
                "ci_pct": [round(mean - 2 * mean / t, 3), round(mean + 2 * mean / t, 3)], "t": t,
                "sharpe": round(mean / sd * 52 ** 0.5, 2), "sd_pct": sd, "worst_week_pct": round(-4 * sd, 1),
                "cost_pct": -split["costs"],
                "periods": [{"name": n, "weeks": w, "mean_pct": m, "t": x} for (n, w), (m, x) in zip(
                    (("to Jun 2024", 182), ("Jul 2024 to Dec 2025", 79), ("2026", 49)), periods)],
                "conditions": [{"text": text, "ok": met} for text, met in zip(texts(t, rest[0], periods[2][0], *rest[1:]), ok)],
                "split": split, "quintiles_pct": [-0.45, -0.2, -0.05, 0.1, 0.25]}

    def split(long_group, long_pick, short_group, short_pick, btc, funding, costs):
        return dict(zip(dk.PARTS, (long_group, long_pick, short_group, short_pick, btc, funding, costs)))
    three = {"PASS": ([True] * 5, 0.92, 4.4, 3.7, split(-0.3, 0.75, 0.3, 0.55, 0.02, -0.15, -0.25),
                      ((1.0, 3.6), (0.85, 2.1), (0.74, 1.4)),
                      (2.5, 0.81, 0.88, 4.1)),
             "NOT PROVEN": ([False, False, True, True, True], 0.34, 1.7, 3.6, split(-0.3, 0.4, 0.3, 0.4, 0.0, -0.21, -0.25),
                            ((0.41, 1.5), (0.28, 0.7), (0.17, 0.3)),
                            (0.8, 0.21, 0.3, 2.1)),
             "FAIL": ([False, False, False, False, False], -0.21, -1.1, 3.5, split(-0.3, 0.1, 0.3, 0.15, -0.01, -0.2, -0.25),
                      ((0.05, 0.2), (-0.45, -1.2), (-0.79, -1.2)),
                      (-1.7, -0.33, -0.25, -0.9))}
    funding = ([False, False, False, False, False], -0.12, -0.6, 3.4, split(-0.3, 0.0, 0.3, 0.0, 0.0, 0.13, -0.25),
               ((0.1, 0.4), (-0.38, -0.9), (-0.52, -0.8)),
               (-1.2, -0.24, -0.16, -0.4))
    gates = [{"name": name, "ok": True, "detail": detail} for name, detail in (
        ("Data", "310 of 312 Mondays count, 812 contracts"),
        ("Look-ahead", "20 random Mondays: nothing decided at the close depends on a later bar"),
        ("Placebo", "2,000 random rankings: 4.9% beyond 1.96 before costs, none beyond 3.6 after them"),
        ("Planted edge", "one point a name moves the weekly mean by +2.000 points, and by 0.000 when planted before or after"))]
    empty = {"schema": 1, "as_of": "2026-12-20", "stage": "data", "data": {"done": 410, "total": 820}, "gates": [], "weeks": None,
             "first_week": None,
             "last_week": None, "bar": 3.6, "held_by_desk": None, "books": [], "singles": []}
    full = {**empty, "as_of": "2026-12-28", "stage": "gates_passed", "data": {"done": 820, "total": 820}, "gates": gates}
    refused, unrun = "14 contracts are missing and not named in ls2_classes.json", "not run: the data gate failed"
    out = {"data_not_started": {**empty, "data": {"done": None, "total": None}}, "data": empty,
           "data_refused": {**empty, "data": full["data"], "gates": [{"name": "Data", "ok": False, "detail": refused}]},
           "gates_passed": full,
           "gates_failed": {**full, "stage": "gates_failed", "gates": [
               *gates[:2],
               {"name": "Placebo", "ok": False, "detail": "11.2% of the random rankings are beyond 1.96, and at most 9% may be"},
               gates[3]]},
           "gates_failed_on_data": {**full, "stage": "gates_failed", "gates": [
               {"name": "Data", "ok": False, "detail": refused}, *({**one, "ok": None, "detail": unrun} for one in gates[1:])]}}
    for verdict, figures in three.items():
        out[f"scored_{verdict.lower().replace(' ', '_')}"] = {
            **full, "stage": "scored", "weeks": 310, "first_week": "2021-01-04", "last_week": "2026-12-07",
            "held_by_desk": None if verdict == "FAIL" else "three",
            "books": [book("three", "Three signals", verdict, *figures), book("funding", "Funding alone", "FAIL", *funding)],
            "singles": [{"name": "Low volatility", "mean_pct": 0.31, "t": 1.4},
                        {"name": "Listing age", "mean_pct": 0.12, "t": 0.6}]}
    return out


ABOUT = ("Test data for the page and the alerts. Coins and prices are invented and no figure is a real result, except the three "
         "past means of the first rule, which LS2_PREREG.md states. Written by tests/test_desk.py --fixtures; each entry of "
         "cases is one whole key.")


def fixture_files():
    return {"desk_key.json": {"about": ABOUT, "cases": desk_cases()}, "ls2_key.json": {"about": ABOUT, "cases": ls2_cases()}}


N, S, B, L = "number", "text", "yes or no", "list"  # what a field of the shapes below may hold; None is allowed where "?" follows
SPLIT = {part: "number?" for part in (*dk.PARTS, "total")}
DESK = {
    "schema": N, "as_of": "text?", "written_at": S, "status": S, "status_text": S, "epoch": N, "rule": "text?", "week": "text?",
    "entry_date": "text?",
    "exit_date": "text?", "label": "text?", "headline": "text?",
    "history": {"periods": [{"name": S, "weeks": "number?", "mean_pct": "number?", "t": "number?"}], "notes": [S]},
    "book": {"index": "number?", "day_pct": "number?", "week_pct": "number?", "start_pct": "number?", "drawdown_pct": "number?",
             "brake_pct": "number?"},
    "exposure": {"long_pct": "number?", "short_pct": "number?", "btc_hedge_pct": "number?"}, "normal_week_pct": "number?",
    "positions": [{"symbol": S, "side": S, "weight_pct": N, "entry": N, "mark": N, "mark_date": S, "moved_pct": N, "pnl_pct": N,
                   "funding_bps_day": "number?",
                   "funding_estimated": B, "reason": S, "exit_text": S, "flags": [S]}],
    "planned": {"for_close": "text?", "trades": [{"action": S, "symbol": S, "from_pct": N, "to_pct": N}],
                "dropped": [{"symbol": S, "reason": S}], "lost": [{"symbol": S, "reason": S}],
                "week": "text?", "rule": "text?", "label": "text?", "epoch": "number?"},
    "attribution": {"day": SPLIT, "week": SPLIT, "start": SPLIT}, "stress": [{"name": S, "who": "text?", "pct": N}],
    "live": {"rule": "text?", "epoch": "number?", "weeks": N, "missed": N, "mean_pct": "number?", "mean_ex_best_pct": "number?", "t": "number?", "hit": "number?",
             "next_look": {"week": N, "bar": N}, "stopped": "text?"},
    "alerts": {"week": "text?", "index_last_close": "number?", "peak_index": "number?",
               "legs": [{"symbol": S, "side": S, "weight_pct": N, "entry": N}]},
    "nav": {"date": [S], "index": [N]}, "weeks": [{"week": S, "pct": "number?", "status": S}], "notes": [S]}
LS2 = {
    "schema": N, "as_of": S, "stage": S, "data": {"done": "number?", "total": "number?"},
    "gates": [{"name": S, "ok": "yes or no?", "detail": S}],
    "weeks": "number?",
    "first_week": "text?", "last_week": "text?", "bar": N, "held_by_desk": "text?",
    "books": [{"id": S, "name": S, "verdict": S, "mean_pct": N, "ci_pct": [N], "t": N, "sharpe": N, "sd_pct": N,
               "worst_week_pct": N, "cost_pct": N,
               "periods": [{"name": S, "weeks": N, "mean_pct": N, "t": N}], "conditions": [{"text": S, "ok": B}],
               "split": {part: N for part in dk.PARTS}, "quintiles_pct": [N]}],
    "singles": [{"name": S, "mean_pct": N, "t": N}]}


def misfits(got, want, at_=""):
    """Where a value does not have the shape."""
    if isinstance(want, dict):
        if not isinstance(got, dict) or set(got) != set(want):
            return [f"{at_}: {sorted(set(got) ^ set(want)) if isinstance(got, dict) else got}"]
        return [m for k in want for m in misfits(got[k], want[k], f"{at_}.{k}")]
    if isinstance(want, list):
        if not isinstance(got, list):
            return [f"{at_}: {got}"]
        return [m for n, v in enumerate(got) for m in misfits(v, want[0], f"{at_}[{n}]")]
    kind = {N: lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and np.isfinite(v),
            S: lambda v: isinstance(v, str) and v != "",
            B: lambda v: isinstance(v, bool)}[want.rstrip("?")]
    return [] if kind(got) or (want.endswith("?") and got is None) else [f"{at_}: {got!r}"]


class Keys(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = {}
        for name in ("desk_key.json", "ls2_key.json"):
            with open(os.path.join(FIXTURES, name), encoding="utf-8") as handle:
                cls.files[name] = json.load(handle)

    def test_the_files_are_what_the_desk_makes_now(self):
        for name, made in fixture_files().items():
            self.assertEqual(json.loads(json.dumps(made, allow_nan=False)), self.files[name], "run tests/test_desk.py --fixtures")

    def test_shapes(self):
        for name, shape in (("desk_key.json", DESK), ("ls2_key.json", LS2)):
            for case, key in self.files[name]["cases"].items():
                self.assertEqual(misfits(key, shape), [], case)
        self.assertTrue(misfits({**self.files["desk_key.json"]["cases"]["running"], "more": 1}, DESK))  # the check does look

    def test_every_status_label_and_stage_is_there(self):
        desk, study = (list(self.files[name]["cases"].values()) for name in ("desk_key.json", "ls2_key.json"))
        self.assertEqual({key["status"] for key in desk}, {"waiting", "running", "flat", "missed", "stopped"})
        self.assertEqual({key["label"] for key in desk}, {"failed_history", "not_proven", "on_trial", "confirmed", None})
        self.assertEqual({key["stage"] for key in study}, {"data", "gates_failed", "gates_passed", "scored"})
        self.assertEqual({book["verdict"] for key in study for book in key["books"]}, {"PASS", "NOT PROVEN", "FAIL"})

    def test_the_cases_say_what_they_are_for(self):
        cases = self.files["desk_key.json"]["cases"]
        self.assertEqual(cases["frozen"]["planned"]["for_close"], "2026-12-22")
        both = cases["running_with_next_list"]
        self.assertEqual((both["status"], both["planned"]["for_close"], both["planned"]["dropped"][0]["symbol"]),
                         ("running", "2026-12-29", "XYZ"))
        flags = {p["symbol"]: p["flags"] for p in cases["running_with_flags"]["positions"] if p["flags"]}
        self.assertEqual(flags, {"N01": ["funding missing on 1 day, charged at the median"],
                                 "N12": ["no close that day, the last one is carried"]})
        self.assertTrue(next(p for p in cases["running_with_flags"]["positions"] if p["symbol"] == "N01")["funding_estimated"])
        self.assertEqual((cases["stopped_leaving"]["live"]["stopped"], cases["stopped_leaving"]["planned"]["for_close"]),
                         ("2027-01-09", "2027-01-10"))
        self.assertEqual((cases["stopped"]["positions"], cases["stopped"]["planned"]["for_close"]), ([], None))
        self.assertGreater(cases["stopped"]["book"]["drawdown_pct"], 10)
        self.assertRegex(cases["stopped"]["status_text"],
                         r"^Stopped on Sat 9 Jan: the book was \d+\.\d% below its peak\. Only you can restart it\.$")
        thin = cases["frozen_without_the_coins_that_lack_bars"]
        self.assertEqual([p["symbol"] for p in thin["planned"]["lost"]], ["N07", "N15"])
        self.assertEqual(thin["planned"]["dropped"], thin["planned"]["lost"])
        self.assertIn("2 coins could not be on the list of Mon 21 Dec, because daily bars are missing on file: N07, N15.",
                      thin["notes"])

    def test_whose_record_and_whose_list(self):
        """Everything but planned speaks of the record shown. planned names its own rule, label and epoch."""
        def whose(key):
            return tuple(key[k] for k in ("rule", "label", "epoch")), tuple(key["planned"][k] for k in ("rule", "label", "epoch"))
        cases, nobody = self.files["desk_key.json"]["cases"], (None, None, None)
        board, trial = ("ALT_LS", "failed_history"), ("LS2_THREE", "on_trial")
        for case, want in (("waiting", ((*board, 1), nobody)), ("frozen", ((*board, 1), (*board, 1))),
                           ("running", ((*board, 1), nobody)), ("running_with_next_list", ((*board, 1), (*board, 1))),
                           ("missed", ((*board, 1), nobody)), ("missed_and_the_rule_changed", ((*board, 1), nobody)),
                           ("missed_then_a_list_of_another_rule", ((*board, 1), (*trial, 2))),
                           ("stopped_leaving", ((*board, 1), nobody)), ("flat", ((None, None, 1), nobody))):
            self.assertEqual(whose(cases[case]), want, case)
        for case, key in cases.items():
            live = key["live"]
            self.assertEqual((live["rule"], live["epoch"]), (None, None) if key["as_of"] is None else (
                "ALT_LS" if key["rule"] is None else key["rule"], key["epoch"]), case)
        both = cases["missed_then_a_list_of_another_rule"]
        self.assertEqual((both["status"], both["planned"]["week"], both["week"], both["planned"]["for_close"]),
                         ("waiting", "2027-01-04", "2027-01-04", "2027-01-05"))
        self.assertEqual((both["headline"], len(both["history"]["periods"]), len(both["history"]["notes"])),
                         ("This rule failed its history test.", 3, 2))
        self.assertIn("A new epoch opens at the Tue 5 Jan close, and the index starts again at 100. Until then the record here is "
                      "that of the epoch before, under another rule.", both["notes"])
        self.assertIn("The next list is made by another rule than the one on record here, and opens a new epoch at 100.",
                      cases["missed_and_the_rule_changed"]["notes"])

    def test_a_live_record_does_not_pass_the_history_test(self):
        cases = self.files["desk_key.json"]["cases"]
        self.assertEqual([(cases[case]["label"], cases[case]["headline"]) for case in (
            "running_confirmed", "running_confirmed_not_proven")], [
                ("confirmed", "This rule passed its live test."),
                ("confirmed", "This rule passed its live test. Its history test left it NOT PROVEN.")])
        self.assertNotRegex(" ".join(dk.HEADLINES[tag] for tag in ("confirmed", "not_proven", "failed_history")),
                            "passed its history")

    def test_words(self):
        """Nothing that sells a rule before it is on trial, no dollar amount, and an average with its number of weeks."""
        for case, key in self.files["desk_key.json"]["cases"].items():
            text = json.dumps(key)
            self.assertNotRegex(text, r"\$\s?\d", case)
            if key["label"] not in ("on_trial", "confirmed"):
                self.assertNotRegex(text.lower(), r"\b(signals?|edges?|conviction|trade ideas?)\b", case)
            self.assertTrue(all(p["weeks"] for p in key["history"]["periods"]), case)
            if key["rule"] == "ALT_LS":
                self.assertEqual(len(key["history"]["notes"]), 2)

    def test_the_parts_of_the_page_add_up(self):
        for case, key in self.files["desk_key.json"]["cases"].items():
            for name, block in key["attribution"].items():
                if block["total"] is None:
                    self.assertEqual(set(block.values()), {None}, case)
                    continue
                self.assertAlmostEqual(sum(block[p] for p in dk.PARTS), block["total"], delta=1e-5, msg=(case, name))
            if key["book"]["index"] is not None:
                self.assertAlmostEqual(key["attribution"]["start"]["total"], key["book"]["index"] - 100, delta=2e-6)
                self.assertEqual(key["nav"]["index"][-1], key["book"]["index"])


if __name__ == "__main__":
    if "--fixtures" in sys.argv:
        os.makedirs(FIXTURES, exist_ok=True)
        for file, made_ in fixture_files().items():
            with open(os.path.join(FIXTURES, file), "w", encoding="utf-8") as out_:
                json.dump(made_, out_, indent=1, allow_nan=False)
                out_.write("\n")
    else:
        unittest.main()
