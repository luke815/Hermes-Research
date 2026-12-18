"""scripts/ls_live.py (2026-12-17): the long/short book at live prices for the page, and its hourly push.

Every input is a file in a temporary folder and every repository a temporary one: a bare origin that stands for GitHub,
a clone of it that stands for the box's dashboard checkout, and one where GitHub's other commits are made. No network,
no daemon, no vendor, no Telegram. The ledger week 2026-12-14 is entered at the close of the 2026-12-15 row
(2026-12-16 00:00 UTC) and exits at the close of 2026-12-22 (2026-12-23 00:00 UTC).

    python tests/test_ls_live.py --fixtures     writes tests/fixtures/ls_live.json again from the cases below
"""

import base64
import contextlib
import csv
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import desk_run  # noqa: E402
import ls_live  # noqa: E402
import recover  # noqa: E402
import scheduler  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "ls_live.json"
FAKE_TOKEN = "ghp_" + "T3stT0kenNotARealOne0123456789abcd"
BUILT = "2026-12-17T19:08:20Z"  # the board key's file time in the cases: the hosted board of 2026-12-17
FIELDS = ["week", "side", "symbol", "rs30", "fund_pct", "rel_ret_7d", "abs_ret_7d", "filled_at", "listed_at", "fund_rule"]
HISTORY = {"train": {"weeks": 38, "spread_mean": -0.0025, "spread_t": -0.217},
           "validation": {"weeks": 79, "spread_mean": 0.0019, "spread_t": 0.1771},
           "test": {"weeks": 49, "spread_mean": 0.0168, "spread_t": 0.4499}}


def at(stamp):
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()


OPEN = at("2026-12-17T23:10:00Z")


def git(repo, *args, check=True):
    p = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=str(repo), capture_output=True,
                       text=True, check=check)
    return p.stdout.strip()


class Layout:
    """The repository's files ls_live reads, under a temporary root."""

    def __init__(self, root):
        self.root = Path(root)
        self.paths = {k: str(self.root / os.path.relpath(v, ls_live.ROOT)) for k, v in ls_live.PATHS.items()}
        for key in ("ledger", "marks", "board", "config", "last"):
            os.makedirs(os.path.dirname(self.paths[key]), exist_ok=True)
        os.makedirs(self.paths["panel_xs"], exist_ok=True)

    def panel(self, sym, entry, fund_to="2026-12-16", end="2026-12-16", days=400, entry_date="2026-12-15",
              funding=True, venue="binance"):
        """A data/panel_xs file: the entry close on entry_date, 10% under it on the other days, funding to fund_to."""
        day = datetime.fromisoformat(end).date()
        rows = [(day - timedelta(days=i)).isoformat() for i in range(days)][::-1]
        with open(os.path.join(self.paths["panel_xs"], f"{venue}_{sym}USDT.csv"), "w") as fh:
            fh.write("date,open,close,volume_usd" + (",funding_rate,funding_count" if funding else "") + "\n")
            for d in rows:
                close = entry if d == entry_date else entry * 0.9
                fund = (",0.0001,3" if d <= fund_to else ",,") if funding else ""
                fh.write(f"{d},{close},{close},20000000{fund}\n")

    def ledger(self, rows):
        with open(self.paths["ledger"], "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=FIELDS)
            w.writeheader()
            for week, side, sym, *listed in rows:
                w.writerow({"week": week, "side": side, "symbol": sym, "rs30": "0.5", "fund_pct": "",
                            "listed_at": listed[0] if listed else ""})

    def marks(self, prices, fetched_at):
        Path(self.paths["marks"]).write_text(json.dumps({"fetched_at": fetched_at, "marks": prices}))

    def board(self, **over):
        key = {"as_of": "2026-12-16", "universe": 62, "mode": "xs",
               "longs": [{"symbol": "PIEVERSE"}, {"symbol": "ICNT"}], "shorts": [{"symbol": "ZRO"}, {"symbol": "AKE"}],
               "excluded": {"longs_crowded": [], "shorts_washed": []},
               "funding_fresh": {"as_of": "2026-12-16", "universe": 62, "fresh": 0, "stale": 62, "none": 0,
                                 "newest_stale": "2026-11-17", "unfiltered": {"longs": [], "shorts": []}},
               "history": {"periods": HISTORY}}
        key.update(over)
        Path(self.paths["board"]).write_text(json.dumps(key))
        stamp = at(BUILT)
        os.utime(self.paths["board"], (stamp, stamp))

    def build(self, now=OPEN):
        return ls_live.build(now, self.paths)

    def write(self, key, value):
        os.makedirs(os.path.dirname(self.paths[key]), exist_ok=True)
        Path(self.paths[key]).write_text(json.dumps(value))

    def desk(self, enabled=True, first_rule="ALT_LS", as_of="2026-12-21", week="2026-12-14", legs=(), stopped=None):
        """ops/desk.json and the desk's key as desk_run.py writes them: legs [(side, symbol, entry)] in its alerts block."""
        self.write("desk_config", {"enabled": enabled, "first_rule": first_rule, "epoch": 1})
        self.write("desk", {"as_of": as_of, "written_at": f"{as_of}T07:00:00Z", "rule": "ALT_LS",
                            "live": {"stopped": stopped},
                            "alerts": {"week": week, "legs": [{"symbol": sym, "side": side, "weight_pct": 1.25,
                                                               "entry": entry} for side, sym, entry in legs]}})

    def appended(self, day, done=True):
        self.write("append_state", {"day": day, "done": done})

    def frozen(self, week, held, dropped=(), frozen_at=None, rule="ALT_LS", changed=False):
        """results/desk_targets/<week>.json as regime_tester.desk.freeze writes it, stamped as write_result stamps it.
        held [(side, symbol)], dropped [(side, symbol, reason)]. changed: edited after the stamp."""
        entry = (datetime.fromisoformat(week) + timedelta(days=1)).date().isoformat()
        body = {"schema": 1, "week": week, "entry_date": entry,
                "exit_date": (datetime.fromisoformat(week) + timedelta(days=8)).date().isoformat(),
                "frozen_at": frozen_at or f"{entry}T08:50:00Z", "epoch": 1, "rule": rule, "verdict": None, "config": {},
                "listed": len(held) + len(dropped), "hedge_pct": 0.0,
                "positions": [{"symbol": sym, "contract": f"{sym}USDT", "side": side, "reason": "listed",
                               "weight_pct": 1.0, "beta": 1.0, "gamma": 1.0, "s": 1.0} for side, sym in held],
                "dropped": [{"symbol": sym, "side": side, "reason": why} for side, sym, why in dropped],
                "lost": [], "tradeable": {f"{sym}USDT": {"beta": 1.0, "adv": 1e8} for _, sym in held}}
        stamped = {**body, "provenance": {"payload_sha256": ls_live.payload_sha256(body)}}
        if changed:
            stamped["positions"] = stamped["positions"][1:]
        os.makedirs(self.paths["targets"], exist_ok=True)
        Path(self.paths["targets"], f"{week}.json").write_text(json.dumps(stamped))


# ---------------------------------------------------------------- the cases, also the page's fixture
WEEK = [("2026-12-14", "long", s) for s in ("PIEVERSE", "INIT", "SKYAI", "STRK", "RIVER")] + \
       [("2026-12-14", "short", s) for s in ("ZRO", "JCT", "EVAA", "WLFI")]
ENTRIES = {"PIEVERSE": 2.0, "INIT": 0.5, "STRK": 0.12, "ZRO": 3.0, "JCT": 0.004, "EVAA": 1.0, "WLFI": 0.15,
           "BTC": 90000.0, "RIVER": 9.0, "ICNT": 0.3, "IDOL": 0.05, "VVV": 2.5, "BULLA": 0.07, "AKE": 0.002}
UNIVERSE = ["AKE", "BULLA", "EVAA", "ICNT", "IDOL", "INIT", "JCT", "PIEVERSE", "RIVER", "STRK", "VVV", "WLFI", "ZRO"]


def case_open(lay):
    """Wednesday night: the week of 2026-12-14 is open. SKYAI has no live mark, ICNT and AKE funding stops in November,
    VVV has no funding column."""
    for sym, entry in ENTRIES.items():
        lay.panel(sym, entry, fund_to="2026-11-17" if sym in ("ICNT", "AKE") else "2026-12-16", funding=sym != "VVV")
    lay.ledger(WEEK)
    lay.marks({"PIEVERSE": 2.3, "INIT": 0.47, "STRK": 0.126, "ZRO": 2.85, "JCT": 0.0042, "EVAA": 1.12, "WLFI": 0.141,
               "BTC": 91800.0, "RIVER": 10.0}, fetched_at=OPEN - 290)
    lay.board(universe=len(UNIVERSE), universe_names=UNIVERSE)


def case_pending(lay):
    """Tuesday 2026-12-22, after the daily refresh wrote the list of 2026-12-21 and before its entry close; the live
    daemon stopped two hours ago, so the marks are stale."""
    for sym, entry in ENTRIES.items():
        lay.panel(sym, entry, end="2026-12-21", fund_to="2026-12-21")
    lay.ledger(WEEK + [("2026-12-21", "long", "ICNT", "2026-12-22"), ("2026-12-21", "long", "PIEVERSE", "2026-12-22"),
                       ("2026-12-21", "short", "AKE", "2026-12-22"), ("2026-12-21", "short", "ZRO", "2026-12-22")])
    lay.marks({"PIEVERSE": 2.1, "INIT": 0.52, "STRK": 0.11, "ZRO": 3.3, "JCT": 0.0039, "EVAA": 0.95, "WLFI": 0.16,
               "BTC": 88200.0, "SKYAI": 0.9}, fetched_at=at("2026-12-22T07:00:00Z"))
    lay.board(as_of="2026-12-21", universe=len(UNIVERSE), universe_names=UNIVERSE,
              funding_fresh={"as_of": "2026-12-21", "universe": 13, "fresh": 13, "stale": 0, "none": 0,
                             "newest_stale": None})


PENDING_NOW = at("2026-12-22T09:10:00Z")


def case_empty(lay):
    """No week in the ledger and no board key: what the page shows before the first list."""
    lay.ledger([])
    lay.marks({"BTC": 91000.0}, fetched_at=OPEN - 60)


def case_waits(lay):
    """Tuesday 2026-12-22 03:10, the paper desk on: the list of 2026-12-21 is not written yet, as the board waits for
    Monday's funding (INIT and STRK lack it; ICNT and AKE stopped in November and VVV has none, so not waited for)."""
    for sym, entry in ENTRIES.items():
        fund_to = {"INIT": "2026-12-20", "STRK": "2026-12-20", "ICNT": "2026-11-17", "AKE": "2026-11-17"}
        lay.panel(sym, entry, end="2026-12-21", fund_to=fund_to.get(sym, "2026-12-21"), funding=sym != "VVV")
    lay.ledger(WEEK)
    lay.marks({"PIEVERSE": 2.2, "INIT": 0.49, "STRK": 0.125, "ZRO": 2.9, "JCT": 0.0041, "EVAA": 1.05, "WLFI": 0.145,
               "BTC": 90900.0, "RIVER": 9.5}, fetched_at=WAITS_NOW - 200)
    lay.board(as_of="2026-12-21", universe=len(UNIVERSE), universe_names=UNIVERSE)
    lay.appended("2026-12-21")
    lay.desk()


WAITS_NOW = at("2026-12-22T03:10:00Z")


def case_frozen(lay):
    """As pending_and_stale, with the paper desk on: it froze the list of 2026-12-21 at 08:50 without AKE, and holds the
    open week's names but SKYAI, which has no panel close (RIVER is a LATE row, never a position)."""
    case_pending(lay)
    held = [(side, sym) for _, side, sym in WEEK if sym not in ("SKYAI", "RIVER")]
    lay.frozen("2026-12-14", held, [("long", "RIVER", "added to the list after its entry close"),
                                    ("long", "SKYAI", "no daily bars on 2026-12-15")], frozen_at="2026-12-15T02:50:00Z")
    lay.desk(legs=[(side, sym, ENTRIES[sym]) for side, sym in held])
    lay.frozen("2026-12-21", [("long", "ICNT"), ("long", "PIEVERSE"), ("short", "ZRO")],
               [("short", "AKE", "no daily bars on 2026-12-21")])


def case_no_bars(lay):
    """Tuesday 2026-12-22 19:10, the paper desk on: panel_append has stored nothing of Monday 2026-12-21 (its last day
    done is Sunday's), so the board cannot write its list at any hour and the desk runs DESK-LATE."""
    for sym, entry in ENTRIES.items():
        lay.panel(sym, entry, end="2026-12-20", fund_to="2026-12-20")
    lay.ledger(WEEK)
    lay.marks({"PIEVERSE": 2.2, "INIT": 0.49, "STRK": 0.125, "ZRO": 2.9, "JCT": 0.0041, "EVAA": 1.05, "WLFI": 0.145,
               "BTC": 90900.0, "RIVER": 9.5}, fetched_at=NO_BARS_NOW - 200)
    lay.board(as_of="2026-12-20", universe=len(UNIVERSE), universe_names=UNIVERSE)
    lay.appended("2026-12-20")
    lay.desk()


NO_BARS_NOW = at("2026-12-22T19:10:00Z")
CASES = {"open": (case_open, OPEN), "pending_and_stale": (case_pending, PENDING_NOW), "empty": (case_empty, OPEN),
         "waits_for_funding": (case_waits, WAITS_NOW), "frozen_by_the_desk": (case_frozen, PENDING_NOW),
         "waits_for_mondays_bars": (case_no_bars, NO_BARS_NOW)}


def fixtures():
    out = {}
    for name, (make, now) in CASES.items():
        with tempfile.TemporaryDirectory() as tmp:
            lay = Layout(tmp)
            make(lay)
            out[name] = lay.build(now)
    return {"about": ("Test data for the page: each entry of cases is one whole dashboard/keys/ls_live.json, which the "
                      "box also pushes as ls_live.json at the dashboard's root. The coins are the ledger's week of "
                      "2026-12-14 and the history numbers the board's of 2026-12-17; every price, move and funding "
                      "date is invented. Written by tests/test_ls_live.py --fixtures."),
            "cases": out}


def keys_of(value, prefix=""):
    if isinstance(value, dict):
        for k, v in value.items():
            yield f"{prefix}{k}"
            yield from keys_of(v, f"{prefix}{k}.")
    elif isinstance(value, list):
        for v in value:
            yield from keys_of(v, prefix)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.lay = Layout(self.tmp.name)


# ---------------------------------------------------------------- the key
class OpenWeek(Base):
    def setUp(self):
        super().setUp()
        case_open(self.lay)
        self.key = self.lay.build()

    def row(self, side, sym):
        return next(r for r in self.key[side] if r["symbol"] == sym)

    def test_the_week_is_the_ledgers_open_week_entered_at_the_tuesday_close(self):
        week = self.key["week"]
        self.assertEqual((week["week"], week["status"], week["entry_date"], week["entry_at"], week["exit_date"],
                          week["exit_at"]), ("2026-12-14", "open", "2026-12-15", "2026-12-16T00:00:00Z", "2026-12-22",
                                             "2026-12-23T00:00:00Z"))
        self.assertEqual([r["symbol"] for r in self.key["longs"]], ["PIEVERSE", "INIT", "SKYAI", "STRK"])
        self.assertEqual([r["symbol"] for r in self.key["shorts"]], ["ZRO", "JCT", "EVAA", "WLFI"])
        # RIVER was written after the entry close (alt_ls_board.LATE): a record, never a position
        self.assertEqual([(r["side"], r["symbol"]) for r in week["not_positions"]], [("long", "RIVER")])

    def test_a_longs_result_is_its_move_and_a_shorts_is_the_move_turned(self):
        pie, zro, evaa = self.row("longs", "PIEVERSE"), self.row("shorts", "ZRO"), self.row("shorts", "EVAA")
        self.assertEqual((pie["entry"], pie["price"], pie["price_move_pct"], pie["result_pct"]), (2.0, 2.3, 15.0, 15.0))
        self.assertEqual((zro["price_move_pct"], zro["result_pct"]), (-5.0, 5.0))  # the price fell: the short gained
        self.assertEqual((evaa["price_move_pct"], evaa["result_pct"]), (12.0, -12.0))
        self.assertEqual(pie["vs_btc_pct"], 13.0)  # BTC +2.0% over the same time
        self.assertEqual(self.key["btc"], {"entry": 90000.0, "price": 91800.0, "move_pct": 2.0, "why_unpriced": None})

    def test_sides_are_equal_weight_over_the_priced_names_and_the_spread_adds_up(self):
        longs, shorts = self.key["sides"]["long"], self.key["sides"]["short"]
        moves_l = [15.0, -6.0, 5.0]  # PIEVERSE, INIT, STRK; SKYAI has no price
        moves_s = [-5.0, 5.0, 12.0, -6.0]
        self.assertEqual((longs["names"], longs["priced"]), (4, 3))
        self.assertAlmostEqual(longs["avg_price_move_pct"], round(sum(moves_l) / 3, 2))
        self.assertEqual(longs["avg_result_pct"], longs["avg_price_move_pct"])
        self.assertAlmostEqual(shorts["avg_price_move_pct"], round(sum(moves_s) / 4, 2))
        self.assertEqual(shorts["avg_result_pct"], -shorts["avg_price_move_pct"])
        spread = sum(moves_l) / 3 - sum(moves_s) / 4
        self.assertAlmostEqual(self.key["spread_pct"], round(spread, 2))
        # the sum of the two results as shown, so the three figures on the page add up to the cent
        self.assertEqual(self.key["spread_pct"], round(longs["avg_result_pct"] + shorts["avg_result_pct"], 2))
        self.assertAlmostEqual(longs["avg_vs_btc_pct"], round(sum(moves_l) / 3 - 2.0, 2))

    def test_a_name_without_a_price_says_why(self):
        sky = self.row("longs", "SKYAI")
        self.assertIsNone(sky["price_move_pct"])
        self.assertIn("no 2026-12-15 close on data/panel_xs", sky["why_unpriced"])  # SKYAI has no panel file here
        self.assertEqual(self.key["unpriced"], [{"side": "long", "symbol": "SKYAI", "why": sky["why_unpriced"]}])

    def test_the_prices_carry_their_time_and_source(self):
        self.assertEqual(self.key["prices"], {"as_of": "2026-12-17T23:05:10Z", "source": "data/intraday/marks.json",
                                              "kind": "Binance mark price", "max_age_min": 20.0, "stale": False,
                                              "why": None})

    def test_funding_freshness_of_the_boards_universe(self):
        f = self.key["funding"]
        self.assertEqual((f["names_from"], f["names"], f["ref_day"]), ("board_universe", 13, "2026-12-16"))
        self.assertEqual((f["fresh"], f["stale"], f["none"]), (10, 2, 1))
        self.assertEqual((f["newest"], f["oldest"], f["stale_names"], f["none_names"]),
                         ("2026-12-16", "2026-11-17", ["AKE", "ICNT"], ["VVV"]))
        self.assertEqual(f["at_build"], {"as_of": "2026-12-16", "universe": 62, "fresh": 0, "stale": 62, "none": 0,
                                         "newest_stale": "2026-11-17"})
        self.assertEqual(self.row("longs", "PIEVERSE")["fund_date"], "2026-12-16")

    def test_the_board_and_when_it_is_rebuilt(self):
        self.assertEqual(self.key["board"], {"as_of": "2026-12-16", "built_at": BUILT, "universe": 13, "mode": "xs",
                                             "rebuilt_by": "the daily refresh at 06:35 UTC",
                                             "next_build_at": "2026-12-18T06:35:00Z"})

    def test_the_next_list_is_mondays_written_on_tuesday_and_entered_at_its_close(self):
        nl = self.key["next_list"]
        self.assertEqual({k: v for k, v in nl.items() if k not in ("listed_by", "waits", "paper")}, {
            "week": "2026-12-21", "listed": False, "listed_at": None, "list_day": "2026-12-22", "writer": "daily_refresh",
            "late": False, "write_at": "2026-12-22T06:35:00Z", "entry_date": "2026-12-22",
            "entry_at": "2026-12-23T00:00:00Z", "longs": [], "shorts": []})
        # what the board's first write waits for, counted on the funding of the board's names: ICNT and AKE stop in
        # November and VVV has none, so the board does not wait for them
        self.assertEqual(nl["waits"], {
            "day": "2026-12-21", "append_done": False, "bars": {"on_file": False, "names": 0, "of": 13, "btc": False},
            "funded": 0, "of": 10, "needed": 10, "until": "2026-12-22T16:00:00Z", "ready": False,
            "text": "waits for panel_append to be done with 2026-12-21 (ops/panel_append_state.json: no day done) and "
                    "2026-12-21's funding: 0 of the 10 names have it, 10 needed"})
        self.assertEqual((nl["paper"]["week"], nl["paper"]["status"]), ("2026-12-21", "none"))
        self.assertEqual((self.key["week"]["paper"]["status"], self.key["longs"][0]["paper"]), ("none", None))

    def test_the_rule_failed_its_history_test_and_says_so(self):
        h = self.key["history_test"]
        self.assertEqual(h["verdict"], "failed")
        self.assertEqual([(p["name"], p["spread_pct_week"], p["t"]) for p in h["periods"]],
                         [("train", -0.25, -0.22), ("validation", 0.19, 0.18), ("test", 1.68, 0.45)])
        self.assertTrue(h["text"].startswith("This rule failed its history test"))
        self.assertIn("none is distinguishable from luck", h["text"])

    def test_percent_only_and_no_nan(self):
        for name, key in [("open", self.key)] + list(fixtures()["cases"].items()):  # the paper desk's cases too
            text = ls_live.encode(key).decode()
            self.assertNotIn("NaN", text)
            self.assertNotIn("Infinity", text)
            banned = ("size", "usd", "notional", "weight", "nav", "book_value", "dollar")
            self.assertEqual([k for k in keys_of(key) if any(b in k.lower() for b in banned)], [], name)


class Moves(Base):
    def setUp(self):
        super().setUp()
        self.lay.ledger([("2026-12-14", "long", "AAA"), ("2026-12-14", "short", "BBB")])
        self.lay.panel("AAA", 1.0)
        self.lay.panel("BBB", 1.0)
        self.lay.panel("BTC", 100.0)
        self.lay.board()

    def test_marks_too_old_are_still_shown_with_their_time_and_marked_stale(self):
        self.lay.marks({"AAA": 1.1, "BBB": 0.9, "BTC": 100.0}, fetched_at=OPEN - 3600)
        key = self.lay.build()
        self.assertTrue(key["prices"]["stale"])
        self.assertEqual(key["prices"]["as_of"], "2026-12-17T22:10:00Z")
        self.assertEqual(key["spread_pct"], 20.0)

    def test_a_mark_five_times_off_the_entry_is_not_a_move(self):
        self.lay.marks({"AAA": 1000.0, "BBB": 0.9, "BTC": 100.0}, fetched_at=OPEN - 60)
        key = self.lay.build()
        self.assertIn("another contract or a real jump", key["longs"][0]["why_unpriced"])
        self.assertIsNone(key["spread_pct"])  # no priced long: no spread

    def alerts(self, now, marks):
        """One run of the Telegram alerts on the same files, its state saved: (lines, state)."""
        self.lay.marks(marks, fetched_at=now - 60)
        paths = {**self.lay.paths, "state": self.lay.paths["alerts_state"],
                 "panel": str(self.lay.root / "data" / "panel.csv"), "risk": str(self.lay.root / "no_risk.json")}
        lines, state, saved = ls_live.ia.run(now, paths)
        self.assertIs(saved, True)
        return lines, state

    def test_a_squeeze_the_alerts_followed_is_in_the_averages_as_in_telegram(self):
        # the short squeezed over the week: 4.5x on one alerts run, 5.5x on the next. intraday_alerts.book takes a mark
        # near the last one it took, so Telegram posts it and counts it in the spread; the page must say the same
        self.alerts(OPEN - 3000, {"AAA": 1.1, "BBB": 4.5, "BTC": 100.0})
        lines, state = self.alerts(OPEN - 60, {"AAA": 1.1, "BBB": 5.5, "BTC": 100.0})
        key = self.lay.build()
        bbb = key["shorts"][0]
        self.assertIsNone(bbb["why_unpriced"])
        self.assertEqual((bbb["price_move_pct"], bbb["result_pct"]), (450.0, -450.0))
        self.assertIn(f"ALERT short BBB {bbb['result_pct']:+.1f}% since entry 2026-12-15", "\n".join(lines))
        self.assertEqual((key["sides"]["short"]["priced"], key["spread_pct"]), (1, -440.0))
        self.assertEqual(key["spread_pct"], state["week"]["basket_last"]["spread_pct"])
        self.assertIn("ALERT basket spread -440.0%", "\n".join(lines))

    def test_without_the_alerts_last_mark_a_five_times_jump_is_still_not_a_move(self):
        self.alerts(OPEN - 3000, {"AAA": 1.1, "BBB": 4.5, "BTC": 100.0})
        self.lay.marks({"AAA": 1.1, "BBB": 30.0, "BTC": 100.0}, fetched_at=OPEN - 60)  # far from both: another contract
        self.assertEqual(self.lay.build()["shorts"][0]["why_unpriced"], "the live mark is more than 5 times off the "
                         "entry and off the last mark the alerts took: another contract or a real jump")
        state = json.loads(Path(self.lay.paths["alerts_state"]).read_text())
        state["week"]["week"] = "2026-12-07"  # the alerts' record of another week says nothing of this one
        Path(self.lay.paths["alerts_state"]).write_text(json.dumps(state))
        self.lay.marks({"AAA": 1.1, "BBB": 5.5, "BTC": 100.0}, fetched_at=OPEN - 60)
        self.assertEqual(self.lay.build()["shorts"][0]["why_unpriced"],
                         "the live mark is more than 5 times off the entry: another contract or a real jump")
        Path(self.lay.paths["alerts_state"]).write_text("{not json")
        self.assertIsNotNone(self.lay.build()["shorts"][0]["why_unpriced"])

    def test_a_names_figures_are_the_ones_telegram_posts_for_the_same_mark(self):
        # rounded once, to 0.1, as intraday_alerts.pct: a 2-decimal 21.45 printed to 0.1 by the page read 21.4 where
        # Telegram said +21.5
        for mark in (1.2145000001, 1.1004999, 0.899499, 1.0, 0.95):
            self.lay.marks({"AAA": mark, "BBB": mark, "BTC": 100.0}, fetched_at=OPEN - 60)
            key = self.lay.build()
            move = (mark / 1.0 - 1) * 100
            long, short = key["longs"][0], key["shorts"][0]
            self.assertEqual((f"{long['result_pct']:+.1f}%", f"{short['result_pct']:+.1f}%",
                              f"{short['price_move_pct']:+.1f}%"),
                             (ls_live.ia.pct(move), ls_live.ia.pct(0.0 - move), ls_live.ia.pct(move)), mark)
            self.assertEqual(long["price_move_pct"], round(long["price_move_pct"], 1))

    def test_the_spread_is_the_two_side_results_as_shown(self):
        # raw: long +18.394, short +4.324, spread 22.718 -> 22.72; the page shows +18.39 and +4.32 beside it
        self.lay.marks({"AAA": 1.18394, "BBB": 0.95676, "BTC": 100.0}, fetched_at=OPEN - 60)
        key = self.lay.build()
        self.assertEqual((key["sides"]["long"]["avg_result_pct"], key["sides"]["short"]["avg_result_pct"],
                          key["spread_pct"]), (18.39, 4.32, 22.71))

    def test_a_name_missing_from_the_marks(self):
        self.lay.marks({"BBB": 0.9, "BTC": 100.0}, fetched_at=OPEN - 60)
        self.assertIn("not a Binance USDT perpetual", self.lay.build()["longs"][0]["why_unpriced"])

    def test_without_marks_json_the_top_100_store_stands_in(self):
        store = Path(self.lay.paths["store"])
        store.mkdir(parents=True)
        (store / "BBBUSDT_PERP.A.csv").write_text(f"t,o,h,l,c,v\n{int(OPEN - 300)},1,1,1,0.8,0\n")
        (store / "BTCUSDT_PERP.A.csv").write_text(f"t,o,h,l,c,v\n{int(OPEN - 300)},1,1,1,110,0\n")
        key = self.lay.build()
        self.assertEqual(key["prices"]["source"], "data/intraday/5m")
        self.assertIn("not in the top-100 5-minute store", key["longs"][0]["why_unpriced"])
        self.assertEqual(key["shorts"][0]["result_pct"], 20.0)
        self.assertEqual(key["btc"]["move_pct"], 10.0)

    def test_no_prices_at_all(self):
        key = self.lay.build()
        self.assertEqual(key["prices"]["why"], "no data/intraday/marks.json and no 5-minute store rows")
        self.assertTrue(all(r["why_unpriced"].startswith("no prices") for r in key["longs"] + key["shorts"]))
        self.assertEqual(key["btc"]["why_unpriced"], "no live BTC mark")

    def test_a_list_written_after_its_entry_close_says_so(self):
        self.lay.ledger([("2026-12-14", "long", "AAA", "2026-12-17"), ("2026-12-14", "short", "BBB", "2026-12-15")])
        self.lay.marks({"AAA": 1.1, "BBB": 0.9, "BTC": 100.0}, fetched_at=OPEN - 60)
        key = self.lay.build()
        self.assertEqual((key["longs"][0]["listed_late"], key["shorts"][0]["listed_late"]), ("2026-12-17", None))
        self.assertEqual(key["week"]["listed_at"], "2026-12-15")

    def test_a_bad_number_never_reaches_the_file(self):
        self.lay.marks({"AAA": "NaN", "BBB": float("inf"), "BTC": 100.0}, fetched_at=OPEN - 60)
        key = self.lay.build()
        self.assertNotIn("NaN", ls_live.encode(key).decode())
        self.assertTrue(all(r["why_unpriced"].startswith("no live mark") for r in key["longs"] + key["shorts"]))
        with self.assertRaises(ValueError):
            ls_live.encode({"x": float("nan")})


class Weeks(Base):
    def test_pending_list_and_stale_marks(self):
        case_pending(self.lay)
        key = self.lay.build(PENDING_NOW)
        self.assertEqual(key["week"]["week"], "2026-12-14")  # still open until 2026-12-23 00:00
        self.assertTrue(key["prices"]["stale"])
        nl = key["next_list"]
        self.assertEqual((nl["week"], nl["listed"], nl["listed_at"], nl["entry_at"], nl["longs"], nl["shorts"]),
                         ("2026-12-21", True, "2026-12-22", "2026-12-23T00:00:00Z", ["ICNT", "PIEVERSE"],
                          ["AKE", "ZRO"]))

    def test_after_the_entry_close_the_new_week_is_open_and_the_next_is_a_week_on(self):
        case_pending(self.lay)
        key = self.lay.build(at("2026-12-23T01:00:00Z"))
        self.assertEqual((key["week"]["week"], key["week"]["entry_date"]), ("2026-12-21", "2026-12-22"))
        self.assertEqual((key["next_list"]["week"], key["next_list"]["list_day"]), ("2026-12-28", "2026-12-29"))

    def test_a_missed_list_is_named_as_none_open_and_as_late(self):
        # 12-14's entry close has passed with no list: alt_ls_board writes the panel's last Monday whenever the ledger
        # lacks it, so the next refresh writes 12-14's, a position from its entry close, listed late (the panel has it)
        self.lay.ledger([("2026-12-07", "long", "AAA"), ("2026-12-07", "short", "BBB")])
        self.lay.panel("BTC", 90000.0)
        key = self.lay.build(at("2026-12-17T10:00:00Z"))
        self.assertEqual(key["week"]["status"], "none")
        nl = key["next_list"]
        self.assertEqual((nl["week"], nl["listed"], nl["late"], nl["write_at"], nl["entry_date"]),
                         ("2026-12-14", False, True, "2026-12-18T06:35:00Z", "2026-12-15"))
        self.assertIn("LATE", "\n".join(ls_live.lines(key)))

    def test_without_the_desk_a_list_the_tuesday_refresh_did_not_write_is_pending_until_the_close(self):
        # the paper desk off: only the daily refresh runs the board. A list its 06:35 run held back (LEDGER-WAIT) is
        # written by the next one, after the entry close; pending until that close, late from it, as DESK-LATE has it
        self.lay.ledger([("2026-12-14", "long", "AAA"), ("2026-12-14", "short", "BBB")])
        self.lay.panel("BTC", 90000.0, end="2026-12-21")  # Monday's bars are on file

        def nl(stamp):
            n = self.lay.build(at(stamp))["next_list"]
            return n["week"], n["writer"], n["late"], n["write_at"]
        self.assertEqual(nl("2026-12-22T06:10:00Z"), ("2026-12-21", "daily_refresh", False, "2026-12-22T06:35:00Z"))
        self.assertEqual(nl("2026-12-22T09:10:00Z"), ("2026-12-21", "daily_refresh", False, "2026-12-23T06:35:00Z"))
        self.assertEqual(nl("2026-12-22T23:59:59Z"), ("2026-12-21", "daily_refresh", False, "2026-12-23T06:35:00Z"))
        self.assertEqual(nl("2026-12-23T00:00:00Z"), ("2026-12-21", "daily_refresh", True, "2026-12-23T06:35:00Z"))
        self.assertEqual(nl("2026-12-23T03:10:00Z"), ("2026-12-21", "daily_refresh", True, "2026-12-23T06:35:00Z"))
        key = self.lay.build(at("2026-12-22T09:10:00Z"))
        self.assertIn("after the entry close of 2026-12-22: the paper desk does not take this list",
                      key["next_list"]["listed_by"])
        said = "\n".join(ls_live.lines(key))
        self.assertIn("ls_live: next list 2026-12-21 not written yet, waits for", said)
        self.assertNotIn("LATE", said)
        # the refresh of 12-23 writes it: the week is open from the 12-22 close, each name listed late
        self.lay.ledger([("2026-12-14", "long", "AAA"), ("2026-12-14", "short", "BBB"),
                         ("2026-12-21", "long", "AAA", "2026-12-23"), ("2026-12-21", "short", "BBB", "2026-12-23")])
        key = self.lay.build(at("2026-12-23T08:10:00Z"))
        self.assertEqual((key["week"]["week"], key["longs"][0]["listed_late"]), ("2026-12-21", "2026-12-23"))
        self.assertEqual((key["next_list"]["week"], key["next_list"]["late"]), ("2026-12-28", False))

    def test_the_first_hours_of_a_week_before_its_entry_row_is_on_the_panel(self):
        # Wednesday 00:10: the week of 12-21 is open, and panel_append writes the 12-22 row at about 00:45
        for sym in ("AAA", "BBB", "BTC"):
            self.lay.panel(sym, 1.0, end="2026-12-21")
        self.lay.ledger([("2026-12-21", "long", "AAA"), ("2026-12-21", "short", "BBB")])
        self.lay.marks({"AAA": 1.0, "BBB": 1.0, "BTC": 1.0}, fetched_at=at("2026-12-23T00:09:00Z"))
        key = self.lay.build(at("2026-12-23T00:10:00Z"))
        self.assertEqual(key["week"]["week"], "2026-12-21")
        self.assertEqual([u["why"] for u in key["unpriced"]], ["the 2026-12-22 close is not on data/panel_xs yet: "
                                                              "panel_append adds it after 00:00 UTC"] * 2)
        self.assertEqual(key["btc"]["why_unpriced"], "the 2026-12-22 close for BTC is not on data/panel_xs yet: "
                                                     "panel_append adds it after 00:00 UTC")
        key = self.lay.build(at("2026-12-23T08:10:00Z"))  # entry_grace_hours later, as the alerts wait: a fault
        self.assertEqual([u["why"] for u in key["unpriced"]], ["no 2026-12-22 close on data/panel_xs"] * 2)
        self.assertEqual(key["btc"]["why_unpriced"], "no 2026-12-22 close for BTC on data/panel_xs")

    def test_on_a_monday_the_next_list_is_that_mondays(self):
        self.lay.ledger([("2026-12-14", "long", "AAA")])
        key = self.lay.build(at("2026-12-21T12:00:00Z"))
        self.assertEqual((key["next_list"]["week"], key["next_list"]["listed"]), ("2026-12-21", False))

    def test_empty_ledger_and_no_board(self):
        case_empty(self.lay)
        key = self.lay.build()
        self.assertEqual(key["week"]["status"], "none")
        self.assertIsNone(key["board"])
        self.assertEqual(key["history_test"]["verdict"], "unknown")
        self.assertEqual(key["funding"]["names_from"], "none")
        self.assertIn("dashboard/keys/ls_board.json missing or unreadable", key["problems"])

    def test_no_ledger_is_a_problem_not_a_crash(self):
        key = self.lay.build()
        self.assertTrue(any("results/ls_ledger.csv unreadable" in p for p in key["problems"]))


class ListTimes(Base):
    """When the next list is written, as the board's LEDGER-WAIT (alt_ls_board.not_listed_yet) and the desk's freeze
    have it: pending until the Tuesday close, late only from it (desk_run's DESK-LATE and missed week)."""

    def setUp(self):
        super().setUp()
        case_waits(self.lay)

    def nl(self, stamp):
        return self.lay.build(at(stamp))["next_list"]

    def test_before_the_close_a_list_not_written_waits_for_mondays_funding_and_is_not_late(self):
        nl = self.nl("2026-12-22T03:10:00Z")
        self.assertEqual((nl["week"], nl["listed"], nl["late"], nl["writer"], nl["write_at"]),
                         ("2026-12-21", False, False, "paper_desk", "2026-12-22T16:50:00Z"))
        # 13 names: ICNT and AKE have had no funding in the six days before, VVV none at all; INIT and STRK lack Monday's
        self.assertEqual(nl["waits"], {"day": "2026-12-21", "append_done": True,
                                       "bars": {"on_file": True, "names": 13, "of": 13, "btc": True},
                                       "funded": 8, "of": 10, "needed": 10, "until": "2026-12-22T16:00:00Z", "ready": False,
                                       "text": "waits for 2026-12-21's funding: 8 of the 10 names have it, 10 needed"})
        self.assertIn("from 16:00 UTC on 2026-12-22 with what is on file: by the 16:50 UTC run at the latest",
                      nl["listed_by"])
        self.assertEqual(nl["paper"]["status"], "not_frozen")
        key = self.lay.build(at("2026-12-22T03:10:00Z"))
        self.assertEqual(key["board"]["next_build_at"], "2026-12-22T03:50:00Z")  # the desk runs the board each hour
        self.assertEqual(self.lay.build(at("2026-12-21T12:00:00Z"))["board"]["next_build_at"], "2026-12-22T06:35:00Z")
        said = ls_live.lines(key)
        self.assertIn("ls_live: next list 2026-12-21 not written yet, waits for 2026-12-21's funding: 8 of the 10 names "
                      "have it, 10 needed; written by the board, at the paper desk's run at :50 each hour on 2026-12-22 "
                      "or the daily refresh at 06:35 UTC, whichever comes first once nothing is missing, and from 16:00 "
                      "UTC on 2026-12-22 with what is on file: by the 16:50 UTC run at the latest; entered at the close "
                      "of 2026-12-22 (2026-12-23T00:00:00Z)", said)
        self.assertFalse([line for line in said if "LATE" in line])
        self.lay.appended("2026-12-20")  # the append still at work on Monday: waited for as well
        self.assertEqual(self.nl("2026-12-22T00:40:00Z")["waits"]["text"],
                         "waits for panel_append to be done with 2026-12-21 (ops/panel_append_state.json: 2026-12-20) "
                         "and 2026-12-21's funding: 8 of the 10 names have it, 10 needed")

    def test_once_nothing_is_missing_the_next_run_writes_it(self):
        for sym in ("INIT", "STRK"):
            self.lay.panel(sym, ENTRIES[sym], end="2026-12-21", fund_to="2026-12-21")
        for stamp, write_at in (("2026-12-22T03:10:00Z", "2026-12-22T03:50:00Z"),  # the desk's next run
                                ("2026-12-22T05:55:00Z", "2026-12-22T06:35:00Z")):  # the daily refresh comes first
            nl = self.nl(stamp)
            self.assertEqual((nl["waits"]["ready"], nl["waits"]["funded"], nl["waits"]["text"], nl["write_at"],
                              nl["late"]), (True, 10, None, write_at, False), stamp)
        # never before Monday's row
        with mock.patch.object(ls_live, "board_waits", return_value={"ready": True, "bars": {"on_file": True}}):
            self.assertEqual(self.nl("2026-12-17T12:00:00Z")["write_at"], "2026-12-22T00:50:00Z")
        for sym in ("INIT", "STRK"):
            self.lay.panel(sym, ENTRIES[sym], end="2026-12-21", fund_to="2026-12-20")
        nl = self.nl("2026-12-22T16:10:00Z")  # from 16:00 nothing is waited for: the board makes do
        self.assertEqual((nl["waits"]["ready"], nl["waits"]["funded"], nl["write_at"]), (True, 8, "2026-12-22T16:50:00Z"))
        nl = self.nl("2026-12-22T23:55:00Z")  # the desk's last run of the Tuesday has passed: the close comes first
        self.assertEqual((nl["late"], nl["write_at"]), (False, "2026-12-23T06:35:00Z"))
        self.assertIn("after the entry close of 2026-12-22: the paper desk's last run before it has passed",
                      nl["listed_by"])

    def test_late_only_once_the_tuesday_close_passed_without_a_list(self):
        for stamp, late in (("2026-12-22T23:59:59Z", False), ("2026-12-23T00:00:00Z", True),
                            ("2026-12-23T05:10:00Z", True)):
            self.assertEqual(self.nl(stamp)["late"], late, stamp)
        key = self.lay.build(at("2026-12-23T05:10:00Z"))
        nl = key["next_list"]
        self.assertEqual((nl["week"], nl["write_at"], nl["waits"]["ready"], nl["waits"]["text"], nl["paper"]["status"]),
                         ("2026-12-21", "2026-12-23T06:35:00Z", True, None, "missed"))
        self.assertIn("ls_live: next list 2026-12-21 LATE: not written by its entry close of 2026-12-22 "
                      "(2026-12-23T00:00:00Z); the next daily refresh (2026-12-23T06:35:00Z) writes it, a position from "
                      "that close with each name listed late; the paper desk holds nothing this week", ls_live.lines(key))
        # the close is the desk's own: from it on desk_run.py freezes nothing for the week, and reads a file frozen
        # from it on as not used
        for week in ("2026-12-21", "2026-12-28", "2027-01-04"):
            self.assertEqual(ls_live.iso(ls_live.ia.week_times(week)["entry_at"]),
                             f"{desk_run.dk.deadline(week):%Y-%m-%dT%H:%M:%SZ}")

    def test_the_desk_takes_the_boards_list_only_when_it_runs_the_board_for_it(self):
        now = at("2026-12-22T03:10:00Z")
        cfg = ls_live.ia.load_config(self.lay.paths["config"])[0]

        def takes():
            return ls_live.desk_takes(self.lay.paths, now, cfg)
        self.assertTrue(takes())
        for change in ({"enabled": False}, {"first_rule": "LS2"}, {"as_of": "2026-12-19"}, {"stopped": "2026-12-20"}):
            self.lay.desk(**change)
            self.assertFalse(takes(), change)
            self.assertEqual(self.nl("2026-12-22T03:10:00Z")["writer"], "daily_refresh", change)
        self.lay.desk()
        for study, taken in (({"stage": "scored", "held_by_desk": "LS2"}, False),
                             ({"stage": "scored", "held_by_desk": None}, False),
                             ({"stage": "scored", "held_by_desk": "ALT_LS"}, True),
                             ({"stage": "gates_passed", "held_by_desk": None}, True)):
            self.lay.write("ls2", study)
            self.assertEqual(takes(), taken, study)
            config = json.loads(Path(self.lay.paths["desk_config"]).read_text())  # the rule as the alerts read it
            self.assertEqual(taken, ls_live.ia.list_due(config, study) and (
                study.get("held_by_desk") if study["stage"] == "scored" else config["first_rule"]) == "ALT_LS")
        Path(self.lay.paths["desk"]).write_text(json.dumps({"rule": "ALT_LS"}))  # a key without its dates
        self.assertFalse(takes())
        os.remove(self.lay.paths["desk"])
        self.assertFalse(takes())
        self.lay.desk()
        os.remove(self.lay.paths["desk_config"])
        self.assertFalse(takes())

    def test_the_append_state_is_read_as_ls_core_reads_it(self):
        for state in ({"day": "2026-12-21", "done": True}, {"day": "2026-12-21", "done": False}, {"day": 5, "done": True},
                      {}, None):
            if state is None:
                os.remove(self.lay.paths["append_state"])
            else:
                self.lay.write("append_state", state)
            with mock.patch.object(desk_run.ls, "ROOT", str(self.lay.root), create=True):
                want = desk_run.ls.appended(str(self.lay.root))
            self.assertEqual(ls_live.appended(self.lay.paths["append_state"]), want if isinstance(want, str) else "",
                             state)


class MondayBars(Base):
    """Monday's daily bars not on data/panel_xs (panel_append down or behind): the board ranks the panel's last Monday,
    so no run writes the list, at any hour, and the desk waits for them too. The 2026-12-18 review: from 16:00 the key
    said nothing was missing and the next :50 run wrote it, while the desk ran DESK-LATE and Telegram said why."""

    def setUp(self):
        super().setUp()
        case_no_bars(self.lay)

    def nl(self, stamp):
        return self.lay.build(at(stamp))["next_list"]

    def test_from_16_00_it_still_waits_for_them_and_gives_no_time(self):
        key = self.lay.build(NO_BARS_NOW)
        nl = key["next_list"]
        self.assertEqual((nl["week"], nl["late"], nl["writer"], nl["write_at"], nl["waits"]["ready"]),
                         ("2026-12-21", False, "paper_desk", None, False))
        self.assertEqual(nl["waits"]["bars"], {"on_file": False, "names": 0, "of": 13, "btc": False})
        self.assertEqual(nl["waits"]["text"], "waits for 2026-12-21's daily bars on data/panel_xs (0 of the 13 names "
                                              "have one, BTC has not; ops/panel_append_state.json: 2026-12-20)")
        self.assertEqual(nl["listed_by"], (
            "the board, once 2026-12-21's daily bars are on data/panel_xs (no run can write it before): the paper desk's "
            "run at :50 each hour on 2026-12-22 or the daily refresh at 06:35 UTC, whichever comes first once nothing is "
            "missing, and from 16:00 UTC on 2026-12-22 with what is on file; if they come after the paper desk's last "
            "run before the entry close, the first daily refresh after they are, after the entry close of 2026-12-22, a "
            "position from that close with each name listed late"))
        said = [line for line in ls_live.lines(key) if "next list" in line]
        self.assertEqual(len(said), 1)
        self.assertTrue(said[0].startswith("ls_live: next list 2026-12-21 not written yet, waits for 2026-12-21's daily "
                                           "bars on data/panel_xs"), said)
        self.assertEqual(key["board"]["next_build_at"], "2026-12-23T06:35:00Z")  # the desk runs no board without them
        # before 16:00 too: no "by the 16:50 run at the latest", which only holds once they are there
        nl = self.nl("2026-12-22T03:10:00Z")
        self.assertEqual((nl["write_at"], nl["waits"]["text"]), (None, (
            "waits for 2026-12-21's daily bars on data/panel_xs (0 of the 13 names have one, BTC has not; "
            "ops/panel_append_state.json: 2026-12-20) and 2026-12-21's funding: 0 of the 13 names have it, 13 needed")))

    def test_before_mondays_close_they_are_not_due(self):
        nl = self.nl("2026-12-21T12:00:00Z")
        self.assertEqual((nl["write_at"], nl["waits"]["bars"]["on_file"]), ("2026-12-22T16:50:00Z", False))
        self.assertNotIn("daily bars", nl["waits"]["text"])
        self.assertIn("panel_append to be done with 2026-12-21", nl["waits"]["text"])

    def test_after_the_close_the_refresh_writes_it_only_once_they_are_there(self):
        key = self.lay.build(at("2026-12-23T03:10:00Z"))
        nl = key["next_list"]
        self.assertEqual((nl["late"], nl["write_at"], nl["paper"]["status"]), (True, None, "missed"))
        self.assertIn("ls_live: next list 2026-12-21 LATE: not written by its entry close of 2026-12-22 "
                      "(2026-12-23T00:00:00Z); waits for 2026-12-21's daily bars on data/panel_xs (0 of the 13 names have "
                      "one, BTC has not; ops/panel_append_state.json: 2026-12-20): the first daily refresh after they are "
                      "writes it, a position from that close with each name listed late; the paper desk holds nothing "
                      "this week", ls_live.lines(key))

    def test_once_they_are_stored_the_next_run_writes_it(self):
        for sym, entry in ENTRIES.items():
            self.lay.panel(sym, entry, end="2026-12-21", fund_to="2026-12-20")
        self.lay.appended("2026-12-21")
        nl = self.nl("2026-12-22T19:10:00Z")  # Monday's funding still missing: from 16:00 the board makes do
        self.assertEqual((nl["waits"]["bars"]["on_file"], nl["waits"]["ready"], nl["write_at"]),
                         (True, True, "2026-12-22T19:50:00Z"))

    def test_half_stored_or_without_btc_they_are_not_on_file(self):
        half = sorted(UNIVERSE)[:6]
        for sym, entry in ENTRIES.items():
            self.lay.panel(sym, entry, end="2026-12-21" if sym in half or sym == "BTC" else "2026-12-20",
                           fund_to="2026-12-20")
        # the append still at work on Monday: every name is waited for, as the desk waits for the whole day
        self.assertEqual(self.nl("2026-12-22T19:10:00Z")["waits"]["bars"],
                         {"on_file": False, "names": 6, "of": 13, "btc": True})
        # done with Monday: the names it has no bar of did not trade, and the board ranks what is there
        self.lay.appended("2026-12-21")
        self.assertEqual(self.nl("2026-12-22T19:10:00Z")["waits"]["ready"], True)
        # every name but not BTC: the board stops (BTC ends before the names)
        self.lay.appended("2026-12-20")
        for sym, entry in ENTRIES.items():
            self.lay.panel(sym, entry, end="2026-12-20" if sym == "BTC" else "2026-12-21", fund_to="2026-12-20")
        nl = self.nl("2026-12-22T19:10:00Z")
        self.assertEqual((nl["waits"]["bars"], nl["write_at"]), ({"on_file": False, "names": 13, "of": 13, "btc": False},
                                                                 None))
        # with BTC as well, the append not done: from 16:00 the board makes do with what is on file
        self.lay.panel("BTC", ENTRIES["BTC"], end="2026-12-21", fund_to="2026-12-20")
        nl = self.nl("2026-12-22T19:10:00Z")
        self.assertEqual((nl["waits"]["bars"]["on_file"], nl["waits"]["ready"], nl["write_at"]),
                         (True, True, "2026-12-22T19:50:00Z"))
        self.assertEqual(self.nl("2026-12-22T03:10:00Z")["waits"]["text"],
                         "waits for panel_append to be done with 2026-12-21 (ops/panel_append_state.json: 2026-12-20) "
                         "and 2026-12-21's funding: 0 of the 13 names have it, 13 needed")

    def test_without_the_desk_only_a_refresh_after_them_writes_it(self):
        self.lay.desk(enabled=False)
        nl = self.nl("2026-12-22T06:10:00Z")
        self.assertEqual((nl["writer"], nl["write_at"]), ("daily_refresh", None))
        self.assertIn("(no run can write it before): the daily refresh at 06:35 UTC on 2026-12-22 if nothing it waits "
                      "for is missing then; if not, the first daily refresh after they are, after the entry close",
                      nl["listed_by"])
        nl = self.nl("2026-12-22T09:10:00Z")
        self.assertIn("(no run can write it before): the first daily refresh after they are, after the entry close",
                      nl["listed_by"])


class PaperDesk(Base):
    """What the paper desk holds of the list, and which wins where the two could differ."""

    def setUp(self):
        super().setUp()
        case_pending(self.lay)  # Tuesday 09:10: the list of 2026-12-21 is written
        self.lay.desk()

    def test_a_frozen_list_is_the_ledgers_less_what_the_desk_cannot_trade(self):
        self.lay.frozen("2026-12-21", [("long", "ICNT"), ("long", "PIEVERSE"), ("short", "ZRO")],
                        [("short", "AKE", "no daily bars on 2026-12-21")])
        key = self.lay.build(PENDING_NOW)
        self.assertEqual(key["next_list"]["paper"], {
            "week": "2026-12-21", "status": "frozen", "rule": "ALT_LS", "frozen_at": "2026-12-22T08:50:00Z",
            "held": {"long": 2, "short": 1}, "same_list": True,
            "left_out": [{"side": "short", "symbol": "AKE", "why": "no daily bars on 2026-12-21"}],
            "text": "Frozen by the paper desk at 2026-12-22T08:50:00Z: it holds 2 long and 1 short of this list, and "
                    "leaves out 1, each with its reason."})
        self.assertFalse([p for p in key["problems"] if "paper desk" in p or "desk_targets" in p])
        frozen = json.loads(Path(self.lay.paths["targets"], "2026-12-21.json").read_text())
        self.assertEqual(frozen["entry_date"], key["next_list"]["entry_date"])  # one entry close
        self.assertIn("ls_live: next list 2026-12-21 written 2026-12-22, entered at the close of 2026-12-22 "
                      "(2026-12-23T00:00:00Z); Frozen by the paper desk at 2026-12-22T08:50:00Z: it holds 2 long and 1 "
                      "short of this list, and leaves out 1, each with its reason.", ls_live.lines(key))

    def test_a_frozen_list_of_other_names_is_a_problem_and_the_ledger_stands(self):
        self.lay.frozen("2026-12-21", [("long", "ICNT"), ("long", "STRK"), ("short", "ZRO")],
                        [("short", "AKE", "no daily bars on 2026-12-21")])
        key = self.lay.build(PENDING_NOW)
        paper = key["next_list"]["paper"]
        self.assertIs(paper["same_list"], False)
        self.assertEqual(paper["left_out"], [{"side": "long", "symbol": "PIEVERSE", "why": "not in the paper book"},
                                             {"side": "short", "symbol": "AKE", "why": "no daily bars on 2026-12-21"}])
        self.assertIn("the paper desk froze other names for 2026-12-21 than results/ls_ledger.csv has: only in the ledger "
                      "['long PIEVERSE'], only in the frozen list ['long STRK']; the ledger's are shown and counted here "
                      "and in Telegram, the frozen list is the paper book", key["problems"])
        self.assertEqual((key["next_list"]["longs"], key["next_list"]["shorts"]), (["ICNT", "PIEVERSE"], ["AKE", "ZRO"]))
        # another rule's list (LS2 after its verdict) is no mismatch: it is another book
        self.lay.frozen("2026-12-21", [("long", "STRK"), ("short", "JCT")], rule="LS2")
        key = self.lay.build(PENDING_NOW)
        self.assertEqual((key["next_list"]["paper"]["rule"], key["next_list"]["paper"]["same_list"]), ("LS2", None))
        self.assertFalse([p for p in key["problems"] if "froze other names" in p])

    def test_a_late_row_the_desk_leaves_out_is_not_a_mismatch(self):
        # alt_ls_board.LATE keeps RIVER in the week of 2026-12-14 as a record: never a position here, and the desk drops
        # it as added after the entry close
        case_open(self.lay)
        held = [(side, sym) for _, side, sym in WEEK if sym not in ("RIVER", "SKYAI")]
        self.lay.frozen("2026-12-14", held, [("long", "RIVER", "added to the list after its entry close"),
                                             ("long", "SKYAI", "no daily bars on 2026-12-14")])
        key = self.lay.build()
        paper = key["week"]["paper"]
        self.assertEqual((paper["status"], paper["same_list"], paper["held"]), ("frozen", True, {"long": 3, "short": 4}))
        self.assertEqual(paper["left_out"], [{"side": "long", "symbol": "SKYAI", "why": "no daily bars on 2026-12-14"}])
        skyai = next(r for r in key["longs"] if r["symbol"] == "SKYAI")
        self.assertEqual(skyai["paper"], {"held": False, "why": "no daily bars on 2026-12-14", "entry": None})
        # the desk's key holding the week without its frozen file should never be: said, and no "holds nothing"
        self.lay.desk(as_of="2026-12-16", week="2026-12-14", legs=[("long", "PIEVERSE", 2.0)])
        os.remove(Path(self.lay.paths["targets"], "2026-12-14.json"))
        key = self.lay.build()
        self.assertEqual(key["week"]["paper"]["status"], "no_file")
        self.assertIn("dashboard/keys/desk.json holds names in the week of 2026-12-14, and "
                      "results/desk_targets/2026-12-14.json is not on file", key["problems"])
        self.assertEqual([r["paper"]["held"] for r in key["longs"][:2]], [True, False])

    def test_before_its_first_list_the_desk_missed_no_week(self):
        # switched on after the open week's entry close (the merge of 2026-12-18): the desk's key says no book yet and
        # counts no week missed, and so does this (the 2026-12-18 review); a week without a list once it had one is
        case_open(self.lay)
        paper = self.lay.build()["week"]["paper"]
        self.assertEqual((paper["status"], paper["text"]), ("none", (
            "The paper desk's book had not started by this week: it froze no list of this week or an earlier one, and "
            "its book starts with the first list it freezes, so it holds nothing this week.")))
        self.assertIn(f"ls_live: paper desk, week 2026-12-14: {paper['text']}", ls_live.lines(self.lay.build()))
        self.lay.frozen("2026-12-21", [("long", "ICNT"), ("short", "ZRO")], frozen_at="2026-12-17T08:50:00Z")
        self.assertEqual(self.lay.build()["week"]["paper"]["status"], "none")  # a later week's list
        self.lay.frozen("2026-12-07", [("long", "ICNT"), ("short", "ZRO")])
        self.assertEqual(self.lay.build()["week"]["paper"]["status"], "missed")
        self.lay.desk(enabled=False)
        self.assertTrue(self.lay.build()["week"]["paper"]["text"].startswith("The paper desk does not take the board's"))

    def test_a_file_the_desk_refuses_is_refused_here_too(self):
        root = str(self.lay.root)
        for name, kw, desk_says in (("as frozen", {}, "used"),
                                    ("changed after", {"changed": True}, "refused"),
                                    ("frozen at the close", {"frozen_at": "2026-12-23T00:00:00Z"}, "not used")):
            self.lay.frozen("2026-12-21", [("long", "ICNT"), ("short", "ZRO")], **kw)
            try:
                weeks, notes = desk_run.read_targets(root)
                desk = "used" if "2026-12-21" in weeks else "not used"
            except desk_run.Refused:
                desk = "refused"
            self.assertEqual(desk, desk_says, name)
            got, problem = ls_live.frozen(self.lay.paths, "2026-12-21")
            self.assertEqual(got is not None, desk == "used", name)
            paper = self.lay.build(PENDING_NOW)["next_list"]["paper"]
            self.assertEqual(paper["status"], "frozen" if desk == "used" else "refused", name)
            if desk != "used":
                self.assertEqual(paper["text"], problem)
                self.assertIn(problem, self.lay.build(PENDING_NOW)["problems"])

    def test_open_week_names_entries_and_moves_agree_with_telegram(self):
        case_open(self.lay)
        # the desk booked SKYAI, which has no panel close, at 0.8; INIT at 0.52 against the panel's 0.5; it holds DOGE,
        # which the board does not list, and STRK the other way
        self.lay.desk(as_of="2026-12-16", week="2026-12-14", legs=[
            ("long", "PIEVERSE", 2.0), ("short", "ZRO", 3.0), ("long", "SKYAI", 0.8), ("long", "INIT", 0.52),
            ("long", "DOGE", 0.1), ("short", "STRK", 0.12)])
        marks = {"PIEVERSE": 2.3, "INIT": 0.47, "STRK": 0.126, "ZRO": 2.85, "JCT": 0.0042, "EVAA": 1.12, "WLFI": 0.141,
                 "BTC": 91800.0, "RIVER": 10.0, "SKYAI": 0.9, "DOGE": 0.11}
        self.lay.marks(marks, fetched_at=OPEN - 60)
        key = self.lay.build()
        rows = {f"{side} {r['symbol']}": r for side in ("long", "short") for r in key[side + "s"]}
        self.assertNotIn("long DOGE", rows)  # the board's names only: the desk's own are on the Desk tab
        self.assertEqual({k: rows["long SKYAI"][k] for k in ("entry", "entry_from", "price_move_pct", "paper")},
                         {"entry": 0.8, "entry_from": "paper desk", "price_move_pct": 12.5,
                          "paper": {"held": True, "why": None, "entry": 0.8}})
        self.assertEqual({k: rows["long INIT"][k] for k in ("entry", "entry_from", "paper")},
                         {"entry": 0.5, "entry_from": "data/panel_xs", "paper": {"held": True, "why": None, "entry": 0.52}})
        self.assertEqual(rows["long STRK"]["paper"], {"held": False, "why": "not in the paper book", "entry": None})
        self.assertIn("long INIT: data/panel_xs's 2026-12-15 close 0.5 is 3.8% off the 0.52 the paper desk booked: this "
                      "page and Telegram count the panel's, the paper book its own", key["problems"])
        # one run of the Telegram alerts on the same files
        paths = {**self.lay.paths, "state": self.lay.paths["alerts_state"], "panel": str(self.lay.root / "no_panel.csv"),
                 "risk": str(self.lay.root / "no_risk.json"), "desk_faults": str(self.lay.root / "ops" / "desk_faults.json"),
                 "results": str(self.lay.root / "results")}
        lines, state, saved = ls_live.ia.run(OPEN, paths)
        self.assertIs(saved, True)
        rec, key = state["week"], self.lay.build()
        rows = {f"{side} {r['symbol']}": r for side in ("long", "short") for r in key[side + "s"]}
        board = [f"{side} {sym}" for _, side, sym in WEEK if sym != "RIVER"]
        self.assertEqual(sorted(rows), sorted(board))
        self.assertEqual({k: ls_live.price(rec["entries"].get(k)) for k in board}, {k: rows[k]["entry"] for k in board})
        self.assertEqual(sorted(k for k in rec["last"] if k in board), sorted(k for k in board if rows[k]["price_move_pct"]
                                                                              is not None))
        for k in rec["last"]:
            if k in board:
                self.assertEqual(ls_live.ia.pct((rec["last"][k]["mark"] / rec["entries"][k] - 1) * 100),
                                 f"{rows[k]['price_move_pct']:+.1f}%", k)
        self.assertEqual(key["spread_pct"], rec["basket_last"]["spread_pct"])
        self.assertIn("ALERT long SKYAI +12.5% since entry 2026-12-15 (1.25% of the paper book, adds 0.16%)", lines)
        # later the panel gets a SKYAI close and INIT's is corrected: Telegram keeps the entries it took this week, and
        # so does the page
        self.lay.panel("SKYAI", 0.85)
        self.lay.panel("INIT", 0.51)
        rows = {f"{side} {r['symbol']}": r for side in ("long", "short") for r in self.lay.build()[side + "s"]}
        self.assertEqual([(rows[k]["entry"], rows[k]["entry_from"]) for k in ("long SKYAI", "long INIT")],
                         [(0.8, "paper desk"), (0.5, "data/panel_xs")])


class Funding(Base):
    def test_a_board_key_without_the_universe_falls_back_to_its_lists(self):
        for sym in ("PIEVERSE", "ICNT", "ZRO", "AKE"):
            self.lay.panel(sym, 1.0, fund_to="2026-11-17" if sym == "AKE" else "2026-12-16")
        self.lay.board()  # no universe_names: a key from before 2026-12-17's change
        f, _ = ls_live.funding(json.loads(Path(self.lay.paths["board"]).read_text()),
                               ls_live.ia.panel_files(self.lay.paths["panel_xs"]))
        self.assertEqual((f["names_from"], f["names"], f["fresh"], f["stale_names"]),
                         ("board_lists", 4, 3, ["AKE"]))

    def test_the_last_reading_far_from_the_end_of_the_file_is_found(self):
        self.lay.panel("OLD", 1.0, fund_to="2025-06-01", days=900)  # 18 months of rows after the last reading
        self.assertEqual(ls_live.last_dates(os.path.join(self.lay.paths["panel_xs"], "binance_OLDUSDT.csv")),
                         ("2026-12-16", "2025-06-01"))

    def test_files_without_funding_or_rows(self):
        self.lay.panel("NOF", 1.0, funding=False)
        folder = self.lay.paths["panel_xs"]
        self.assertEqual(ls_live.last_dates(os.path.join(folder, "binance_NOFUSDT.csv")), ("2026-12-16", None))
        Path(folder, "binance_EMPTYUSDT.csv").write_text("date,close,funding_rate\n")
        self.assertEqual(ls_live.last_dates(os.path.join(folder, "binance_EMPTYUSDT.csv")), (None, None))
        self.assertEqual(ls_live.last_dates(os.path.join(folder, "missing.csv")), (None, None))

    def test_the_file_is_the_one_the_board_reads(self):
        # alt_ls_board.load_xs skips a file with under 365 closes and the next one wins: NEWX's okx file here, whose
        # funding the hourly job (Binance files only) never fills. One file is taken as it is, without a count
        self.lay.panel("NEWX", 1.0, days=200, fund_to="2026-12-16", venue="binance")
        self.lay.panel("NEWX", 1.0, days=420, fund_to="2026-11-17", venue="okx")
        self.lay.panel("OLDY", 1.0, days=420, fund_to="2026-12-16", venue="binance")
        self.lay.panel("OLDY", 1.0, days=420, fund_to="2026-11-17", venue="okx")
        self.lay.panel("ONE", 1.0, days=420, fund_to="2026-12-16")
        files = ls_live.ia.panel_files(self.lay.paths["panel_xs"])
        with mock.patch.object(ls_live, "closes", wraps=ls_live.closes) as counted:
            f, days = ls_live.funding({"universe_names": ["NEWX", "OLDY", "ONE"]}, files)
        self.assertEqual(days, {"NEWX": "2026-11-17", "OLDY": "2026-12-16", "ONE": "2026-12-16"})
        self.assertEqual((f["fresh"], f["stale_names"]), (2, ["NEWX"]))
        self.assertNotIn(files["ONE"][0], [c.args[0] for c in counted.call_args_list])
        self.assertEqual(ls_live.funding_day(files, "NEWX"), "2026-11-17")

    def test_fresh_is_counted_from_the_panels_newest_close(self):
        # the board's own rule: at most 3 days before the list's date, which the next build takes from the panel
        self.lay.panel("A", 1.0, fund_to="2026-12-13")  # 3 days: fresh
        self.lay.panel("B", 1.0, fund_to="2026-12-12")  # 4 days: stale
        f, _ = ls_live.funding({"universe_names": ["A", "B"]}, ls_live.ia.panel_files(self.lay.paths["panel_xs"]))
        self.assertEqual((f["ref_day"], f["fresh"], f["stale"]), ("2026-12-16", 1, 1))


class HistoryTest(unittest.TestCase):
    def test_passed_only_by_the_preregistered_rule(self):
        good = {"history": {"periods": {"train": {"weeks": 38, "spread_mean": 0.01, "spread_t": 1.0},
                                        "validation": {"weeks": 79, "spread_mean": 0.02, "spread_t": 2.6},
                                        "test": {"weeks": 49, "spread_mean": 0.01, "spread_t": 1.1}}}}
        self.assertEqual(ls_live.history_test(good)["verdict"], "history_passed")  # the 20 live weeks: not judged here
        self.assertIn("20 live weeks", ls_live.history_test(good)["text"])
        weak = json.loads(json.dumps(good))
        weak["history"]["periods"]["validation"]["spread_t"] = 2.4
        self.assertEqual(ls_live.history_test(weak)["verdict"], "failed")
        mixed = json.loads(json.dumps(good))
        mixed["history"]["periods"]["train"]["spread_mean"] = -0.01
        self.assertEqual(ls_live.history_test(mixed)["verdict"], "failed")
        self.assertNotIn("luck", ls_live.history_test(good)["text"])  # a t of 2.6 is not 'luck'


class Fixture(unittest.TestCase):
    def test_the_fixture_is_what_the_code_writes(self):
        self.assertEqual(json.loads(FIXTURE.read_text()), fixtures(),
                         "tests/fixtures/ls_live.json is out of date: python tests/test_ls_live.py --fixtures")


# ---------------------------------------------------------------- writing and pushing
class Push(unittest.TestCase):
    """origin.git stands for GitHub's Hermes-Dashboard-1, dash for the box's checkout of it (ROOT/dashboard), hub for
    where GitHub's other commits come from (a merged pull request, recover's push)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name).resolve()
        self.base, self.origin, self.hub = base, base / "origin.git", base / "hub"
        self.box = base / "box"
        self.dash = self.box / "dashboard"
        (base / "home").mkdir()
        env = {"HOME": str(base / "home"), "GIT_CONFIG_NOSYSTEM": "1", "XDG_CONFIG_HOME": str(base / "home"),
               "HERMES_ROOT": str(self.box), "HERMES_ENV": str(base / ".env")}
        for p in (mock.patch.dict(os.environ, env), mock.patch.object(recover, "ROOT", self.box),
                  mock.patch.object(recover, "DASH", self.dash), mock.patch.object(recover, "ENV", base / ".env"),
                  mock.patch.object(ls_live, "LOCK_WAIT", 1)):
            p.start()
            self.addCleanup(p.stop)
        os.environ.pop("GITHUB_TOKEN", None)  # the test's .env holds the only token (patch.dict restores the rest)
        (base / ".env").write_text(f"GITHUB_TOKEN={FAKE_TOKEN}\n")
        git(base, "init", "-q", "--bare", "-b", "main", str(self.origin))
        git(base, "init", "-q", "-b", "main", str(self.hub))
        git(self.hub, "remote", "add", "origin", str(self.origin))
        self.hub_commit({"data.json": '{"generated_at": "x"}\n', "index.html": "<html></html>\n"}, "start")
        self.box.mkdir()
        git(base, "clone", "-q", str(self.origin), str(self.dash))
        self.lay = Layout(self.box)
        case_open(self.lay)

    def hub_commit(self, files, message="hub"):
        git(self.hub, "pull", "-q", "--ff-only", "origin", "main", check=False)
        for name, text in files.items():
            (self.hub / name).write_text(text)
        git(self.hub, "add", "-A")
        git(self.hub, "commit", "-q", "-m", message)
        git(self.hub, "push", "-q", "origin", "main")
        return git(self.hub, "rev-parse", "HEAD")

    def tip(self):
        return git(self.origin, "rev-parse", "main")

    def run_main(self, now=OPEN, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = ls_live.main(["--push", *argv], now=now, paths=self.lay.paths)
        return code, out.getvalue()

    def last(self):
        return json.loads(Path(self.lay.paths["last"]).read_text())

    def test_the_key_goes_to_github_alone_and_the_checkout_follows(self):
        before = self.tip()
        code, out = self.run_main()
        self.assertEqual(code, 0, out)
        tip = self.tip()
        self.assertEqual(git(self.origin, "rev-parse", "main^"), before)
        self.assertEqual(git(self.origin, "diff-tree", "--no-commit-id", "--name-only", "-r", "main"), "ls_live.json")
        pushed = git(self.origin, "show", "main:ls_live.json").encode() + b"\n"
        self.assertEqual(pushed, Path(self.lay.paths["key"]).read_bytes())  # the key's bytes, whole
        self.assertEqual(json.loads(pushed)["week"]["week"], "2026-12-14")
        self.assertEqual(git(self.dash, "rev-parse", "HEAD"), tip)  # followed: the box is not 'behind' for it
        self.assertEqual((self.dash / "ls_live.json").read_bytes(), pushed)
        self.assertEqual(git(self.dash, "status", "--porcelain", "--untracked-files=no"), "")
        self.assertIn("push pushed", out.splitlines()[-1])
        self.assertTrue(out.splitlines()[-1].startswith("SUMMARY ls_live 2026-12-17T23:10:00Z"))
        self.assertEqual(self.last()["push"]["result"], "pushed")

    def test_nothing_changed_is_no_commit(self):
        self.assertEqual(self.run_main()[0], 0)
        tip = self.tip()
        code, out = self.run_main(OPEN + 120)  # the same marks two minutes later: only generated_at differs
        self.assertEqual(code, 0, out)
        self.assertEqual(self.tip(), tip)
        self.assertIn("push unchanged", out)
        self.lay.marks({"PIEVERSE": 2.4, "BTC": 91800.0}, fetched_at=OPEN + 100)
        self.assertEqual(self.run_main(OPEN + 180)[0], 0)
        self.assertNotEqual(self.tip(), tip)  # new prices: a new commit

    def test_main_moved_between_fetch_and_push_is_built_again_on_the_new_tip(self):
        real, moved = recover.git, []

        def git_(repo, *args, **kw):
            if args and args[0] == "push" and not moved:
                moved.append(self.hub_commit({"index.html": "<html>v2</html>\n"}, "a merged pull request"))
            return real(repo, *args, **kw)
        with mock.patch.object(recover, "git", side_effect=git_):
            code, out = self.run_main()
        self.assertEqual(code, 0, out)
        self.assertEqual(git(self.origin, "rev-parse", "main^"), moved[0])
        self.assertEqual(git(self.origin, "diff-tree", "--no-commit-id", "--name-only", "-r", "main"), "ls_live.json")
        self.assertEqual(git(self.origin, "show", "main:index.html"), "<html>v2</html>")  # GitHub's change kept
        self.assertIn("GitHub has other changes the checkout lacks: left to recover", out)
        self.assertNotEqual(git(self.dash, "rev-parse", "HEAD"), self.tip())

    def test_a_refusal_that_is_not_a_moved_main_is_a_failure(self):
        hook = self.origin / "hooks" / "pre-receive"
        hook.write_text("#!/bin/sh\necho 'protected branch: refused' >&2\nexit 1\n")
        hook.chmod(0o755)
        before = self.tip()
        code, out = self.run_main()
        self.assertEqual(code, 2, out)
        self.assertEqual(self.tip(), before)
        self.assertIn("push failed: push refused", out)
        self.assertIn("protected branch: refused", out)
        self.assertTrue(Path(self.lay.paths["key"]).exists())  # the key is written whatever the push did
        self.assertEqual(self.last()["push"]["result"], "failed")

    def test_github_unreachable_is_a_failure_with_the_key_written(self):
        git(self.dash, "remote", "set-url", "origin", str(self.base / "nowhere.git"))
        code, out = self.run_main()
        self.assertEqual(code, 2, out)
        self.assertIn("push failed: fetch:", out)
        self.assertEqual(json.loads(Path(self.lay.paths["key"]).read_text())["week"]["week"], "2026-12-14")

    def test_a_recover_at_work_makes_the_slot_skip(self):
        held = recover.take_lock()  # what a recover holds for its whole run
        self.assertIsNotNone(held)
        try:
            before = self.tip()
            code, out = self.run_main()
        finally:
            held.close()
        self.assertEqual(code, 75, out)
        self.assertEqual(self.tip(), before)
        self.assertIn("push skipped: a recover holds ops/locks/recover.lock", out)
        self.assertTrue(Path(self.lay.paths["key"]).exists())

    def test_the_hold_is_the_one_recover_and_the_scheduler_wait_out(self):
        real, seen = recover.git, []

        def git_(repo, *args, **kw):
            if args and args[0] == "fetch" and not seen:
                probe = open(self.box / "ops" / "locks" / "recover.lock", "a+")
                try:
                    import fcntl
                    try:
                        fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        free = True
                    except OSError:
                        free = False
                finally:
                    probe.close()
                seen.append((free, recover.inbox_holds_lock()))
            return real(repo, *args, **kw)
        with mock.patch.object(recover, "git", side_effect=git_):
            self.assertEqual(self.run_main()[0], 0)
        # recover.lock taken, and the inbox's marker beside it: recover.take_lock and scheduler.recover_running wait a
        # minute for that hold instead of giving up a daily refresh
        self.assertEqual(seen, [(False, True)])
        after = recover.take_lock()  # and both let go after
        self.assertIsNotNone(after)
        after.close()

    def test_the_token_goes_through_the_environment_and_is_never_printed(self):
        real, calls = subprocess.run, []

        def run(argv, *a, **kw):
            calls.append((list(argv), kw.get("env") or {}))
            return real(argv, *a, **kw)
        with mock.patch.object(subprocess, "run", side_effect=run):
            code, out = self.run_main()
        self.assertEqual(code, 0, out)
        basic = base64.b64encode(f"x-access-token:{FAKE_TOKEN}".encode()).decode()
        for argv, env in calls:
            self.assertFalse(any(FAKE_TOKEN in str(a) or basic in str(a) for a in argv), argv)
        pushes = [env for argv, env in calls if "push" in argv]
        self.assertTrue(pushes and all(basic in env.get("GIT_CONFIG_VALUE_0", "") for env in pushes))
        self.assertNotIn(FAKE_TOKEN, out)
        self.assertNotIn(FAKE_TOKEN, Path(self.lay.paths["last"]).read_text())

    def test_a_box_with_its_own_commits_pushes_only_the_key(self):
        (self.dash / "data.json").write_text('{"generated_at": "box"}\n')
        git(self.dash, "commit", "-q", "-am", "recover: data not pushed yet")
        own = git(self.dash, "rev-parse", "HEAD")
        code, out = self.run_main()
        self.assertEqual(code, 0, out)
        self.assertEqual(git(self.origin, "show", "main:data.json"), '{"generated_at": "x"}')
        self.assertNotEqual(subprocess.run(["git", "cat-file", "-e", own], cwd=self.origin,
                                           capture_output=True).returncode, 0)  # the box's commit stayed on the box
        self.assertIn("the checkout has commits GitHub lacks: left to recover", out)
        self.assertEqual(git(self.dash, "rev-parse", "HEAD"), own)

    def test_a_key_that_cannot_be_built_writes_and_pushes_nothing(self):
        before = self.tip()
        with mock.patch.object(ls_live, "build", return_value={"generated_at": "x", "bad": float("nan")}):
            code, out = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("the key was not built: ValueError", out)
        self.assertFalse(Path(self.lay.paths["key"]).exists())
        self.assertEqual(self.tip(), before)

    def test_a_write_cut_short_leaves_the_old_key(self):
        path = self.lay.paths["key"]
        ls_live.write_bytes(path, b'{"old": 1}\n')
        with mock.patch.object(os, "fsync", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                ls_live.write_bytes(path, b'{"new": 1}\n')
        self.assertEqual(Path(path).read_bytes(), b'{"old": 1}\n')
        self.assertEqual([p.name for p in Path(path).parent.iterdir() if p.name.endswith(".tmp")], [])

    def test_dry_run_writes_and_pushes_nothing(self):
        before = self.tip()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = ls_live.main(["--dry-run"], now=OPEN, paths=self.lay.paths)
        self.assertEqual(code, 0)
        self.assertFalse(Path(self.lay.paths["key"]).exists())
        self.assertEqual(self.tip(), before)
        self.assertEqual(json.loads(out.getvalue().rsplit("SUMMARY", 1)[0])["schema"], 1)

    def test_without_push_only_the_key_is_written(self):
        before = self.tip()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = ls_live.main([], now=OPEN, paths=self.lay.paths)
        self.assertEqual(code, 0)
        self.assertTrue(Path(self.lay.paths["key"]).exists())
        self.assertEqual(self.tip(), before)
        self.assertIn("push not asked", out.getvalue())


# ---------------------------------------------------------------- wiring
class Wiring(unittest.TestCase):
    def test_the_scheduler_runs_it_hourly_with_push_and_a_skip_counts_as_ran(self):
        job = next(j for j in scheduler.JOBS if j["name"] == "ls_live")
        self.assertEqual((job["at"], job["script"], job["args"]), (":10", "scripts/ls_live.py", ["--push"]))
        self.assertTrue(scheduler.clean(job, {"ok": True, "exit": 75}))
        self.assertTrue(scheduler.clean(job, {"ok": True, "exit": 0}))
        self.assertFalse(scheduler.clean(job, {"ok": False, "exit": 2}))
        # room for the lock wait, the network of one hold and the reads
        self.assertGreaterEqual(job["timeout"], ls_live.LOCK_WAIT + 40 + 60)
        self.assertNotIn("done_codes", job)  # a failed push is tried again in the hour

    def test_a_failed_push_reaches_the_health_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            job = next(j for j in scheduler.JOBS if j["name"] == "ls_live")
            with mock.patch.object(scheduler, "RESULTS", tmp), mock.patch.object(scheduler, "UNWRITTEN", {}):
                now = datetime(2026, 12, 17, 22, 10, tzinfo=timezone.utc)
                scheduler.record(job, now, {"exit": 2, "ok": False,
                                            "tail": "SUMMARY ls_live ...: push failed: fetch: could not resolve host"})
                lines = scheduler.failed_jobs(now + timedelta(hours=1))
        self.assertEqual([scheduler.problem_key(ln) for ln in lines if ln.startswith("ls_live")], ["ls_live: failed"])

    def test_recover_writes_the_key_after_the_board_and_the_desk_and_before_the_assembler(self):
        # after the desk, so that a list the desk froze in this refresh is said to be frozen in the morning's data.json
        calls = []
        with mock.patch.object(recover, "run", side_effect=lambda name, cmd, **kw: calls.append((name, cmd, kw))), \
                mock.patch.object(recover, "record_panel_end"), \
                mock.patch.object(recover, "panel_end", return_value="2026-12-16"):
            recover.refresh()
        names = [c[0] for c in calls]
        self.assertLess(names.index("ls_board"), names.index("desk"))
        self.assertEqual(names.index("ls_live"), names.index("desk") + 1)
        self.assertEqual(names.index("assemble"), names.index("ls_live") + 1)
        name, cmd, kw = calls[names.index("ls_live")]
        self.assertTrue(cmd[-1].endswith("ls_live.py"))  # no --push: the recover holds the lock that one takes
        self.assertLessEqual(kw["timeout"], 300)
        self.assertEqual(tuple(kw.get("ok_codes", (0,))), (0,))

    def test_the_box_state_is_ignored_by_git(self):
        self.assertIn("ops/ls_live_last.json", (ROOT / ".gitignore").read_text().splitlines())


if __name__ == "__main__":
    if "--fixtures" in sys.argv[1:]:
        FIXTURE.parent.mkdir(parents=True, exist_ok=True)
        FIXTURE.write_text(json.dumps(fixtures(), indent=1) + "\n")
        print(f"wrote {FIXTURE.relative_to(ROOT)}")
    else:
        unittest.main()
