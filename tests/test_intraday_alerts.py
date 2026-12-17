"""scripts/intraday_alerts.py (2026-12-17): intraday Telegram alerts for the long/short book and the risk card.

Every input is a file in a temporary folder: no vendor call, no daemon, no procmgr. The ledger week 2026-12-14 is
entered at the close of the 2026-12-15 row, which is 2026-12-16 00:00 UTC, and exits at 2026-12-23 00:00 UTC.
"""

import csv
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
import intraday_alerts as ia  # noqa: E402
from regime_tester.risk import readings, weekly_band  # noqa: E402


def at(stamp):
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()


OPEN = at("2026-12-17T10:00:00Z")  # the 2026-12-14 week is open
WEEK = "2026-12-14"
ENTRY = "2026-12-15"
FIELDS = ["week", "side", "symbol", "rs30", "fund_pct", "rel_ret_7d", "abs_ret_7d", "filled_at", "listed_at"]


class Box:
    """A temporary repo layout and the paths run() reads."""

    def __init__(self, tmp):
        self.dir = Path(tmp)
        self.paths = {
            "config": str(self.dir / "ops" / "alerts.json"), "state": str(self.dir / "ops" / "alerts_state.json"),
            "ledger": str(self.dir / "results" / "ls_ledger.csv"), "panel_xs": str(self.dir / "data" / "panel_xs"),
            "panel": str(self.dir / "data" / "panel.csv"), "risk": str(self.dir / "dashboard" / "keys" / "risk.json"),
            "marks": str(self.dir / "data" / "intraday" / "marks.json"),
            "store": str(self.dir / "data" / "intraday" / "5m"),
        }
        for key in ("config", "ledger", "risk", "marks"):
            os.makedirs(os.path.dirname(self.paths[key]), exist_ok=True)
        os.makedirs(self.paths["panel_xs"], exist_ok=True)

    def ledger(self, rows):
        with open(self.paths["ledger"], "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=FIELDS)
            w.writeheader()
            for week, side, sym, *listed in rows:
                w.writerow({"week": week, "side": side, "symbol": sym, "rs30": "0.5", "fund_pct": "0.5",
                            "listed_at": listed[0] if listed else ""})

    def panel_xs(self, sym, entry, venue="binance", days=400, entry_date=ENTRY, end="2026-12-16"):
        dates = pd.date_range(end=end, periods=days, freq="D")
        with open(os.path.join(self.paths["panel_xs"], f"{venue}_{sym}USDT.csv"), "w") as fh:
            fh.write("date,close,funding_rate,oi_usd,volume_usd\n")
            for d in dates:
                day = d.date().isoformat()
                close = entry if day == entry_date else entry * 0.9
                fh.write(f"{day},{close},0.0001,30000000,20000000\n")

    def marks(self, prices, fetched_at=OPEN - 60):
        Path(self.paths["marks"]).write_text(json.dumps({"fetched_at": fetched_at, "marks": prices}))

    def risk(self, **card):
        base = {"as_of": "2026-12-16", "state": "risk_off_trend_down", "dial": 0.1432, "changed_on": "2026-12-01",
                "inputs": [{"name": "btc_vs_200d", "flag": "below", "available": True, "value": -5.0},
                           {"name": "weekly_band", "flag": "below", "available": True, "value": -3.0},
                           {"name": "funding_pct", "flag": "unavailable", "available": False, "value": None},
                           {"name": "rv_pct", "flag": "computed", "available": True, "value": 0.5}]}
        base.update(card)
        Path(self.paths["risk"]).write_text(json.dumps(base))

    def config(self, **values):
        Path(self.paths["config"]).write_text(json.dumps(values))

    def run(self, now=OPEN, save=True):
        lines, state, saved = ia.run(now, self.paths, save=save)
        return lines

    def state(self):
        return json.loads(Path(self.paths["state"]).read_text())


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.box = Box(self.tmp.name)
        self.box.risk()  # a card from the first run on, so its baseline posts nothing
        self.box.ledger([])  # no week yet, and fresh marks: a run with nothing to say
        self.box.marks({"BTC": 90000})
        # the BTC watch needs data/panel.csv; these tests are about the book, so it is off unless a test turns it on
        self.box.config(btc_watch=False)

    def tearDown(self):
        self.tmp.cleanup()

    def alerts(self, lines, kinds=("ALERT long ", "ALERT short ")):
        """The position lines only: with one long and one short, the basket moves with them and has its own test."""
        return [line for line in lines if line.startswith(kinds)]


class Positions(Base):
    def setUp(self):
        super().setUp()
        self.box.ledger([(WEEK, "long", "PIEVERSE"), (WEEK, "short", "EVAA")])
        self.box.panel_xs("PIEVERSE", 2.0)
        self.box.panel_xs("EVAA", 0.5)

    def test_before_the_entry_close_the_list_is_pending(self):
        before = at("2026-12-15T23:59:00Z")
        self.box.marks({"PIEVERSE": 3.0, "EVAA": 0.75, "BTC": 90000}, fetched_at=before - 60)
        self.assertEqual(self.alerts(self.box.run(before)), [])
        state = self.box.state()
        self.assertIsNone(state.get("week"))
        self.assertEqual(state["pending"]["week"], WEEK)
        self.assertEqual(state["pending"]["entry_at"], "2026-12-16T00:00:00Z")
        self.assertTrue(state["pending"]["status"].startswith("pending: enters at the close of 2026-12-15"))

    def test_after_the_entry_close_the_move_since_entry_is_alerted(self):
        after = at("2026-12-16T00:05:00Z")
        self.box.marks({"PIEVERSE": 2.248, "EVAA": 0.5, "BTC": 90000}, fetched_at=after - 60)
        self.assertEqual(self.alerts(self.box.run(after)),
                         ["ALERT long PIEVERSE +12.4% since entry 2026-12-15"])
        week = self.box.state()["week"]
        self.assertEqual((week["week"], week["entry_at"], week["exit_at"]),
                         (WEEK, "2026-12-16T00:00:00Z", "2026-12-23T00:00:00Z"))
        self.assertEqual(week["entries"], {"long PIEVERSE": 2.0, "short EVAA": 0.5})

    def test_a_short_whose_price_rises_is_a_loss(self):
        self.box.marks({"PIEVERSE": 2.0, "EVAA": 0.555, "BTC": 90000})
        self.assertEqual(self.alerts(self.box.run()),
                         ["ALERT short EVAA -11.0% since entry 2026-12-15 (price +11.0%)"])
        self.box.marks({"PIEVERSE": 2.0, "EVAA": 0.38, "BTC": 90000})
        self.assertEqual(self.alerts(self.box.run(OPEN + 900)),
                         ["ALERT short EVAA +24.0% since entry 2026-12-15 (last posted -11.0%; price -24.0%)"])

    def steps(self, prices):
        out = []
        for i, price in enumerate(prices):
            self.box.marks({"PIEVERSE": price, "EVAA": 0.5, "BTC": 90000}, fetched_at=OPEN + i * 900 - 60)
            out.append(self.alerts(self.box.run(OPEN + i * 900)))
        return out

    def test_a_position_posts_each_time_it_moves_a_step_from_the_last_post(self):
        self.assertEqual(self.steps([2.24, 2.24, 2.42, 2.46, 2.30, 2.26, 1.79]), [
            ["ALERT long PIEVERSE +12.0% since entry 2026-12-15"],
            [],
            [],  # +21%: 9 points from the +12% posted
            ["ALERT long PIEVERSE +23.0% since entry 2026-12-15 (last posted +12.0%)"],
            [],  # +15%: 8 points down
            ["ALERT long PIEVERSE +13.0% since entry 2026-12-15 (last posted +23.0%)"],  # 10 down: a fall posts
            ["ALERT long PIEVERSE -10.5% since entry 2026-12-15 (last posted +13.0%)"]])

    def test_a_reversal_from_a_posted_high_is_posted(self):
        # the review's case: +25% to -9% in four runs, a 34-point swing that never makes a new extreme
        self.assertEqual(self.steps([2.5, 2.3, 2.1, 2.02, 1.82]), [
            ["ALERT long PIEVERSE +25.0% since entry 2026-12-15"],
            ["ALERT long PIEVERSE +15.0% since entry 2026-12-15 (last posted +25.0%)"],
            ["ALERT long PIEVERSE +5.0% since entry 2026-12-15 (last posted +15.0%)"],
            [],
            ["ALERT long PIEVERSE -9.0% since entry 2026-12-15 (last posted +5.0%)"]])

    def test_a_jump_over_several_steps_posts_once(self):
        self.assertEqual(self.steps([2.7, 2.6, 3.4]), [
            ["ALERT long PIEVERSE +35.0% since entry 2026-12-15"],
            [],  # 5 points back
            ["ALERT long PIEVERSE +70.0% since entry 2026-12-15 (last posted +35.0%)"]])

    def test_late_rows_are_not_positions(self):
        self.box.ledger([(WEEK, "long", "PIEVERSE"), (WEEK, "short", "EVAA"), (WEEK, "long", "RIVER")])
        self.box.panel_xs("RIVER", 10.0)
        self.box.marks({"PIEVERSE": 2.0, "EVAA": 0.5, "RIVER": 20.0, "BTC": 90000})
        self.assertEqual(self.box.run(), [])
        self.assertNotIn("long RIVER", self.box.state()["week"]["entries"])

    def test_the_basket_spread_is_longs_minus_shorts(self):
        self.box.ledger([(WEEK, "long", "PIEVERSE"), (WEEK, "long", "INIT"), (WEEK, "short", "EVAA"),
                         (WEEK, "short", "JCT")])
        self.box.panel_xs("INIT", 1.0)
        self.box.panel_xs("JCT", 4.0)
        # longs -2.0% and -4.2% (mean -3.1%), shorts +2.0% and +2.2% (mean +2.1%): spread -5.2%
        self.box.marks({"PIEVERSE": 1.96, "INIT": 0.958, "EVAA": 0.51, "JCT": 4.088, "BTC": 90000})
        # each leg with the P&L sign, so the two add up to the spread: the shorts rose 2.1%, a short leg of -2.1%
        self.assertEqual(self.box.run(), ["ALERT basket spread -5.2% since entry 2026-12-15 "
                                          "(long leg -3.1%, short leg -2.1%)"])
        self.assertEqual(self.box.run(OPEN + 900), [])
        self.box.marks({"PIEVERSE": 2.1, "INIT": 1.03, "EVAA": 0.48, "JCT": 3.84, "BTC": 90000}, fetched_at=OPEN + 1740)
        self.assertEqual(self.box.run(OPEN + 1800), ["ALERT basket spread +8.0% since entry 2026-12-15 "
                                                     "(long leg +4.0%, short leg +4.0%; last posted -5.2%)"])

    def test_a_new_week_starts_its_steps_from_zero(self):
        self.box.ledger([("2026-12-07", "long", "PIEVERSE"), (WEEK, "long", "PIEVERSE"), (WEEK, "short", "EVAA")])
        self.box.panel_xs("PIEVERSE", 2.0, entry_date="2026-12-08", end="2026-12-09", venue="aaa")  # week 12-07's file
        handover = at("2026-12-15T12:00:00Z")  # 12-07 open (exits 12-16 00:00), 12-14 pending
        self.box.marks({"PIEVERSE": 2.24, "EVAA": 0.5, "BTC": 90000}, fetched_at=handover - 60)
        self.assertEqual(self.alerts(self.box.run(handover)),
                         ["ALERT long PIEVERSE +12.0% since entry 2026-12-08"])
        state = self.box.state()
        self.assertEqual((state["week"]["week"], state["pending"]["week"]), ("2026-12-07", WEEK))
        # the 12-14 week opens: same name, new entry (the binance file's 12-15 close, 2.0), steps from zero
        os.remove(os.path.join(self.box.paths["panel_xs"], "aaa_PIEVERSEUSDT.csv"))
        self.box.marks({"PIEVERSE": 2.24, "EVAA": 0.5, "BTC": 90000})
        self.assertEqual(self.alerts(self.box.run()), ["ALERT long PIEVERSE +12.0% since entry 2026-12-15"])
        state = self.box.state()
        self.assertEqual((state["week"]["week"], state["pending"]), (WEEK, None))
        self.assertEqual(state["week"]["posted"], {"long PIEVERSE": 12.0})

    def test_after_the_exit_close_nothing_is_open(self):
        self.box.marks({"PIEVERSE": 2.2, "EVAA": 0.5, "BTC": 90000})
        self.box.run()
        self.box.marks({"PIEVERSE": 3.0, "EVAA": 0.5, "BTC": 90000}, fetched_at=at("2026-12-23T00:10:00Z"))
        self.assertEqual(self.box.run(at("2026-12-23T00:11:00Z")), [])
        week = self.box.state()["week"]  # kept as the record of the week, no longer open
        self.assertEqual((week["week"], week["open"], week["status"]),
                         (WEEK, False, "closed at the close of 2026-12-22"))
        self.assertEqual(ia.summary(self.box.state())[:10], "week=none ")

    def test_a_ledger_read_without_the_open_week_does_not_reset_its_posts(self):
        # the review's case: a run that cannot read the ledger (a checkout rewriting it), then the same week again
        self.box.marks({"PIEVERSE": 2.5, "EVAA": 0.4, "BTC": 90000})
        self.assertEqual(len(self.box.run()), 3)  # both positions and the basket
        ledger = self.box.paths["ledger"]
        os.rename(ledger, ledger + ".away")
        self.box.marks({"PIEVERSE": 2.5, "EVAA": 0.4, "BTC": 90000}, fetched_at=OPEN + 840)
        self.assertEqual(self.box.run(OPEN + 900), ["NOTE position alerts off: results/ls_ledger.csv missing"])
        os.rename(ledger + ".away", ledger)
        self.box.marks({"PIEVERSE": 2.5, "EVAA": 0.4, "BTC": 90000}, fetched_at=OPEN + 1740)
        self.assertEqual(self.box.run(OPEN + 1800), [])
        with mock.patch.object(ia, "read_ledger", side_effect=UnicodeDecodeError("utf-8", b"", 0, 1, "bad")):
            self.box.run(OPEN + 2700)  # any other read error: the same
        self.box.ledger([("2026-12-07", "long", "PIEVERSE")])  # read with the open week's rows missing: the same
        self.box.run(OPEN + 3600)
        self.box.ledger([(WEEK, "long", "PIEVERSE"), (WEEK, "short", "EVAA")])
        self.box.marks({"PIEVERSE": 2.5, "EVAA": 0.4, "BTC": 90000}, fetched_at=OPEN + 4440)
        self.assertEqual(self.box.run(OPEN + 4500), [])
        self.assertEqual(self.box.state()["week"]["posted"], {"long PIEVERSE": 25.0, "short EVAA": 20.0})

    def test_a_list_written_after_its_entry_close_is_said_on_each_line(self):
        # the refresh ran on 2026-12-17, after the 2026-12-16 00:00 entry close (an outage, say): the owner could not
        # have entered at that close
        self.box.ledger([(WEEK, "long", "PIEVERSE", "2026-12-17"), (WEEK, "short", "EVAA", "2026-12-17")])
        self.box.marks({"PIEVERSE": 2.24, "EVAA": 0.5, "BTC": 90000})
        self.assertEqual(self.box.run(), [
            "ALERT basket spread +12.0% since entry 2026-12-15 (long leg +12.0%, short leg +0.0%; listed 2026-12-17, "
            "after the entry close)",
            "ALERT long PIEVERSE +12.0% since entry 2026-12-15 (listed 2026-12-17, after the entry close)"])
        self.assertEqual(self.box.state()["week"]["late"], {"long PIEVERSE": "2026-12-17", "short EVAA": "2026-12-17"})
        # listed on the entry row's own day is before its close at 00:00 the next day: on time
        self.box.ledger([(WEEK, "long", "PIEVERSE", ENTRY), (WEEK, "short", "EVAA", ENTRY)])
        self.box.marks({"PIEVERSE": 2.5, "EVAA": 0.5, "BTC": 90000})
        self.assertEqual(self.alerts(self.box.run(OPEN + 900)),
                         ["ALERT long PIEVERSE +25.0% since entry 2026-12-15 (last posted +12.0%)"])

    def test_the_entry_comes_from_the_first_file_with_a_year_of_closes(self):
        # load_xs skips a file with fewer than 365 closes, so the next file for the symbol wins
        self.box.panel_xs("PIEVERSE", 9.0, venue="aaa", days=100)
        self.box.marks({"PIEVERSE": 2.2, "EVAA": 0.5, "BTC": 90000})
        self.assertEqual(self.alerts(self.box.run()), ["ALERT long PIEVERSE +10.0% since entry 2026-12-15"])
        self.assertEqual(self.box.state()["week"]["entries"]["long PIEVERSE"], 2.0)

    def test_names_that_cannot_be_watched_are_named_once_a_week(self):
        self.box.ledger([(WEEK, "long", "PIEVERSE"), (WEEK, "short", "EVAA"), (WEEK, "short", "JCT"),
                         (WEEK, "long", "SKYAI")])
        self.box.panel_xs("JCT", 4.0)
        self.box.panel_xs("SKYAI", 1.0, entry_date="2026-12-14", end="2026-12-14")  # no 12-15 row yet
        early = at("2026-12-16T03:00:00Z")  # inside the grace hours: a missing entry row is not news yet
        self.box.marks({"PIEVERSE": 2.0, "EVAA": 0.5, "SKYAI": 1.0, "BTC": 90000}, fetched_at=early - 60)
        self.assertEqual(self.box.run(early), ["NOTE week 2026-12-14 not watched: short JCT (no live mark)"])
        self.box.marks({"PIEVERSE": 2.0, "EVAA": 0.5, "SKYAI": 1.0, "BTC": 90000})
        self.assertEqual(self.box.run(), ["NOTE week 2026-12-14 not watched: long SKYAI (no 2026-12-15 close on "
                                          "the panel)"])
        self.assertEqual(self.box.run(OPEN + 900), [])
        self.assertEqual(self.box.state()["week"]["unwatched"],
                         {"short JCT": "no live mark", "long SKYAI": "no 2026-12-15 close on the panel"})

    def test_a_mark_far_from_the_entry_is_another_contract(self):
        self.box.marks({"PIEVERSE": 2000.0, "EVAA": 0.5, "BTC": 90000})
        self.assertEqual(self.box.run(), ["NOTE week 2026-12-14 not watched: long PIEVERSE (live mark far from the "
                                          "entry, another contract or a real jump)"])

    def follow(self, prices, start=0):
        """EVAA (short, entry 0.5) marked at each price, 15 minutes apart; None is no mark. PIEVERSE stays flat."""
        out = []
        for i, price in enumerate(prices, start):
            marks = {"PIEVERSE": 2.0, "EVAA": price, "BTC": 90000}
            self.box.marks({k: v for k, v in marks.items() if v is not None}, fetched_at=OPEN + i * 900 - 60)
            out.append(self.alerts(self.box.run(OPEN + i * 900), ("ALERT short ", "NOTE ")))
        return out

    def test_one_bad_mark_does_not_lock_a_name_out(self):
        # the review's case: a bad mark inside 5x of the entry is accepted, and against that mark alone every true
        # one after it was 'another contract' for the rest of the week, so a real loss was silent
        self.assertEqual(self.follow([2.4, 0.45, 0.6]), [
            ["ALERT short EVAA -380.0% since entry 2026-12-15 (price +380.0%)"],
            ["ALERT short EVAA +10.0% since entry 2026-12-15 (last posted -380.0%; price -10.0%)"],
            ["ALERT short EVAA -20.0% since entry 2026-12-15 (last posted +10.0%; price +20.0%)"]])

    def test_a_jump_across_a_gap_in_the_marks_is_named_as_maybe_real(self):
        self.follow([0.5])
        # two days without a mark, then 5.5x: it cannot be told from another contract, so the line says both
        self.assertEqual(self.follow([2.75, 2.8, 2.4], start=192), [
            ["NOTE week 2026-12-14 not watched: short EVAA (live mark far from the entry and the last one, another "
             "contract or a real jump)"], [],
            ["ALERT short EVAA -380.0% since entry 2026-12-15 (price +380.0%)"]])  # back inside: watched again

    def test_a_name_lost_for_another_reason_or_again_later_is_said_again(self):
        # the review's case: a name whose one line of the week was used (a bad mark) lost its mark for good unsaid
        far = "live mark far from the entry and the last one, another contract or a real jump"
        out = self.follow([0.5, 4.5, 0.75, None, None, 0.75, None])
        self.assertEqual([lines[0] if lines else None for lines in out], [
            None, f"NOTE week 2026-12-14 not watched: short EVAA ({far})",
            "ALERT short EVAA -50.0% since entry 2026-12-15 (price +50.0%)",
            "NOTE week 2026-12-14 not watched: short EVAA (no live mark)", None, None,
            None])  # back for one run, gone again within six hours: the last line about its marks still holds
        # watched again a day later, then gone: said again, once
        self.assertEqual(self.follow([0.75, None, None], start=100),
                         [[], ["NOTE week 2026-12-14 not watched: short EVAA (no live mark)"], []])

    def test_a_name_outside_the_store_and_then_not_on_binance_is_said_twice(self):
        # the store's reason is 'not a listing problem' in the RUNBOOK; marks.json without the name is one
        os.remove(self.box.paths["marks"])
        os.makedirs(self.box.paths["store"])
        t = int(OPEN) - 300
        Path(self.box.paths["store"], "PIEVERSEUSDT_PERP.A.csv").write_text(f"t,o,h,l,c,v\n{t - 300},1,1,1,1,0\n"
                                                                            f"{t},2,2,2,2,0\n")
        self.assertEqual(self.box.run(), ["NOTE week 2026-12-14 not watched: short EVAA (not in the top-100 5-minute "
                                          "store)"])
        self.assertEqual(self.follow([None, None], start=1),
                         [["NOTE week 2026-12-14 not watched: short EVAA (no live mark)"], []])

    def test_a_squeeze_past_the_ratio_is_still_a_move(self):
        # the review's case: a short squeezed past 3x and on is followed, run to run; only a jump of the ratio or
        # more between two runs (1000x: another contract) stops it
        prices = [1.45, 1.6, 2.6, 2600.0]
        out = []
        for i, price in enumerate(prices):
            self.box.marks({"PIEVERSE": 2.0, "EVAA": price, "BTC": 90000}, fetched_at=OPEN + i * 900 - 60)
            out.append(self.alerts(self.box.run(OPEN + i * 900), ("ALERT short ", "NOTE ")))
        self.assertEqual(out, [
            ["ALERT short EVAA -190.0% since entry 2026-12-15 (price +190.0%)"],
            ["ALERT short EVAA -220.0% since entry 2026-12-15 (last posted -190.0%; price +220.0%)"],
            ["ALERT short EVAA -420.0% since entry 2026-12-15 (last posted -220.0%; price +420.0%)"],  # 5.2x entry
            ["NOTE week 2026-12-14 not watched: short EVAA (live mark far from the entry and the last one, another "
             "contract or a real jump)"]])

    def test_the_five_minute_store_stands_in_until_the_live_daemon_writes_marks(self):
        os.remove(self.box.paths["marks"])
        os.makedirs(self.box.paths["store"])
        newest = int(OPEN) - 300
        for sym, close, t in (("PIEVERSE", 2.3, newest), ("EVAA", 0.6, newest - 3600), ("BTC", 90000, newest)):
            Path(self.box.paths["store"], f"{sym}USDT_PERP.A.csv").write_text(
                f"t,o,h,l,c,v\n{t - 300},1,1,1,1,0\n{t},{close},{close},{close},{close},0\n")
        # EVAA's newest row is an hour old: left out, so only PIEVERSE moves. Its NOTE says the store, not Binance:
        # the store has the top 100 by open interest only
        self.assertEqual(self.box.run(), ["NOTE week 2026-12-14 not watched: short EVAA (not in the top-100 5-minute "
                                          "store)",
                                          "ALERT long PIEVERSE +15.0% since entry 2026-12-15"])
        self.assertTrue(self.box.state()["marks"]["fresh"])
        self.assertEqual(self.box.state()["marks"]["source"], "data/intraday/5m")


class Marks(Base):
    def setUp(self):
        super().setUp()
        self.box.ledger([(WEEK, "long", "PIEVERSE")])
        self.box.panel_xs("PIEVERSE", 2.0)

    def test_stale_marks_post_one_line_in_six_hours_and_no_alert(self):
        self.box.marks({"PIEVERSE": 3.0, "BTC": 90000}, fetched_at=OPEN - 47 * 60)
        self.assertEqual(self.box.run(), ["STALE live marks 47 min old (data/intraday/marks.json, "
                                          "2026-12-17T09:13:00Z): no position or BTC alerts until they are fresh"])
        self.assertEqual(self.box.run(OPEN + 900), [])
        self.assertEqual(self.box.run(OPEN + 5 * 3600), [])
        self.assertEqual(len(self.box.run(OPEN + 6 * 3600 + 1)), 1)
        self.assertFalse(self.box.state()["marks"]["fresh"])
        # fresh again: the move is alerted
        self.box.marks({"PIEVERSE": 3.0, "BTC": 90000}, fetched_at=OPEN + 7 * 3600)
        self.assertEqual(self.box.run(OPEN + 7 * 3600 + 60),
                         ["ALERT long PIEVERSE +50.0% since entry 2026-12-15"])

    def test_missing_files_are_said_and_nothing_raises(self):
        empty = Box(os.path.join(self.tmp.name, "empty"))
        lines = empty.run()
        self.assertEqual(lines, [
            "STALE no live marks (no data/intraday/marks.json and no 5-minute store rows): no position or BTC alerts "
            "until the live daemon writes them",
            "NOTE position alerts off: results/ls_ledger.csv missing",
            "NOTE risk alerts off: dashboard/keys/risk.json missing or unreadable"])
        self.assertEqual(empty.run(OPEN + 900), [])  # once in six hours
        Path(empty.paths["marks"]).write_text("{not json")
        self.assertEqual(empty.run(OPEN + 7 * 3600)[0],
                         "STALE no live marks (data/intraday/marks.json unreadable): no position or BTC alerts until "
                         "the live daemon writes them")

    def test_a_broken_section_is_an_error_line_and_the_rest_still_runs(self):
        self.box.marks({"PIEVERSE": 2.2, "BTC": 90000})
        self.box.risk(state=None)
        lines = self.box.run()
        self.assertEqual(lines, ["ERROR regime_alerts risk: ValueError: dashboard/keys/risk.json has no state or dial",
                                 "ALERT long PIEVERSE +10.0% since entry 2026-12-15"])
        self.assertEqual(self.box.run(OPEN + 900), [])


class Risk(Base):
    def at(self, now):
        self.box.marks({"BTC": 90000}, fetched_at=now - 60)
        return self.box.run(now)

    def test_the_first_card_is_recorded_then_changes_are_posted(self):
        self.assertEqual(self.at(OPEN), [])  # Base wrote the card; the first run records it
        self.box.risk(dial=0.1532)  # a daily vol-scalar drift
        self.assertEqual(self.at(OPEN + 900), [])
        self.box.risk(dial=0.1962)  # 0.0530 from the dial last posted (0.1432): drift adds up
        self.assertEqual(self.at(OPEN + 1800),
                         ["ALERT risk dial 0.14 -> 0.20 (state risk_off_trend_down), card 2026-12-16"])
        self.box.risk(as_of="2026-12-18", state="neutral", dial=0.70)
        self.assertEqual(self.at(OPEN + 2700),
                         ["ALERT risk state risk_off_trend_down -> neutral (dial 0.20 -> 0.70), card 2026-12-18"])
        self.assertEqual(self.at(OPEN + 3600), [])
        self.assertEqual(self.box.state()["risk"], {"state": "neutral", "dial": 0.7, "as_of": "2026-12-18"})


class Cap(Base):
    def test_more_than_eight_lines_end_with_n_more(self):
        names = [f"N{i:02d}" for i in range(12)]
        self.box.ledger([(WEEK, "long", n) for n in names])
        for n in names:
            self.box.panel_xs(n, 1.0)
        self.box.marks({**{n: 1.15 + i / 100 for i, n in enumerate(names)}, "BTC": 90000})
        lines = self.box.run()
        self.assertEqual(len(lines), 8)
        self.assertEqual(lines[0], "ALERT long N11 +26.0% since entry 2026-12-15")  # the biggest first
        self.assertEqual(lines[-1],
                         "+5 more: long N04 +19%, long N03 +18%, long N02 +17%, long N01 +16%, long N00 +15%")
        self.assertEqual(self.box.run(OPEN + 900), [])  # the five count as posted

    def test_the_week_s_unwatched_names_go_ahead_of_the_positions(self):
        # the review's case: a first run with more position lines than the cap must not cut the names to a count
        names = [f"N{i:02d}" for i in range(9)]
        self.box.ledger([(WEEK, "long", n) for n in names] + [(WEEK, "short", "JCT"), (WEEK, "short", "SKYAI")])
        for n in names + ["JCT", "SKYAI"]:
            self.box.panel_xs(n, 1.0)
        self.box.marks({**{n: 1.15 for n in names}, "BTC": 90000})  # no mark for JCT or SKYAI
        lines = self.box.run()
        self.assertEqual(lines[0], "NOTE week 2026-12-14 not watched: short JCT, short SKYAI (no live mark)")
        self.assertEqual(len(lines), 8)

    def test_the_config_overrides_the_defaults(self):
        self.box.config(btc_watch=False, position_step_pct=5, max_lines=3, step_size=4, basket_step_pct=-1)
        self.box.ledger([(WEEK, "long", "PIEVERSE")])
        self.box.panel_xs("PIEVERSE", 2.0)
        self.box.marks({"PIEVERSE": 2.12, "BTC": 90000})
        self.assertEqual(self.box.run(), [
            "ALERT long PIEVERSE +6.0% since entry 2026-12-15",
            "NOTE ops/alerts.json: unknown key step_size ignored; basket_step_pct=-1 is not valid, 5.0 used"])

    def test_a_quoted_number_is_a_note_not_a_crash(self):
        # the review's case: "15" in quotes made every run raise TypeError, so no alert at all went out
        self.box.config(btc_watch=False, position_step_pct="15", watch_max_per_day=0, mark_sanity_ratio=True)
        self.box.ledger([(WEEK, "long", "PIEVERSE")])
        self.box.panel_xs("PIEVERSE", 2.0)
        self.box.marks({"PIEVERSE": 2.2, "BTC": 90000})
        self.assertEqual(self.box.run(), [
            "ALERT long PIEVERSE +10.0% since entry 2026-12-15",
            "NOTE ops/alerts.json: position_step_pct=\"15\" is not valid, 10.0 used; watch_max_per_day=0 is not valid, "
            "6 used; mark_sanity_ratio=true is not valid, 5.0 used"])


def btc_panel(path, end="2026-12-16"):
    """BTC flat at 50k for 400 days, up to 120k over 150 days, down to 70k over the last 30: below both the 200-day
    and the weekly band, with the 200-day level under the band."""
    closes = np.concatenate([np.full(400, 50_000.0), np.linspace(50_000, 120_000, 150),
                             np.linspace(120_000, 70_000, 30)])
    index = pd.date_range(end=end, periods=len(closes), freq="D")
    pd.DataFrame({"btc_price": closes}, index=index.rename("date")).to_csv(path)
    return pd.Series(closes, index=index.tz_localize("UTC"))


class Watch(Base):
    def setUp(self):
        super().setUp()
        self.box.config()  # the watch on
        self.close = btc_panel(self.box.paths["panel"])
        self.levels, why = ia.watch_levels(self.close, "2026-12-16")
        self.assertIsNone(why)

    def test_the_levels_are_where_the_card_inputs_flip(self):
        lv = self.levels
        self.assertEqual(lv["date"], "2026-12-17")
        today = pd.Timestamp("2026-12-17", tz="UTC")
        for price in (lv["sma200_level"] * (1 - 1e-7), lv["sma200_level"] * (1 + 1e-7), lv["band_lo"] * (1 - 1e-7),
                      lv["band_lo"] * (1 + 1e-7), lv["band_hi"] * (1 - 1e-7), lv["band_hi"] * (1 + 1e-7), 65_000.0,
                      150_000.0):
            with self.subTest(price=price):
                close = pd.concat([self.close, pd.Series([price], index=[today])])
                row = readings(pd.DataFrame({"btc_price": close}), pd.DataFrame(index=close.index)).loc[today]
                mine = ia.at_price(price, lv)
                self.assertEqual(row["btc_vs_200d"] >= 0, mine["btc_vs_200d"] >= 0)
                self.assertAlmostEqual(row["btc_vs_200d"], mine["btc_vs_200d"], places=6)
                self.assertEqual(row["weekly_position"], mine["weekly_position"])
                self.assertAlmostEqual(row["weekly_distance"], mine["weekly_distance"], places=6)

    def test_today_s_close_does_not_move_today_s_band(self):
        # what watch_levels relies on, read at today's row itself. Sunday is the case that matters: its close is the
        # week's last, and only the band's shift(1) keeps it out of the band it is judged against
        for day in ("2026-12-17", "2026-12-20"):  # a Thursday and a Sunday
            with self.subTest(day=day):
                today = pd.Timestamp(day, tz="UTC")
                close = btc_panel(os.path.join(self.tmp.name, "p.csv"), end=ia.add_days(day, -1))
                low, high = (weekly_band(pd.concat([close, pd.Series([price], index=[today])])).loc[today]
                             for price in (1.0, 1e9))
                self.assertEqual(low.tolist(), high.tolist())
                self.assertTrue(np.isfinite(low.to_numpy()).all())

    def test_a_cross_of_the_200_day_level_is_watched_once_with_the_state_it_would_give(self):
        lv = self.levels
        self.assertLess(lv["sma200_level"] + 100, lv["band_lo"])  # the scenario: above the 200-day, below the band
        price = round(lv["sma200_level"] + 100)
        self.box.marks({"BTC": price})
        expected = (f"WATCH BTC {price:,.0f} above its 200-day level {lv['sma200_level']:,.0f}: btc_vs_200d below -> "
                    "above if it closes there on 2026-12-17; risk state would be neutral (now risk_off_trend_down); "
                    "provisional, decided at the close")
        self.assertEqual(self.box.run(), [expected])
        self.assertEqual(self.box.run(OPEN + 900), [])
        back = round(lv["sma200_level"] - 100)
        self.box.marks({"BTC": back}, fetched_at=OPEN + 1740)
        self.assertEqual(self.box.run(OPEN + 1800), [
            f"WATCH BTC {back:,.0f} back below its 200-day level {lv['sma200_level']:,.0f}: no btc_vs_200d flip if it "
            "closes there on 2026-12-17; risk state stays risk_off_trend_down; provisional, decided at the close"])
        # across again: said again, so the last line always names the side price is on (the review's whipsaw)
        self.box.marks({"BTC": price}, fetched_at=OPEN + 2640)
        self.assertEqual(self.box.run(OPEN + 2700), [expected])
        self.box.marks({"BTC": price + 50}, fetched_at=OPEN + 3540)
        self.assertEqual(self.box.run(OPEN + 3600), [])  # the same side

    def test_a_whipsaw_posts_each_side_change_up_to_the_day_s_cap(self):
        self.box.config(watch_max_per_day=3)
        level = self.levels["sma200_level"]
        up, down = round(level + 100), round(level - 100)
        cross = (f"WATCH BTC {up:,.0f} above its 200-day level {level:,.0f}: btc_vs_200d below -> above if it closes "
                 "there on 2026-12-17; risk state would be neutral (now risk_off_trend_down); provisional, decided at "
                 "the close")
        back = (f"WATCH BTC {down:,.0f} back below its 200-day level {level:,.0f}: no btc_vs_200d flip if it closes "
                "there on 2026-12-17; risk state stays risk_off_trend_down; provisional, decided at the close")
        out = []
        for i, price in enumerate((up, down, up, down, up)):
            self.box.marks({"BTC": price}, fetched_at=OPEN + i * 900 - 60)
            out.append(self.box.run(OPEN + i * 900))
        self.assertEqual(out, [[cross], [back],
                               [cross + "; last btc_vs_200d WATCH today (3 of 3), later crossings not posted"], [], []])

    def test_the_hysteresis_is_said(self):
        self.box.risk(changed_on="2026-12-14")  # 3 days in the state at today's close
        price = round(self.levels["band_hi"] * 1.10)  # above both: risk_on_trend by the rules
        self.box.marks({"BTC": price})
        lines = self.box.run()
        self.assertEqual(len(lines), 2)
        self.assertTrue(all(line.endswith("risk state stays risk_off_trend_down (hysteresis, 3 of 5 days); "
                                          "provisional, decided at the close") for line in lines), lines)
        self.assertTrue(lines[1].startswith(f"WATCH BTC {price:,.0f} above the weekly band "
                                            f"{self.levels['band_lo']:,.0f}-{self.levels['band_hi']:,.0f}: "
                                            "weekly_band below -> above"), lines)

    def test_no_watch_before_the_morning_build(self):
        self.box.marks({"BTC": 200_000}, fetched_at=at("2026-12-18T03:00:00Z"))
        self.assertEqual(self.box.run(at("2026-12-18T03:01:00Z")), [])  # card 12-16 is not yesterday's
        self.assertIn("morning build", self.box.state()["watch"]["off"])

    def test_no_panel_or_no_price_leaves_the_watch_off_without_a_post(self):
        os.remove(self.box.paths["panel"])
        self.assertEqual(self.box.run(), [])
        self.assertEqual(self.box.state()["watch"]["off"], "data/panel.csv missing")
        btc_panel(self.box.paths["panel"])
        self.box.marks({"BTC": 200_000}, fetched_at=OPEN - 3600)  # past both levels, but stale: no watch
        self.assertEqual([line[:5] for line in self.box.run(OPEN + 900)], ["STALE"])
        self.assertEqual(self.box.state()["watch"]["off"], "data/panel.csv missing")  # not even read
        # fresh marks and the panel back: on again the same day (it stayed off until the next UTC day)
        self.box.marks({"BTC": 200_000}, fetched_at=OPEN + 1740)
        self.assertEqual([line[:17] for line in self.box.run(OPEN + 1800)], ["WATCH BTC 200,000"] * 2)
        self.assertIsNone(self.box.state()["watch"]["off"])

    def test_a_panel_that_does_not_end_on_the_card_day_is_off(self):
        btc_panel(self.box.paths["panel"], end="2026-12-15")
        self.box.marks({"BTC": 200_000})
        self.assertEqual(self.box.run(), [])
        self.assertEqual(self.box.state()["watch"]["off"], "data/panel.csv ends 2026-12-15, the card is for 2026-12-16")


class Main(Base):
    def call(self, *argv):
        out = io.StringIO()
        with mock.patch.dict(ia.PATHS, self.box.paths), redirect_stdout(out):
            code = ia.main(list(argv))
        return code, out.getvalue()

    def test_posts_are_prefixed_and_end_closes_the_output(self):
        self.box.ledger([(WEEK, "long", "PIEVERSE")])
        self.box.panel_xs("PIEVERSE", 2.0)
        self.box.marks({"PIEVERSE": 2.2, "BTC": 90000}, fetched_at=OPEN - 60)
        with mock.patch.object(ia.time, "time", return_value=OPEN):
            code, out = self.call("--dry-run")
            self.assertFalse(os.path.exists(self.box.paths["state"]))
            self.assertEqual(out.splitlines()[0], "POST ALERT long PIEVERSE +10.0% since entry 2026-12-15")
            code, out = self.call()
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertEqual(lines[-1], "END regime_alerts lines=1 week=2026-12-14 pending=none marks_age_min=1.0 "
                                    "risk=risk_off_trend_down")
        self.assertTrue(os.path.exists(self.box.paths["state"]))

    def test_a_state_that_cannot_be_written_posts_nothing(self):
        self.box.ledger([(WEEK, "long", "PIEVERSE")])
        self.box.panel_xs("PIEVERSE", 2.0)
        self.box.marks({"PIEVERSE": 2.2, "BTC": 90000}, fetched_at=OPEN - 60)
        with mock.patch.object(ia.time, "time", return_value=OPEN), \
                mock.patch.object(ia, "write_atomic", side_effect=OSError(28, "No space left on device")):
            code, out = self.call()
        self.assertEqual(code, 0)
        self.assertEqual(out, "FAIL regime_alerts: ops/alerts_state.json not written (OSError: [Errno 28] No space "
                              "left on device); nothing posted, alerts held\n")

    def test_the_line_for_a_state_not_written_is_the_same_at_every_run(self):
        # the review's case: the error named the temp file, whose name holds the process id, so the wrapper saw a new
        # crash line at each run and posted 96 a day
        def refuse(path, mode="r", *args, **kwargs):
            if "w" in mode:
                raise PermissionError(13, "Permission denied", path)
            return open(path, mode, *args, **kwargs)

        import alt_ls_board
        out = []
        for pid in (5638, 5663):
            with mock.patch.object(ia.time, "time", return_value=OPEN), mock.patch("os.getpid", return_value=pid), \
                    mock.patch.object(alt_ls_board, "open", refuse, create=True):
                out.append(self.call()[1])
        self.assertEqual(out, ["FAIL regime_alerts: ops/alerts_state.json not written (PermissionError: [Errno 13] "
                               "Permission denied); nothing posted, alerts held\n"] * 2)


if __name__ == "__main__":
    unittest.main()
