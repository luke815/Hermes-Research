"""The long/short board's funding filter reads only a fresh reading (owner decision 2026-12-17).

The 2026-12-17 audit found fund_pct identical for every name across the 2026-12-07 and 2026-12-14 weeks and the
2026-12-16 board: pct_rank_last ranked the last funding value on file however old it was, and no committed writer had
extended the funding column since 2026-11-20. Now a reading dated more than FUND_MAX_AGE_DAYS (3) before the list's
date gives fund_pct NaN, which the filter treats as before (not excluded), and the row says why. From the next week's
basket on: weeks already in the ledger keep their lists, new rows carry fund_rule, the history keeps the old reading on
Mondays up to 2026-12-17, and the board key logs the change. No network and no box data: every panel and ledger here
is written to a temporary folder.
"""

import contextlib
import csv
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from unittest import mock

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import alt_ls_board as board  # noqa: E402
from regime_tester import results_io  # noqa: E402

T = pd.Timestamp("2026-12-16")


def series(last_day, n=400, last_value=None, seed=0):
    """A daily funding series ending on last_day (NaN after it up to T), its last value last_value when given."""
    idx = pd.date_range(end=T, periods=n, freq="D")
    v = pd.Series(np.random.default_rng(seed).normal(0.0002, 0.0001, n), index=idx)
    v[idx > pd.Timestamp(last_day)] = np.nan
    if last_value is not None:
        v[pd.Timestamp(last_day)] = last_value
    return v


class FundReadingEdges(unittest.TestCase):
    def test_exactly_three_days_old_is_fresh(self):
        s = series("2026-12-13", last_value=1.0)  # the series' maximum: percentile 1.0
        pct, any_age, seen, age = board.fund_reading(s, T)
        self.assertEqual((seen, age), ("2026-12-13", 3.0))
        self.assertEqual(pct, 1.0)
        self.assertEqual(any_age, 1.0)

    def test_four_days_old_is_stale(self):
        s = series("2026-12-12", last_value=1.0)
        pct, any_age, seen, age = board.fund_reading(s, T)
        self.assertTrue(np.isnan(pct))
        self.assertEqual(any_age, 1.0)  # what the rule read before 2026-12-17
        self.assertEqual((seen, age), ("2026-12-12", 4.0))

    def test_no_reading_has_no_date(self):
        s = pd.Series(np.nan, index=pd.date_range(end=T, periods=400, freq="D"))
        pct, any_age, seen, age = board.fund_reading(s, T)
        self.assertTrue(np.isnan(pct) and np.isnan(any_age) and np.isnan(age))
        self.assertIsNone(seen)

    def test_age_is_counted_from_the_list_date_and_later_readings_are_not_seen(self):
        s = series("2026-12-16")
        monday = pd.Timestamp("2026-11-23")
        stale = s.copy()
        stale[(stale.index > "2026-11-18") & (stale.index <= monday)] = np.nan
        self.assertEqual(board.fund_reading(stale, monday)[2:], ("2026-11-18", 5.0))
        self.assertTrue(np.isnan(board.fund_reading(stale, monday)[0]))
        self.assertEqual(board.fund_reading(s, monday)[2:], ("2026-11-23", 0.0))

    def test_the_constant_names_the_owner_decision(self):
        self.assertEqual(board.FUND_MAX_AGE_DAYS, 3)
        self.assertEqual(board.FUND_RULE, "max_age_3d")
        with open(board.__file__) as fh:
            self.assertIn("Owner decision 2026-12-17", fh.read())


class FilterTreatsNanAsBefore(unittest.TestCase):
    def setUp(self):
        idx = pd.date_range(end=T, periods=400, freq="D")
        slopes = {f"N{i:02d}": 0.0005 * i for i in range(12)}  # N11 strongest, N00 weakest
        self.closes = pd.DataFrame({s: np.exp(k * np.arange(400)) for s, k in slopes.items()}, index=idx)
        self.btc = pd.Series(100.0, index=idx)
        fund = pd.DataFrame({s: series("2026-12-16", seed=i) for i, s in enumerate(slopes)})
        fund["N11"] = series("2026-11-18", last_value=1.0, seed=11)  # top, stale and at its maximum: crowded if read
        fund["N10"] = series("2026-12-15", last_value=1.0, seed=10)  # top, fresh and at its maximum: crowded
        fund["N00"] = series("2026-11-18", last_value=-1.0, seed=20)  # bottom, stale at its minimum: washed if read
        self.fund = fund

    def test_a_stale_name_is_kept_a_fresh_crowded_one_is_not(self):
        sig = board.signals_at(self.closes, self.fund, pd.DataFrame(), self.btc, T)
        self.assertEqual(list(sig.columns[:3]), ["rs30", "rs7", "fund_pct"])
        self.assertTrue(np.isnan(sig.loc["N11", "fund_pct"]))
        self.assertEqual(sig.loc["N11", "fund_pct_any"], 1.0)
        self.assertEqual((sig.loc["N11", "fund_seen"], sig.loc["N11", "fund_age"]), ("2026-11-18", 28.0))
        longs, shorts, top, bottom = board.select(sig)
        self.assertEqual(list(top.index), ["N11", "N10", "N09"])
        self.assertEqual(list(longs.index), ["N11", "N09"])  # N10 is crowded on a fresh reading; N11 is unchecked
        self.assertIn("N00", shorts.index)
        # the rule before 2026-12-17 would have removed both stale names
        old_longs, old_shorts, _, _ = board.select(sig.assign(fund_pct=sig["fund_pct_any"]))
        self.assertNotIn("N11", old_longs.index)
        self.assertNotIn("N00", old_shorts.index)
        fresh = board.funding_fresh(sig, top, bottom, T)
        self.assertEqual((fresh["fresh"], fresh["stale"], fresh["none"], fresh["newest_stale"]), (10, 2, 0, "2026-11-18"))
        self.assertEqual(fresh["unfiltered"], {"longs": ["N11"], "shorts": ["N00"]})
        self.assertEqual(fresh["old_reading_would_exclude"], {"longs": ["N11"], "shorts": ["N00"]})

    def test_fund_note_says_why_fund_pct_is_null(self):
        sig = board.signals_at(self.closes, self.fund, pd.DataFrame(), self.btc, T)
        self.assertIsNone(board.fund_note(sig.loc["N10"]))
        self.assertEqual(board.fund_note(sig.loc["N11"]), "funding stale since 2026-11-18")
        self.assertEqual(board.fund_note(pd.Series({"fund_pct": np.nan, "fund_seen": np.nan})), "no funding on file")
        self.assertEqual(board.fund_note(pd.Series({"fund_pct": np.nan, "fund_seen": "2026-12-15", "fund_age": 1.0})),
                         "funding history too short for the percentile")


class FrozenHistory(unittest.TestCase):
    def test_the_week_open_at_the_decision_keeps_its_reading_and_pays_its_funding(self):
        # 2026-12-07's hold ended on 12-15, before the decision: its row was published with no carry after 11-18 and
        # stays. 2026-12-14's ends on 12-22: its basket reads what was on file, its carry the funding it settled
        idx = pd.date_range(end="2026-12-24", periods=500, freq="D")
        closes = pd.DataFrame({f"N{i:02d}": np.exp(0.0005 * i * np.arange(500)) for i in range(12)}, index=idx)
        btc = pd.Series(100.0, index=idx)
        fund = pd.DataFrame(np.random.default_rng(1).normal(0.0002, 0.0001, closes.shape), idx, closes.columns)
        frozen = fund.copy()
        frozen[(idx > "2026-11-18") & (idx <= "2026-12-17")] = np.nan
        seen = {}
        real = board.carry

        def carry(f, t, names, h=board.HOLD):
            seen.setdefault(t.date().isoformat(), set()).add(f is frozen)
            return real(f, t, names, h)

        readings = {}
        real_signals = board.signals_at

        def signals(c, f, oi, b, t, liquid=None):
            readings[t.date().isoformat()] = f is frozen
            return real_signals(c, f, oi, b, t, liquid)

        with mock.patch.object(board, "carry", carry), mock.patch.object(board, "signals_at", signals):
            board.history(closes, fund, pd.DataFrame(), btc, frozen=frozen)
        self.assertEqual((seen["2026-12-07"], seen["2026-12-14"]), ({True}, {False}))
        self.assertEqual((readings["2026-12-14"], readings["2026-12-21"]), (True, False))


class FrozenLedger(unittest.TestCase):
    OLD = ("week,side,symbol,rs30,fund_pct,rel_ret_7d,abs_ret_7d,filled_at,listed_at\n"
           "2026-12-07,long,PIEVERSE,2.2539,0.307,0.1123,0.0483,2026-12-15,\n"
           "2026-12-07,short,EVAA,-0.3060,0.723,0.1790,0.1150,2026-12-15,\n"
           "2026-12-14,long,INIT,0.9365,0.027,,,,2026-12-15\n"
           "2026-12-14,short,WLFI,-0.5765,0.337,,,,2026-12-15\n"
           "2026-12-14,long,RIVER,0.7143,0.624,,,,2026-12-17\n")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "results", "ls_ledger.csv")
        os.makedirs(os.path.dirname(self.path))
        with open(self.path, "w") as fh:
            fh.write(self.OLD)
        patch = mock.patch.object(board, "LEDGER", self.path)
        patch.start()
        self.addCleanup(patch.stop)
        days = pd.date_range("2026-11-01", "2026-12-31", freq="D")
        names = ["PIEVERSE", "EVAA", "INIT", "WLFI", "RIVER", "ICNT", "BULLA"]
        self.closes = pd.DataFrame({s: np.linspace(1.0, 1.0 + i, len(days)) for i, s in enumerate(names, 1)}, index=days)
        self.btc = pd.Series(np.linspace(100.0, 110.0, len(days)), index=days)

    def rows(self):
        with open(self.path) as fh:
            return list(csv.DictReader(fh))

    def lists(self, **names):
        return pd.DataFrame({"rs30": list(names.values()), "fund_pct": np.nan}, index=list(names))

    def test_past_weeks_are_never_rewritten_and_new_weeks_carry_the_rule(self):
        before = [{k: v for k, v in r.items()} for r in csv.DictReader(io.StringIO(self.OLD))]
        # a recompute of Monday 12-14 under the cut would now keep ICNT (stale funding): the week stays as written
        ledger = board.update_ledger("2026-12-14", self.lists(ICNT=1.2, INIT=0.9), self.lists(BULLA=-0.6),
                                     self.closes.loc[:"2026-12-17"], pd.DataFrame(), self.btc, today="2026-12-18")
        rows = self.rows()
        self.assertEqual([{k: r[k] for k in before[0]} for r in rows], before)  # every stored value as it was
        self.assertTrue(all(r["fund_rule"] == "" for r in rows))
        self.assertEqual(ledger["fund_rule"]["first_week"], "2026-12-21")  # the next Monday will be the first
        self.assertFalse(ledger["fund_rule"]["first_week_listed"])
        self.assertEqual(list(ledger["fund_rule"]["by_rule"]), ["any_age"])
        # the next week is listed under the cut; the old ones still are not touched
        ledger = board.update_ledger("2026-12-21", self.lists(ICNT=1.2), self.lists(BULLA=-0.6),
                                     self.closes.loc[:"2026-12-22"], pd.DataFrame(), self.btc, today="2026-12-22")
        rows = self.rows()
        listed = ("week", "side", "symbol", "rs30", "fund_pct", "listed_at")  # the list; the 12-14 outcomes fill now
        self.assertEqual([{k: r[k] for k in listed} for r in rows[:5]], [{k: r[k] for k in listed} for r in before])
        self.assertEqual([r["filled_at"] for r in rows[:5]], ["2026-12-15", "2026-12-15", "2026-12-22", "2026-12-22", ""])
        self.assertEqual([(r["week"], r["symbol"], r["fund_pct"], r["fund_rule"]) for r in rows[5:]],
                         [("2026-12-21", "ICNT", "", "max_age_3d"), ("2026-12-21", "BULLA", "", "max_age_3d")])
        rule = ledger["fund_rule"]
        self.assertEqual((rule["first_week"], rule["first_week_listed"]), ("2026-12-21", True))
        self.assertEqual(rule["by_rule"]["any_age"]["weeks_listed"], 2)
        self.assertEqual(rule["by_rule"]["max_age_3d"]["weeks_listed"], 1)
        # once the 12-21 hold ends, its fill is scored under the cut and the 12-07 week stays under any_age
        ledger = board.update_ledger("2026-12-28", self.lists(INIT=0.5), self.lists(EVAA=-0.5),
                                     self.closes, pd.DataFrame(), self.btc, today="2026-12-31")
        by = ledger["fund_rule"]["by_rule"]
        self.assertEqual((by["max_age_3d"]["weeks_filled"], by["max_age_3d"]["long"]["n"]), (1, 1))
        self.assertEqual(by["any_age"]["weeks_filled"], 2)  # 12-07 and 12-14; RIVER (LATE) is never scored
        self.assertEqual(by["any_age"]["long"]["n"], 2)


def _panel(folder):
    """BTC and twelve alts on 420 days to 2026-12-16; N11 and N00 have funding that stops on 2026-11-18."""
    idx = pd.date_range(end=T, periods=420, freq="D")
    rng = np.random.default_rng(5)
    btc = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, len(idx))))
    pd.DataFrame({"date": idx.strftime("%Y-%m-%d"), "close": btc, "volume_usd": 5e8,
                  "funding_rate": 0.0001}).to_csv(os.path.join(folder, "binance_BTCUSDT.csv"), index=False)
    for i in range(12):
        sym = f"N{i:02d}"
        close = btc * np.exp(0.004 * (i - 6) * np.arange(len(idx)))
        f = pd.Series(rng.normal(0.0002, 0.0001, len(idx)), index=idx)
        if sym in ("N11", "N00"):
            f[idx > "2026-11-18"] = np.nan
            f["2026-11-18"] = 1.0 if sym == "N11" else -1.0
        pd.DataFrame({"date": idx.strftime("%Y-%m-%d"), "close": close, "volume_usd": 5e7,
                      "funding_rate": f.to_numpy()}).to_csv(os.path.join(folder, f"binance_{sym}USDT.csv"), index=False)


class BoardKey(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = self.tmp.name
        self.panel = os.path.join(root, "panel_xs")
        os.makedirs(self.panel)
        _panel(self.panel)
        self.ledger = os.path.join(root, "results", "ls_ledger.csv")
        for p in (mock.patch.object(board, "ROOT", root), mock.patch.object(board, "PANEL", self.panel),
                  mock.patch.object(board, "KEY", os.path.join(root, "keys", "ls_board.json")),
                  mock.patch.object(board, "LEDGER", self.ledger), mock.patch.object(board, "is_crypto", lambda s: True),
                  mock.patch.object(board, "FUND_FILLED", os.path.join(root, "ops", "filled.json")),
                  mock.patch.object(sys, "argv", ["alt_ls_board.py", "--mode", "xs"])):
            p.start()
            self.addCleanup(p.stop)

    def run_board(self):
        seen = {}

        def fake_write_result(name, payload, inputs):
            results_io.payload_sha256(payload)  # allow_nan=False: a NaN left in the key would cost the stamp
            seen["payload"] = payload
            return os.path.join(self.tmp.name, "results", "stamped.json")

        printed = io.StringIO()
        with mock.patch.object(results_io, "write_result", side_effect=fake_write_result), \
                contextlib.redirect_stdout(printed):
            board.main()
        return seen["payload"], printed.getvalue()

    def test_the_key_logs_the_rule_change_and_the_rows_say_why(self):
        payload, printed = self.run_board()
        self.assertEqual(payload["as_of"], "2026-12-16")
        change = payload["rule_changes"][0]
        self.assertEqual((change["date"], change["rule"], change["first_week"], change["first_week_listed"]),
                         ("2026-12-17", "max_age_3d", "2026-12-14", True))  # an empty ledger: this week is the first
        self.assertIn("at most 3 days", change["text"])
        self.assertEqual(change["fresh_funding"], {"as_of": "2026-12-16", "names": 10, "universe": 12})
        fresh = payload["funding_fresh"]
        self.assertEqual((fresh["fresh"], fresh["stale"], fresh["newest_stale"]), (10, 2, "2026-11-18"))
        self.assertEqual(fresh["old_reading_would_exclude"], {"longs": ["N11"], "shorts": ["N00"]})
        self.assertEqual(payload["excluded"]["funding_unfiltered"], {"longs": ["N11"], "shorts": ["N00"]})
        n11 = next(r for r in payload["longs"] if r["symbol"] == "N11")
        self.assertEqual((n11["fund_pct"], n11["fund_date"], n11["fund_note"]),
                         (None, "2026-11-18", "funding stale since 2026-11-18"))
        fresh_row = next(r for r in payload["longs"] if r["symbol"] != "N11")
        self.assertIsNotNone(fresh_row["fund_pct"])
        self.assertIsNone(fresh_row["fund_note"])
        self.assertEqual(fresh_row["fund_date"], "2026-12-16")
        self.assertIn("no name in the universe has oi_usd", payload["liquidity_floor"])
        self.assertIn("at most 3 days old", payload["rule"])
        line = [ln for ln in printed.splitlines() if ln.startswith("FUND-STALE")]
        self.assertEqual(line, ["FUND-STALE ls_board 2026-12-16: 2 of 12 names without funding within 3 days "
                                "(2 stale, newest 2026-11-18; 0 none on file); unfiltered longs N11, shorts N00"])
        with open(self.ledger) as fh:
            rows = list(csv.DictReader(fh))
        self.assertTrue(rows and all(r["week"] == "2026-12-14" and r["fund_rule"] == "max_age_3d" for r in rows))
        with open(board.KEY) as fh:
            self.assertEqual(json.load(fh)["rule_changes"][0]["first_week"], "2026-12-14")

    def test_the_key_names_its_universe_for_the_page(self):
        payload, _ = self.run_board()
        names = payload["universe_names"]
        self.assertEqual((names, len(names)), (sorted(names), payload["universe"]))
        # scripts/ls_live.py reads the same funding from the ends of the files, hourly: its count is the board's
        import ls_live
        got, _ = ls_live.funding(payload, ls_live.ia.panel_files(self.panel))
        self.assertEqual((got["names_from"], got["fresh"], got["stale"], got["none"], got["oldest"]),
                         ("board_universe", 10, 2, 0, "2026-11-18"))

    def test_past_weeks_keep_the_old_reading_and_the_cut_is_shown_beside_them(self):
        # owner decision 2026-12-17: from the next week's basket on, past weeks unchanged
        payload, _ = self.run_board()
        hist = payload["history"]
        self.assertIn("any age up to 2026-12-17", hist["fund_rule"])
        self.assertNotIn("old_rule", hist)
        cut = hist["cut_every_week"]
        # the Mondays whose newest N11/N00 reading is more than 3 days old: the record keeps the old reading there, and
        # the cut, which would have kept both names, is summed beside it
        self.assertEqual(cut["changed_weeks"], ["2026-11-23", "2026-11-30", "2026-12-07"])
        self.assertEqual((cut["weeks_changed"], cut["periods"]["test"]["weeks_changed"]), (3, 3))
        self.assertEqual(cut["periods"]["test"]["weeks"], hist["periods"]["test"]["weeks"])
        self.assertNotEqual(cut["periods"]["test"]["spread_mean"], hist["periods"]["test"]["spread_mean"])
        # with the cut on every Monday the record would be what cut_every_week shows
        with mock.patch.object(board, "FUND_CUT_DATE", "2000-01-01"):
            every, _ = self.run_board()
        for key in ("spread_mean", "spread_t", "long_mean", "short_mean"):
            self.assertEqual(every["history"]["periods"]["test"][key], cut["periods"]["test"][key], key)
        self.assertEqual(every["history"]["cut_every_week"]["changed_weeks"], [])
        # a Monday after the cut date reads the cut: with the date moved to 11-24, only 11-23 keeps the old reading
        with mock.patch.object(board, "FUND_CUT_DATE", "2026-11-24"):
            moved, _ = self.run_board()
        self.assertEqual(moved["history"]["cut_every_week"]["changed_weeks"], ["2026-11-23"])

    def fill(self):
        """The funding job's write into every alt's empty cells, noted as it notes them."""
        import panel_xs_funding as pf
        days = pd.date_range("2026-11-19", "2026-12-16").strftime("%Y-%m-%d")
        sums = {d: {"funding_rate": 0.0002, "funding_count": 3, "funding_interval_hours": 8} for d in days}
        with mock.patch.object(pf, "FUND_FILLED", board.FUND_FILLED):
            return [pf.write_funding(os.path.join(self.panel, f"binance_{s}USDT.csv"), sums, "2026-12-16",
                                     pf.load_filled()) for s in ("N00", "N11")]

    def test_past_weeks_do_not_move_when_the_funding_job_fills_the_panel(self):
        # the 2026-12-17 review: the reading of any age of a past Monday was read from today's panel, so the fill gave
        # 11-23, 11-30 and 12-07 fresh readings, changed their baskets and carry, and emptied cut_every_week
        before, _ = self.run_board()
        self.assertEqual(before["history"].pop("past_funding"), {"filled_cells_hidden": 0, "error": None})
        self.assertEqual([len(dates) for dates in self.fill()], [28, 28])
        after, _ = self.run_board()
        self.assertEqual(after["funding_fresh"]["fresh"], 12)  # today's board reads the fill
        self.assertEqual(after["history"].pop("past_funding"), {"filled_cells_hidden": 56, "error": None})
        self.assertEqual(after["history"], before["history"])
        self.assertEqual(after["history"]["cut_every_week"]["changed_weeks"],
                         ["2026-11-23", "2026-11-30", "2026-12-07"])
        # a note that cannot be read is said on the board, not passed over
        with open(board.FUND_FILLED, "w") as fh:
            fh.write("{not json")
        broken, _ = self.run_board()
        self.assertIn("past weeks may have moved", broken["history"]["past_funding"]["error"])
        # nor is one that is gone, once the job's record says it filled days the past weeks must not read
        os.remove(board.FUND_FILLED)
        self.assertIsNone(self.run_board()[0]["history"]["past_funding"]["error"])
        for first, said in (("2026-12-18", False), ("2026-11-19", True)):
            with open(os.path.join(self.tmp.name, "results", "2026-12-18_xs_funding.json"), "w") as fh:
                json.dump({"written": {"N00USDT": {"days": 1, "first": first, "last": "2026-12-18"}}}, fh)
            got = self.run_board()[0]["history"]["past_funding"]["error"]
            self.assertEqual(got, "ops/filled.json missing, but results/2026-12-18_xs_funding.json has days filled up to "
                                  "2026-12-17: past weeks may have moved" if said else None)

    def test_an_unstamped_reason_comes_before_fund_stale_and_stays_whole_in_recovers_detail(self):
        import recover  # tail() only: no step is run
        printed = io.StringIO()
        with mock.patch.object(results_io, "write_result", side_effect=OSError("x" * 191)), \
                contextlib.redirect_stdout(printed), self.assertRaises(SystemExit) as stop:
            board.main()
        self.assertEqual(stop.exception.code, 3)
        out = printed.getvalue()
        reason = "OSError: " + "x" * 191  # 200 characters, write_board's cut
        self.assertEqual(out.strip().splitlines()[-2], f"UNSTAMPED ls_board: {reason}")
        self.assertTrue(out.strip().splitlines()[-1].startswith("FUND-STALE ls_board 2026-12-16: "))
        # recover's step detail as recover.run builds it for a script with no SUMMARY line: the last 3 lines, cut at 400
        detail = f"exit 3, 1 attempt(s): {recover.tail(out, 3)}"[:400]
        self.assertIn(f"UNSTAMPED ls_board: {reason} | FUND-STALE", detail)

    def test_a_week_is_first_written_once_its_monday_is_whole_on_file(self):
        # the 2026-12-18 review: the desk runs this script at :50 on a Tuesday as soon as Monday's bars are in, when
        # Monday's funding is not (panel_xs_funding fills it after the append, the most liquid names first), and a
        # recover can run it while Monday is half stored. The week's first write is its list for good, and the desk's
        for name in os.listdir(self.panel):  # the panel early on Tuesday 2026-12-15: Monday is its last day
            frame = pd.read_csv(os.path.join(self.panel, name))
            frame[frame["date"] <= "2026-12-14"].to_csv(os.path.join(self.panel, name), index=False)
        funded = [f"N{i:02d}" for i in range(1, 11)]  # N00 and N11 have had none since 2026-11-18: not waited for
        kept = {s: self.funding(s, "2026-12-14", np.nan) for s in funded}
        state = os.path.join(self.tmp.name, "ops", "panel_append_state.json")
        later = "; from 16:00 UTC on Tue 15 Dec with what is on file"

        def at(hhmm):
            when = datetime.fromisoformat(f"2026-12-15T{hhmm}:00+00:00")
            return mock.patch.object(board, "datetime", type("At", (datetime,), {"now": staticmethod(lambda tz=None: when)}))

        def week():
            with open(self.ledger) as fh:
                return [r for r in csv.DictReader(fh) if r["week"] == "2026-12-14"]
        with at("00:30"):
            payload, printed = self.run_board()  # a recover while the append stores Monday
        self.assertEqual(printed.strip().splitlines()[-1], "LEDGER-WAIT ls_ledger 2026-12-14 not written yet: the append is "
                         "not done with 2026-12-14 (ops/panel_append_state.json: no day done)" + later)
        self.assertEqual((payload["as_of"], week()), ("2026-12-14", []))  # the board itself is shown as it is
        self.assertNotIn("held_back", payload["ledger"])
        os.makedirs(os.path.dirname(state))
        with open(state, "w") as fh:
            json.dump({"day": "2026-12-14", "done": True}, fh)
        for filled, hhmm in ((0, "00:50"), (5, "01:50")):
            for s in funded[:filled]:
                self.funding(s, "2026-12-14", kept[s])
            with at(hhmm):
                _, printed = self.run_board()
            self.assertEqual(printed.strip().splitlines()[-1], f"LEDGER-WAIT ls_ledger 2026-12-14 not written yet: only "
                             f"{filled} of 10 names have their funding of 2026-12-14" + later)
            self.assertEqual(week(), [])
        with at("15:59"):
            self.run_board()
        self.assertEqual(week(), [])
        for s in funded[5:]:
            self.funding(s, "2026-12-14", kept[s])
        with at("02:50"), mock.patch.object(board, "FUND_MAX_AGE_DAYS", 0):  # so a fund_pct is Monday's own reading
            payload, printed = self.run_board()
        self.assertFalse(printed.strip().splitlines()[-1].startswith("LEDGER-WAIT"))
        listed = week()
        self.assertTrue(listed and {r["listed_at"] for r in listed} == {"2026-12-15"})
        self.assertIn("N10", [r["symbol"] for r in listed])
        self.assertTrue(all(r["fund_pct"] for r in listed if r["symbol"] in funded))
        # without Monday's funding at all, from 16:00 on Tuesday the week is written with what there is
        os.remove(self.ledger)
        for s in funded:
            self.funding(s, "2026-12-14", np.nan)
        with at("16:00"):
            _, printed = self.run_board()
        self.assertFalse(printed.strip().splitlines()[-1].startswith("LEDGER-WAIT"))
        self.assertTrue(week())

    def test_the_page_counts_what_the_board_waits_for(self):
        # scripts/ls_live.py says on the page what the week's first write waits for (next_list.waits), from the files the
        # board reads: the same names and counts as its LEDGER-WAIT line, and ready when the board writes the week
        import ls_live
        for name in os.listdir(self.panel):  # early on Tuesday 2026-12-15: Monday is the panel's last day
            frame = pd.read_csv(os.path.join(self.panel, name))
            frame[frame["date"] <= "2026-12-14"].to_csv(os.path.join(self.panel, name), index=False)
        funded = [f"N{i:02d}" for i in range(1, 11)]  # N00 and N11 have had none since 2026-11-18
        kept = {s: self.funding(s, "2026-12-14", np.nan) for s in funded}
        state = os.path.join(self.tmp.name, "ops", "panel_append_state.json")
        os.makedirs(os.path.dirname(state))
        with open(state, "w") as fh:
            json.dump({"day": "2026-12-14", "done": True}, fh)
        when = datetime.fromisoformat("2026-12-15T01:50:00+00:00")
        for filled in (0, 5, 9, 10):
            for s in funded[:filled]:
                self.funding(s, "2026-12-14", kept[s])
            with mock.patch.object(board, "datetime", type("At", (datetime,), {"now": staticmethod(lambda tz=None: when)})):
                payload, printed = self.run_board()
            last = printed.strip().splitlines()[-1]
            files = ls_live.ia.panel_files(self.panel)
            waits = ls_live.board_waits(payload["universe_names"], ls_live.last_days(payload, files), "2026-12-14",
                                        ls_live.appended(state), when.timestamp(), ls_live.panel_day(files, "BTC"))
            self.assertEqual((waits["funded"], waits["of"], waits["ready"]),
                             (filled, 10, not last.startswith("LEDGER-WAIT")), (filled, last))
            if not waits["ready"]:
                self.assertIn(f"only {waits['funded']} of {waits['of']} names have their funding of 2026-12-14", last)
                self.assertEqual(waits["until"], "2026-12-15T16:00:00Z")
                self.assertIn("from 16:00 UTC on Tue 15 Dec", last)
        with open(self.ledger) as fh:
            self.assertTrue([r for r in csv.DictReader(fh) if r["week"] == "2026-12-14"])
        # Monday's bars not stored (panel_append down), or half of them: from 16:00 on as well no run writes the week, as
        # the board ranks the panel's last whole Monday, 2026-12-07; the page says that it waits for them, not that the
        # next run writes it (the 2026-12-18 review)
        when = datetime.fromisoformat("2026-12-15T19:10:00+00:00")
        whole = {name: pd.read_csv(os.path.join(self.panel, name)) for name in os.listdir(self.panel)}  # to 2026-12-14
        alts = sorted(n for n in whole if "BTC" not in n)
        with open(self.ledger) as fh:
            fields = csv.DictReader(fh).fieldnames
        with open(state, "w") as fh:
            json.dump({"day": "2026-12-13", "done": True}, fh)
        for stored, want in ((0, {"on_file": False, "names": 0, "of": 12, "btc": False}),
                             (6, {"on_file": False, "names": 6, "of": 12, "btc": True})):
            with open(self.ledger, "w", newline="") as fh:
                csv.DictWriter(fh, fieldnames=fields).writeheader()  # the week of 2026-12-14 not written
            for name, frame in whole.items():
                keep = "2026-12-14" if ("BTC" in name and stored) or name in alts[:stored] else "2026-12-13"
                frame[frame["date"] <= keep].to_csv(os.path.join(self.panel, name), index=False)
            with mock.patch.object(board, "datetime", type("At", (datetime,), {"now": staticmethod(lambda tz=None: when)})):
                payload, printed = self.run_board()
            self.assertEqual(payload["ledger"]["week"], "2026-12-07", stored)
            with open(self.ledger) as fh:
                self.assertFalse([r for r in csv.DictReader(fh) if r["week"] == "2026-12-14"], stored)
            files = ls_live.ia.panel_files(self.panel)
            waits = ls_live.board_waits(payload["universe_names"], ls_live.last_days(payload, files), "2026-12-14",
                                        ls_live.appended(state), when.timestamp(), ls_live.panel_day(files, "BTC"))
            self.assertEqual((waits["bars"], waits["ready"]), (want, False), stored)
            self.assertTrue(waits["text"].startswith("waits for 2026-12-14's daily bars on data/panel_xs"), stored)

    def funding(self, symbol, day, value):
        """Set one day's funding_rate in the panel file of symbol; returns what was there."""
        path = os.path.join(self.panel, f"binance_{symbol}USDT.csv")
        frame = pd.read_csv(path)
        at = frame["date"] == day
        was = float(frame.loc[at, "funding_rate"].iloc[0])
        frame.loc[at, "funding_rate"] = value
        frame.to_csv(path, index=False)
        return was

    def test_a_week_already_in_the_ledger_keeps_its_list(self):
        os.makedirs(os.path.dirname(self.ledger))
        old = ("week,side,symbol,rs30,fund_pct,rel_ret_7d,abs_ret_7d,filled_at,listed_at\n"
               "2026-12-14,long,N10,0.9000,0.500,,,,2026-12-15\n")
        with open(self.ledger, "w") as fh:
            fh.write(old)
        payload, _ = self.run_board()
        with open(self.ledger) as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual([(r["week"], r["symbol"], r["fund_pct"], r["fund_rule"]) for r in rows],
                         [("2026-12-14", "N10", "0.500", "")])
        change = payload["rule_changes"][0]
        self.assertEqual((change["first_week"], change["first_week_listed"]), ("2026-12-21", False))
        self.assertEqual(payload["ledger"]["fund_rule"]["first_week"], "2026-12-21")


if __name__ == "__main__":
    unittest.main()
