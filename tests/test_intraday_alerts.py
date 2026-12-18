"""scripts/intraday_alerts.py (2026-12-17): intraday Telegram alerts for the long/short list, the paper desk and the risk card.

Every input is a file in a temporary folder: no vendor call, no daemon, no procmgr. The ledger week 2026-12-14 is
entered at the close of the 2026-12-15 row, which is 2026-12-16 00:00 UTC, and exits at 2026-12-23 00:00 UTC.
"""

import copy
import csv
import io
import json
import os
import shutil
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
sys.path.insert(0, str(ROOT / "tests"))
import intraday_alerts as ia  # noqa: E402
from regime_tester import results_io  # noqa: E402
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
            "desk": str(self.dir / "dashboard" / "keys" / "desk.json"), "desk_config": str(self.dir / "ops" / "desk.json"),
            "desk_faults": str(self.dir / "ops" / "desk_refused.json"), "ls2": str(self.dir / "dashboard" / "keys" / "ls2.json"),
            "results": str(self.dir / "results"),
        }
        assert set(self.paths) == set(ia.PATHS)  # a path left out would be the repository's own file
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

    def write(self, path, value):
        Path(self.paths[path]).write_text(value if isinstance(value, str) else json.dumps(value))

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


# ---------------------------------------------------------------- the paper desk and the LS2 study (2026-12-18)
with open(ROOT / "tests" / "fixtures" / "desk_key.json") as handle:
    DESK_CASES = json.load(handle)["cases"]  # whole keys, made by the desk itself
with open(ROOT / "tests" / "fixtures" / "ls2_key.json") as handle:
    LS2_CASES = json.load(handle)["cases"]
NEXT, NEXT_ENTRY = "2026-12-21", "2026-12-22"  # the desk's first week: the board's week after WEEK
HELD = at("2026-12-25T10:00:00Z")  # a Friday of it, with Thursday's close booked


def paper_key(longs, shorts, week=NEXT, as_of="2026-12-24", down=0.0, **change):
    """A running desk's key: each of the names at 1.25% of the book, entered and marked at 1.0 unless {name: (entry, mark)}."""
    key = copy.deepcopy(DESK_CASES["running"])
    prices = {**{n: (1.0, 1.0) for n in (*longs, *shorts)}, **change.pop("prices", {})}
    rows = [{"symbol": n, "side": side, "weight_pct": 1.25, "entry": prices[n][0], "mark": prices[n][1]}
            for side, names in (("long", longs), ("short", shorts)) for n in names]
    size = {side: sum(1.25 * r["mark"] / r["entry"] for r in rows if r["side"] == side) for side in ("long", "short")}
    key.update(week=week, entry_date=ia.add_days(week, 1), exit_date=ia.add_days(week, 8), as_of=as_of, positions=rows,
               written_at=f"{ia.add_days(as_of, 1)}T01:50:00Z",
               exposure={"long_pct": size["long"], "short_pct": size["short"], "btc_hedge_pct": 0.0})
    key["book"].update(index=100.0 - down, drawdown_pct=down)
    key["alerts"] = {"week": week, "index_last_close": 100.0 - down, "peak_index": 100.0,
                     "legs": [{k: r[k] for k in ("symbol", "side", "weight_pct", "entry")} for r in rows]}
    key["nav"] = {"date": [as_of], "index": [100.0 - down]}
    key.update(change)
    return key


def trade(name, was, to):
    return {"action": "buy" if to > was else "sell", "symbol": name, "from_pct": was, "to_pct": to}


class Desk(Base):
    """The board's week of 2026-12-21 and the desk's, both entered at the close of the 22nd, at 1.0."""

    def setUp(self):
        super().setUp()
        self.box.ledger([(NEXT, "long", "INIT"), (NEXT, "short", "ZRO"), (NEXT, "short", "JCT")])
        for name in ("INIT", "ZRO", "JCT"):
            self.box.panel_xs(name, 1.0, entry_date=NEXT_ENTRY, end="2026-12-24")
        self.box.write("desk_config", {"enabled": True, "epoch": 1, "first_rule": "ALT_LS", "side_pct": 10, "brake_pct": 10})
        self.desk(paper_key(["INIT"], ["ZRO", "JCT"]))

    def desk(self, key):
        self.box.write("desk", key)

    def at(self, now, **marks):
        """One pass at `now`; what is not named is marked at 1.0, and None is no mark."""
        marks = {"BTC": 90000, "INIT": 1.0, "ZRO": 1.0, "JCT": 1.0, **marks}
        self.box.marks({k: v for k, v in marks.items() if v is not None}, fetched_at=now - 60)
        return self.box.run(now)


class PaperPositions(Desk):
    def test_a_line_says_what_the_position_is_and_does_to_the_paper_book(self):
        self.assertEqual(self.at(HELD, INIT=1.12, ZRO=1.48), [
            "ALERT basket spread -12.0% since entry 2026-12-22 (long leg +12.0%, short leg -24.0%)",
            "ALERT short ZRO -48.0% since entry 2026-12-22 (price +48.0%; 1.25% of the paper book, costs 0.60%)",
            "ALERT long INIT +12.0% since entry 2026-12-22 (1.25% of the paper book, adds 0.15%)"])
        self.assertEqual(self.at(HELD + 900, INIT=1.12, ZRO=1.48), [])
        self.assertEqual(self.alerts(self.at(HELD + 1800, INIT=1.12, ZRO=1.2)), [
            "ALERT short ZRO -20.0% since entry 2026-12-22 (last posted -48.0%; price +20.0%; 1.25% of the paper book, costs "
            "0.25%)"])

    def test_a_name_of_the_board_that_the_desk_does_not_hold(self):
        self.desk(paper_key(["INIT"], ["JCT"]))
        self.assertEqual(self.alerts(self.at(HELD, ZRO=1.2)), [
            "ALERT short ZRO -20.0% since entry 2026-12-22 (price +20.0%; not in the paper book)"])

    def test_a_name_that_only_the_desk_holds_is_watched_from_the_desk_s_entry(self):
        # after the LS2 verdict the two lists have little in common, and the names the paper book loses on are the desk's
        self.desk(paper_key(["INIT"], ["EVAA"], rule="LS2_THREE", prices={"EVAA": (4.0, 4.0)}))
        self.assertEqual(self.at(HELD, EVAA=5.0, ZRO=1.21, JCT=0.8, INIT=1.06), [
            # the basket is the board's three names, and says that it is not the paper book
            "ALERT basket spread +5.5% since entry 2026-12-22 (long leg +6.0%, short leg -0.5%; the board's list, not the "
            "paper book)",
            "ALERT short EVAA -25.0% since entry 2026-12-22 (price +25.0%; 1.25% of the paper book, costs 0.31%)",
            "ALERT short ZRO -21.0% since entry 2026-12-22 (price +21.0%; not in the paper book)",
            "ALERT short JCT +20.0% since entry 2026-12-22 (price -20.0%; not in the paper book)"])
        self.assertEqual(self.at(HELD + 900, EVAA=None, ZRO=1.21, JCT=0.8, INIT=1.06),
                         ["NOTE week 2026-12-21 not watched: short EVAA (no live mark)"])

    def test_a_week_that_only_the_desk_has_is_watched(self):
        self.box.ledger([(WEEK, "long", "INIT")])
        self.assertEqual(self.at(HELD, ZRO=1.2), [
            "ALERT short ZRO -20.0% since entry 2026-12-22 (price +20.0%; 1.25% of the paper book, costs 0.25%)"])

    def test_a_coin_held_the_other_way_posts_once_and_as_the_paper_book_has_it(self):
        self.desk(paper_key(["ZRO"], ["INIT"], rule="LS2_THREE"))
        self.assertEqual(self.alerts(self.at(HELD, ZRO=1.2)), [
            "ALERT long ZRO +20.0% since entry 2026-12-22 (1.25% of the paper book, adds 0.25%)"])

    def test_no_entry_row_on_the_panel_takes_the_desk_s_price(self):
        self.box.panel_xs("ZRO", 1.0, entry_date=NEXT_ENTRY, end="2026-12-21")
        self.assertEqual(self.alerts(self.at(HELD, ZRO=1.2)), [
            "ALERT short ZRO -20.0% since entry 2026-12-22 (price +20.0%; 1.25% of the paper book, costs 0.25%)"])

    def test_without_a_key_for_the_open_week_every_line_is_as_before(self):
        before = ["ALERT basket spread -12.0% since entry 2026-12-22 (long leg +12.0%, short leg -24.0%)",
                  "ALERT short ZRO -48.0% since entry 2026-12-22 (price +48.0%)",
                  "ALERT long INIT +12.0% since entry 2026-12-22"]
        fresh = paper_key(["INIT"], ["ZRO", "JCT"])
        old = {**fresh, "as_of": "2026-12-22"}  # its close was the 23rd 00:00 UTC, two days and ten hours ago
        cases = {"missing": None, "old": old, "unbooked and old": {**old, "as_of": None, "written_at": "2026-12-23T09:00:00Z"},
                 "another week": paper_key(["INIT"], ["ZRO"], week=WEEK), "waiting": DESK_CASES["waiting"],
                 "flat": {**DESK_CASES["flat"], "as_of": "2026-12-24"}, "switched off": fresh, "not JSON": "{"}
        for case, key in cases.items():
            with self.subTest(case=case):
                for name in ("desk", "state"):
                    Path(self.box.paths[name]).unlink(missing_ok=True)
                if key is not None:
                    self.desk(key)
                self.box.config(btc_watch=False, desk_lines=case != "switched off")
                self.assertEqual(self.at(HELD, INIT=1.12, ZRO=1.48), before)

    def test_a_key_just_under_two_days_old_is_used(self):
        self.desk({**paper_key(["INIT"], ["ZRO", "JCT"]), "as_of": "2026-12-23"})  # closed on the 24th 00:00 UTC
        self.assertIn("paper book", self.alerts(self.at(at("2026-12-25T23:59:00Z"), ZRO=1.2))[0])
        self.assertEqual(self.alerts(self.at(at("2026-12-26T00:01:00Z"), ZRO=1.4)),
                         ["ALERT short ZRO -40.0% since entry 2026-12-22 (last posted -20.0%; price +40.0%)"])

    def test_a_short_that_builds_to_nine_times_its_entry_posts_every_step(self):
        # four days of +6% an hour: no jump is large, so it is followed at every step, with what it costs the paper book
        now, price, out = at("2026-12-23T02:00:00Z"), 1.0, []
        last, lines = 0.0, 0
        for hour in range(96):
            price, now = min(9.0, price * 1.06), now + 3600
            got = self.alerts(self.at(now, ZRO=price))
            due = (price - 1) * 100 - last >= 10
            self.assertEqual(len(got), int(due), (hour, price))
            if due:
                lines, last, out = lines + 1, (price - 1) * 100, got
            self.desk(paper_key(["INIT"], ["ZRO", "JCT"], as_of=ia.add_days(ia.utc_day(now), -1)))
        self.assertGreater(lines, 20)
        self.assertRegex(out[0], r"^ALERT short ZRO -800\.0% since entry 2026-12-22 \(last posted -\d+\.\d%; price \+800\.0%; "
                                 r"1\.25% of the paper book, costs 10\.00%\)$")

    def test_at_the_cap_the_paper_book_s_names_stay(self):
        names = [f"N{i}" for i in range(9)]
        self.box.ledger([(NEXT, "long", n) for n in names])
        for n in names:
            self.box.panel_xs(n, 1.0, entry_date=NEXT_ENTRY, end="2026-12-24")
        self.desk(paper_key(["N7", "N8"], ["ZRO"], rule="LS2_THREE"))
        lines = self.at(HELD, **{n: 1.9 - i / 10 for i, n in enumerate(names)})  # the two the desk holds moved the least
        self.assertEqual([line.split()[2] for line in lines[:3]], ["N7", "N8", "N0"])
        self.assertEqual((len(lines), lines[-1]), (8, "+2 more: long N5 +40%, long N6 +30%"))

    def test_a_broken_key_is_one_error_line_and_the_rest_is_as_before(self):
        self.desk({**paper_key(["INIT"], ["ZRO"]), "alerts": {"week": NEXT, "legs": [{"side": "short"}]}})
        self.assertEqual(self.at(HELD, ZRO=1.2), [
            "ERROR regime_alerts desk: KeyError: 'symbol'",
            "ALERT basket spread -10.0% since entry 2026-12-22 (long leg +0.0%, short leg -10.0%)",
            "ALERT short ZRO -20.0% since entry 2026-12-22 (price +20.0%)"])
        self.assertEqual(self.at(HELD + 900, ZRO=1.2), [])


class Upgrade(Desk):
    """The box's own state of 2026-12-17: the board's week of the 14th, posted by the script as it was before the desk."""

    def setUp(self):
        super().setUp()
        self.box.ledger([(WEEK, "long", "INIT"), (WEEK, "short", "ZRO"), (NEXT, "long", "INIT"), (NEXT, "short", "ZRO")])
        for name in ("INIT", "ZRO"):
            self.box.panel_xs(name, 1.0, end="2026-12-24")  # 1.0 on the 15th and 0.9 else: so is the entry of the 22nd
        self.box.write("state", {
            "notices": {}, "pending": None, "marks": {}, "updated_at": "2026-12-17T19:15:00Z",
            "risk": {"as_of": "2026-12-16", "dial": 0.1432, "state": "risk_off_trend_down"},
            "week": {"week": WEEK, "entry_date": ENTRY, "entry_at": "2026-12-16T00:00:00Z", "exit_date": "2026-12-22",
                     "exit_at": "2026-12-23T00:00:00Z", "open": True, "status": "open: entered at the close of 2026-12-15, "
                     "exits at the close of 2026-12-22", "entries": {"long INIT": 1.0, "short ZRO": 1.0},
                     "posted": {"long INIT": 52.8, "short ZRO": -12.9}, "basket_posted": 39.9, "late": {}, "unwatched": {},
                     "last": {"long INIT": {"entry": 1.0, "mark": 1.528, "pnl_pct": 52.8, "at": "2026-12-17T19:15:00Z"},
                              "short ZRO": {"entry": 1.0, "mark": 1.129, "pnl_pct": -12.9, "at": "2026-12-17T19:15:00Z"}},
                     "unwatched_posted": {"long INIT": {}, "short ZRO": {}}}})

    def test_nothing_is_posted_again_and_nothing_is_lost(self):
        now = at("2026-12-19T12:00:00Z")
        for key in (None, DESK_CASES["waiting"]):  # before and after the desk's first run
            Path(self.box.paths["desk"]).unlink(missing_ok=True)
            if key:
                self.desk({**key, "written_at": "2026-12-19T11:50:00Z"})
            self.assertEqual(self.at(now, INIT=1.528, ZRO=1.129), [])
            now += 900
        self.assertEqual(self.alerts(self.at(now, INIT=1.4, ZRO=1.24)), [
            "ALERT long INIT +40.0% since entry 2026-12-15 (last posted +52.8%)",
            "ALERT short ZRO -24.0% since entry 2026-12-15 (last posted -12.9%; price +24.0%)"])

    def test_the_first_desk_week_from_the_freeze_to_the_first_booked_close(self):
        tuesday = {**DESK_CASES["frozen"], "planned": {
            "for_close": NEXT_ENTRY, "week": NEXT, "rule": "ALT_LS", "label": "failed_history", "epoch": 1,
            "trades": [trade("INIT", 0, 1.25), trade("ZRO", 0, -1.25), trade("BTC", 0, -0.41)], "dropped": [], "lost": []}}
        self.desk(tuesday)
        trades = ("DESK paper trades for tonight's close (Tue 22 Dec, 24:00 UTC), by a rule that failed its history test: buy "
                  "INIT 1.25%; sell short ZRO 1.25%; BTC hedge short 0.41%. Percent of the paper book.")
        self.assertEqual(self.at(at("2026-12-22T02:00:00Z"), INIT=1.528, ZRO=1.129), [trades])
        self.assertEqual(self.at(at("2026-12-22T18:00:00Z"), INIT=1.528, ZRO=1.129), [])  # a list is there: nothing is late
        # the week of the 14th is still the board's alone: its lines say nothing of a paper book that holds nothing yet
        self.assertEqual(self.alerts(self.at(at("2026-12-22T23:45:00Z"), INIT=1.4, ZRO=1.129)),
                         ["ALERT long INIT +40.0% since entry 2026-12-15 (last posted +52.8%)"])
        # the week turns at 00:00, and the desk books its entry within the hour or two: until then, as without a desk
        self.assertEqual(self.alerts(self.at(at("2026-12-23T00:15:00Z"), INIT=1.4, ZRO=0.9)),
                         ["ALERT long INIT +55.6% since entry 2026-12-22"])
        self.desk(paper_key(["INIT"], ["ZRO"], as_of=NEXT_ENTRY, prices={"INIT": (0.9, 0.9), "ZRO": (0.9, 0.9)}))
        self.assertEqual(self.at(at("2026-12-23T01:00:00Z"), INIT=1.4, ZRO=0.9), [])  # said already
        self.assertEqual(self.alerts(self.at(at("2026-12-23T05:00:00Z"), INIT=1.4, ZRO=0.99)), [
            "ALERT short ZRO -10.0% since entry 2026-12-22 (price +10.0%; 1.25% of the paper book, costs 0.12%)"])


class Brake(Desk):
    def down(self, line):
        return [one for one in line if one.startswith("DESK")]

    def test_each_step_once_at_live_prices(self):
        # two shorts of 1.25% each: a price up 100% on both is 2.5% of the book
        self.desk(paper_key(["INIT"], ["ZRO", "JCT"], down=3.0))
        live = "DESK paper book {}% below its peak at live prices (brake at 10%, decided at the daily close)"
        out = [self.down(self.at(HELD + i * 900, ZRO=x, JCT=x)) for i, x in enumerate((1.7, 1.9, 1.5, 1.9, 2.2, 2.9, 2.95))]
        self.assertEqual(out, [[], [live.format("5.1")], [], [], [], [live.format("7.6")], []])
        self.assertEqual(self.box.state()["desk"]["live"], {"drawdown_pct": 7.73, "held": 3, "marked": 3})

    def test_a_jump_over_two_steps_is_one_line(self):
        self.desk(paper_key(["INIT"], ["ZRO", "JCT"], down=3.0))
        self.assertEqual([len(self.down(self.at(HELD + i * 900, ZRO=x, JCT=x))) for i, x in enumerate((3.0, 1.0, 2.0, 3.0))],
                         [1, 0, 0, 0])

    def test_past_the_brake_live_and_then_the_stop_at_the_close_are_two_lines(self):
        self.desk(paper_key(["INIT"], ["ZRO", "JCT"], down=8.0))
        self.assertEqual(self.down(self.at(HELD, ZRO=2.0, JCT=2.0)), [
            "DESK paper book 10.3% below its peak at live prices, past the brake at 10%: if the day closes there, the whole book "
            "leaves at the next close"])
        key = {**paper_key(["INIT"], ["ZRO", "JCT"], as_of="2026-12-25", down=10.4), "status": "stopped", "status_text":
               "Stopped on Fri 25 Dec: the book was 10.4% below its peak. Everything leaves at the Sat 26 Dec close. Only you can "
               "restart it."}
        key["live"]["stopped"] = "2026-12-25"
        self.desk(key)
        stop = ("DESK paper book stopped on Fri 25 Dec: the book was 10.4% below its peak. Everything leaves at the Sat 26 Dec "
                "close. Only the owner can restart it.")
        later = at("2026-12-26T02:00:00Z")
        self.assertEqual(self.down(self.at(later, ZRO=2.0, JCT=2.0)), [stop])
        self.assertEqual(self.down(self.at(later + 900, ZRO=3.0, JCT=3.0)), [])
        # out of the market, and a day later a second stop of a later epoch
        key = copy.deepcopy(DESK_CASES["stopped"])
        key["live"]["stopped"], key["as_of"] = "2026-12-25", "2026-12-26"
        self.desk(key)
        self.assertEqual(self.down(self.at(later + 86400)), [])
        key["epoch"], key["live"]["stopped"], key["as_of"] = 2, "2026-12-27", "2026-12-27"
        self.desk(key)
        self.assertEqual(len(self.down(self.at(later + 2 * 86400))), 1)

    def test_a_book_that_holds_nothing_has_no_brake_line(self):
        # the 2026-12-18 review: after the owner raised the epoch of a stopped book, the key is waiting with the old record's
        # drawdown, and a step never said at live prices before the stop came out as news about a book that is gone
        key = copy.deepcopy(DESK_CASES["stopped"])
        key.update(status="waiting", status_text="Last record ...", as_of="2026-12-28", written_at="2026-12-29T09:50:00Z")
        key["live"]["stopped"] = None
        key["book"]["drawdown_pct"] = 10.7
        self.desk(key)
        self.assertEqual(self.down(self.at(at("2026-12-29T10:00:00Z"))), [])

    def test_the_booked_close_posts_when_no_live_price_said_it_first(self):
        self.desk(paper_key(["INIT"], ["ZRO", "JCT"], down=5.04))
        self.box.marks({"BTC": 90000}, fetched_at=HELD - 3600)  # stale
        self.assertEqual(self.down(self.box.run(HELD)), ["DESK paper book 5.0% below its peak at the Thu 24 Dec close (brake at "
                                                        "10%)"])
        self.assertEqual(self.down(self.at(HELD + 900)), [])

    def test_just_short_of_the_brake_is_not_written_as_the_brake(self):
        self.desk(paper_key(["INIT"], ["ZRO", "JCT"], down=9.97))
        self.assertIn(" 9.9% below its peak", self.down(self.at(HELD))[0])

    def test_a_close_at_a_new_peak_starts_the_steps_over_and_a_refund_does_not(self):
        key = paper_key(["INIT"], ["ZRO", "JCT"], down=5.5)
        self.desk(key)
        self.assertEqual(len(self.down(self.at(HELD))), 1)
        key["alerts"]["peak_index"], key["nav"] = 100.01, {"date": ["2026-12-23", "2026-12-24"], "index": [100.01, 94.5]}
        self.desk(key)  # late funding changed the index of days long booked: the peak is a hair higher, and as old as before
        self.assertEqual(self.down(self.at(HELD + 900)), [])
        key.update(as_of="2026-12-26", nav={"date": ["2026-12-24", "2026-12-25", "2026-12-26"], "index": [94.5, 101.0, 95.0]})
        key["book"]["drawdown_pct"], key["alerts"]["peak_index"], key["alerts"]["index_last_close"] = 5.94, 101.0, 95.0
        self.desk(key)
        self.assertEqual(len(self.down(self.at(HELD + 2 * 86400))), 1)
        self.desk({**key, "epoch": 2})
        self.assertEqual(len(self.down(self.at(HELD + 2 * 86400 + 900))), 1)

    def test_coins_without_a_price_are_counted_and_none_at_all_is_no_estimate(self):
        self.desk(paper_key(["INIT"], ["ZRO", "JCT"], down=4.0))
        self.assertEqual(self.down(self.at(HELD, ZRO=2.0, JCT=None)), [
            "DESK paper book 5.2% below its peak at live prices (brake at 10%, decided at the daily close); 2 of 3 coins have a "
            "live price"])
        self.at(HELD + 900, INIT=None, ZRO=None, JCT=None)
        self.assertIsNone(self.box.state()["desk"]["live"])

    def test_the_exit_that_is_not_booked_yet_is_not_marked_on(self):
        self.desk(paper_key(["INIT"], ["ZRO", "JCT"], as_of="2026-12-28", down=3.0))
        self.box.ledger([(NEXT, "long", "INIT"), (NEXT, "short", "ZRO"), (NEXT, "short", "JCT"), ("2026-12-28", "short", "ZRO"),
                         ("2026-12-28", "short", "JCT")])
        os.makedirs(os.path.join(self.box.paths["results"], "desk_targets"))
        Path(self.box.paths["results"], "desk_targets", "2026-12-28.json").write_text("{}")  # frozen: no line of a late list
        self.assertEqual(len(self.down(self.at(at("2026-12-29T23:45:00Z"), ZRO=1.9, JCT=1.9))), 1)
        self.assertEqual(self.down(self.at(at("2026-12-30T00:15:00Z"), ZRO=4, JCT=4)), [])  # the exit closed at 00:00

    def test_the_live_figure_is_what_the_desk_books_at_those_prices_but_for_the_funding(self):
        import test_desk as made
        from regime_tester import desk as dk
        from test_ls_core import walk
        got = walk(40, 400, pd.Timestamp(NEXT), seed=4)
        names = np.random.default_rng(4).permutation(made.ls.risk(got, NEXT).index)
        week = made.target(got, NEXT, [c[:-4] for c in names[:8]], [c[:-4] for c in names[8:16]])
        self.assertNotEqual(week.h, 0)
        pd.DataFrame({"date": got.btc_close.index.strftime("%Y-%m-%d"), "close": got.btc_close.to_numpy()}).to_csv(
            os.path.join(self.box.paths["panel_xs"], "binance_BTCUSDT.csv"), index=False)
        for day in ("2026-12-24", "2026-12-25", "2026-12-28"):
            desk = made.held(got, [week], day)
            key = json.loads(json.dumps(dk.page(desk, got, made.at(day), "ALT_LS", None, made.CONFIG)))
            peak, now, close = desk.last["peak"], pd.Timestamp(day), got.close.loc[pd.Timestamp(day)]
            booked = made.held(got, [week], ia.add_days(day, 1)).last
            mine = ia.live_drawdown(key, {f"{p['side']} {p['symbol']}": close[f"{p['symbol']}USDT"] for p in key["positions"]},
                                    got.btc_close[now], at(f"{day}T23:45:00Z"), self.box.paths["panel_xs"])
            unpaid = booked["index"] - booked["funding"] - booked["costs"]
            self.assertAlmostEqual(mine[0], max(0, 100 * (1 - unpaid / peak)), places=5)
            self.assertEqual(mine[1:], (16, 16))


class PaperTrades(Desk):
    NOW = at("2026-12-29T02:00:00Z")

    def freeze(self, trades, **more):
        key = paper_key(["INIT"], ["ZRO", "JCT"], as_of="2026-12-28")
        key["planned"] = {"for_close": "2026-12-29", "week": "2026-12-28", "rule": "ALT_LS", "label": "failed_history", "epoch": 1,
                          "trades": trades, "dropped": [], "lost": [], **more}
        self.desk(key)

    def test_what_comes_in_goes_out_and_is_resized_once_a_list(self):
        self.freeze([trade("INIT", 1.41, 1.25), trade("ZRO", -1.2, -1.25), trade("JCT", -1.1, 0), trade("AAA", 0, 1.25),
                     trade("BBB", 0, 0.98), trade("CCC", 0, -1.25), trade("DDD", 0, -1.25), trade("EEE", 1.26, 1.25),
                     trade("FFF", -1.3, 1.0), trade("BTC", -0.5, 0.2)], label="not_proven",
                    dropped=[{"symbol": "XYZ", "reason": "r"}, {"symbol": "GGG", "reason": "r"}],
                    lost=[{"symbol": "GGG", "reason": "r"}])
        want = ("DESK paper trades for tonight's close (Tue 29 Dec, 24:00 UTC), by a rule that is not proven: buy AAA 1.25%, FFF "
                "1.00%, BBB 0.98%; sell short CCC, DDD 1.25% each; cover short FFF, JCT; trim long INIT to 1.25%; top up short "
                "ZRO to 1.25%; 1 kept name moved by under 0.05%; BTC hedge long 0.20%. Percent of the paper book. On the list, not "
                "traded: XYZ. Kept out by missing daily bars: GGG.")
        self.assertEqual(self.at(self.NOW), [want])
        self.assertEqual(self.at(self.NOW + 900), [])
        self.freeze([trade("INIT", 1.2, 0)])  # the sizes move on; the list is the one that was told
        self.assertEqual(self.at(self.NOW + 1800), [])

    def test_a_new_epoch_leaves_the_old_book_in_full_and_enters_its_own(self):
        self.freeze([trade("INIT", 1.3, 0), trade("BTC", -0.5, 0), trade("INIT", 0, 1.1), trade("BTC", 0, -0.3)])
        self.assertIn("buy INIT 1.10%; close long INIT; BTC hedge short 0.30%.", self.at(self.NOW)[0])

    def test_an_empty_list_and_a_hedge_that_goes(self):
        self.freeze([])
        self.assertIn(": nothing to trade. Percent", self.at(self.NOW)[0])
        os.remove(self.box.paths["state"])
        self.freeze([trade("INIT", 1.3, 0), trade("BTC", -0.5, 0)])
        self.assertIn(": close long INIT; no BTC hedge. Percent", self.at(self.NOW)[0])

    def test_a_list_frozen_after_the_last_pass_before_its_close_is_told_as_entered(self):
        # the 2026-12-18 review: the desk's 23:50 run froze the list, the 23:45 pass came before it and the 00:00 pass after
        # the close, so no trades line was ever posted while the page showed the book
        self.desk({**DESK_CASES["waiting"], "written_at": "2026-12-22T22:50:00Z"})
        self.assertEqual(self.at(at("2026-12-22T23:45:00Z"))[0][:20], "DESK no targets yet,")
        self.desk({**DESK_CASES["frozen"], "written_at": "2026-12-22T23:52:00Z"})
        self.assertEqual(self.at(at("2026-12-23T00:00:00Z")), [])
        booked = paper_key(["INIT"], ["ZRO", "JCT"], as_of=NEXT_ENTRY)
        booked["exposure"]["btc_hedge_pct"] = -0.41
        self.desk(booked)
        entered = ("DESK paper book entered the list of Mon 21 Dec at the Tue 22 Dec close, by a rule that failed its history "
                   "test: 1 long, 2 short, BTC hedge short 0.41% of the paper book. Its trades were not posted before that "
                   "close; all of them are on the Desk tab")
        self.assertEqual(self.at(at("2026-12-23T01:00:00Z")), [entered])
        self.assertEqual(self.at(at("2026-12-23T01:15:00Z")), [])
        # once the next close is booked it is not told any more: a state lost later in the week does not post it again
        os.remove(self.box.paths["state"])
        self.desk(paper_key(["INIT"], ["ZRO", "JCT"], as_of="2026-12-23"))
        self.assertEqual([line for line in self.at(at("2026-12-24T01:00:00Z")) if line.startswith("DESK")], [])

    def test_not_after_the_close_and_not_for_a_stopped_book_s_way_out(self):
        self.freeze([trade("INIT", 1.3, 0)])
        self.assertEqual(self.at(at("2026-12-30T00:15:00Z"), JCT=None), [])  # its board week is over, its trades are made
        self.freeze([trade("INIT", 1.3, 0)], week=None)
        self.assertEqual(self.at(self.NOW), [])

    def test_a_long_list_fits_a_phone_and_names_the_largest(self):
        many = [trade(f"1000LONGNAME{i:02d}", 0, 0.5 + i / 100) for i in range(20)] + \
               [trade(f"1000SHORTNAME{i:02d}", 0, -0.5 - i / 100) for i in range(20)] + \
               [trade(f"OLDLONGNAME{i:02d}", 0.5 + i / 100, 0) for i in range(20)] + \
               [trade(f"OLDSHORTNAME{i:02d}", -0.5 - i / 100, 0) for i in range(20)]
        self.freeze(many, dropped=[{"symbol": f"DROPPEDNAME{i:02d}"} for i in range(30)])
        line, = self.at(self.NOW)
        self.assertLessEqual(len(line), ia.TRADES_CHARS)
        self.assertIn("buy 1000LONGNAME19 0.69%, 1000LONGNAME18 0.68%", line)
        self.assertRegex(line, r"sell short 1000SHORTNAME19 0\.69%.* and \d+ more; close long OLDLONGNAME19, .* and \d+ more;")
        self.assertTrue(line.endswith(" All of them: Desk tab."), line)

    def test_everything_at_once_stays_one_telegram_message(self):
        names = [f"1000LONGNAME{i:02d}" for i in range(40)]
        key = paper_key(names[:20], names[20:], as_of="2026-12-28", down=3.0, rule="LS2_THREE")
        key["planned"] = {"for_close": "2026-12-29", "week": "2026-12-28", "label": "not_proven", "dropped": [], "lost": [],
                          "trades": [trade(f"1000OTHERNAME{i:02d}", 0, 0.7 - i / 100) for i in range(60)]}
        self.desk(key)
        self.box.config(max_lines=40)
        btc_panel(self.box.paths["panel"], end="2026-12-28")
        self.box.risk(as_of="2026-12-28")
        self.assertEqual(self.at(self.NOW - 900, **{n: 1.0 for n in names}, BTC=70000)[0][:17], "DESK paper trades")
        os.remove(self.box.paths["state"])
        lines = self.at(self.NOW, **{n: 1.2 if n in names[:20] else 1.9 for n in names}, BTC=200000)
        self.assertEqual([line.split()[0] for line in lines[:3]], ["DESK", "DESK", "WATCH"])
        self.assertLessEqual(sum(len(line) + 1 for line in lines), ia.MESSAGE_CHARS)
        self.assertRegex(lines[-1], r"^\+\d+ more: ")

    def test_the_cap_keeps_the_desk_s_lines(self):
        self.freeze([trade("AAA", 0, 1.25)])
        self.box.config(btc_watch=False, max_lines=3)
        lines = self.at(self.NOW, INIT=1.2, ZRO=1.2, JCT=1.5)
        self.assertEqual([line.split()[0] for line in lines], ["DESK", "ALERT", "+3"])


class NoTargets(Desk):
    SIX = at("2026-12-29T18:00:20Z")  # the job's 18:00 run of a Tuesday, the list of Monday 28 December not frozen

    def setUp(self):
        super().setUp()
        self.desk(paper_key(["INIT"], ["ZRO", "JCT"], as_of="2026-12-28"))

    def test_once_from_six_hours_before_the_close_with_the_reason(self):
        self.assertEqual(self.at(self.SIX - 900), [])
        self.box.write("desk_faults", {"list": {"since": "2026-12-29", "why": "none yet for 2026-12-28, to be entered at 24:00 "
                                                "UTC: the daily bars of 2026-12-28 are still being stored"}})
        self.assertEqual(self.at(self.SIX), [
            "DESK no targets yet, 6 hours to the close: without a list by 24:00 UTC the paper book holds nothing this week. Why: "
            "the daily bars of 2026-12-28 are still being stored"])
        self.assertEqual(self.at(self.SIX + 900), [])

    def test_a_later_first_run_says_the_hours_that_are_left(self):
        self.assertEqual(self.at(at("2026-12-29T22:45:00Z")), [
            "DESK no targets yet, 1 hour to the close: without a list by 24:00 UTC the paper book holds nothing this week"])

    def test_half_an_hour_before_the_close_is_under_an_hour(self):
        self.assertEqual(self.at(at("2026-12-29T23:30:00Z")), [
            "DESK no targets yet, under 1 hour to the close: without a list by 24:00 UTC the paper book holds nothing this "
            "week"])

    def test_a_list_that_was_not_entered_is_said_after_its_close(self):
        # the 2026-12-18 review: after a Tuesday without its list nothing said that the week was lost, and before the first
        # list the desk has no record to show it either
        missed = ("DESK no paper list was entered at the Tue 22 Dec close: the paper book holds nothing this week, and the "
                  "next list is entered at the Tue 29 Dec close at the earliest")
        self.box.ledger([])
        self.desk({**DESK_CASES["waiting"], "written_at": "2026-12-21T21:50:00Z"})
        self.assertEqual(self.at(at("2026-12-21T22:00:00Z")), [])  # the Monday: the list is due
        # the box was down from then until Wednesday: the first pass back says it, once
        self.desk({**DESK_CASES["waiting"], "written_at": "2026-12-23T01:50:00Z"})
        self.assertEqual(self.at(at("2026-12-23T02:00:00Z")), [missed])
        self.assertEqual(self.at(at("2026-12-23T02:15:00Z")), [])
        self.assertNotIn("due", self.box.state()["desk"])

    def test_no_missed_week_when_the_list_was_frozen_or_none_was_due(self):
        self.desk({**DESK_CASES["waiting"], "written_at": "2026-12-28T21:50:00Z"})
        targets = Path(self.box.paths["results"], "desk_targets", "2026-12-28.json")
        cases = {"frozen": lambda: targets.write_text("{}"), "switched off": lambda: self.box.write(
            "desk_config", {"enabled": False, "epoch": 1, "first_rule": "ALT_LS", "side_pct": 10, "brake_pct": 10}),
                 "the next list not due yet": lambda: None}
        for case, change in cases.items():
            with self.subTest(case=case):
                Path(self.box.paths["state"]).unlink(missing_ok=True)
                targets.parent.mkdir(parents=True, exist_ok=True)
                if case != "the next list not due yet":
                    self.at(at("2026-12-28T22:00:00Z"))
                change()
                self.assertEqual([line for line in self.at(at("2026-12-30T02:00:00Z")) if line.startswith("DESK")], [])
                targets.unlink(missing_ok=True)

    def test_the_first_tuesday_of_all(self):
        self.box.ledger([])
        self.desk({**DESK_CASES["waiting"], "written_at": "2026-12-22T17:50:00Z"})
        self.assertEqual([line[:41] for line in self.at(at("2026-12-22T18:00:20Z"))],
                         ["DESK no targets yet, 6 hours to the close"])

    def quiet(self):
        Path(self.box.paths["state"]).unlink(missing_ok=True)
        return self.at(self.SIX) == []

    def test_silent_when_no_list_is_due(self):
        self.assertFalse(self.quiet())
        config = {"enabled": True, "epoch": 1, "first_rule": "ALT_LS", "side_pct": 10, "brake_pct": 10}
        for change in ({"enabled": False}, {"first_rule": None}):
            self.box.write("desk_config", {**config, **change})
            self.assertTrue(self.quiet(), change)
        self.box.write("ls2", LS2_CASES["scored_not_proven"])
        self.assertFalse(self.quiet())  # first_rule is over once there is a verdict
        self.box.write("ls2", LS2_CASES["scored_fail"])
        self.box.write("desk_config", config)
        self.assertTrue(self.quiet())
        os.remove(self.box.paths["ls2"])
        self.box.write("desk_config", "not JSON")  # it keeps the list from coming
        self.assertFalse(self.quiet())

    def test_silent_when_the_list_is_frozen_the_desk_is_stopped_or_its_key_is_old(self):
        targets = Path(self.box.paths["results"], "desk_targets", "2026-12-28.json")
        targets.parent.mkdir(parents=True)
        targets.write_text("{}")  # frozen, and the key is not written since
        self.assertTrue(self.quiet())
        targets.unlink()
        self.assertFalse(self.quiet())
        self.desk({**paper_key(["INIT"], ["ZRO"]), "as_of": "2026-12-26"})  # marked last at a close 2 days and 18 hours ago
        self.assertTrue(self.quiet())
        key = copy.deepcopy(DESK_CASES["stopped"])
        key["as_of"] = "2026-12-28"
        self.desk(key)
        self.assertEqual([line[:23] for line in self.at(self.SIX)], ["DESK paper book stopped"])


class Study(Base):
    """The LS2 lines, from records that write_result stamped in a repository of their own, as on the box."""

    def setUp(self):
        super().setUp()
        script = self.box.dir / "scripts" / "ls2_run.py"
        script.parent.mkdir()
        script.write_text("pass\n")
        from test_ls2 import git
        for args in (["init", "-q"], ["add", "scripts"], ["commit", "-q", "-m", "x"]):
            git(str(self.box.dir), *args)

    def record(self, name, day, case, **more):
        key = LS2_CASES[case]
        payload = {"gates": {"passed": key["stage"] == "gates_passed", "gates": key["gates"], "weeks": 310},
                   "score": {k: key[k] for k in ("weeks", "bar", "held_by_desk", "books")}}[name]
        return results_io.write_result(f"ls2_{name}", {**payload, **more}, inputs=["scripts"], date=day, root=str(self.box.dir),
                                       argv0=str(self.box.dir / "scripts" / "ls2_run.py"))

    def at(self, minutes):
        self.box.marks({"BTC": 90000}, fetched_at=OPEN + minutes * 60 - 60)
        return self.box.run(OPEN + minutes * 60)

    def test_once_per_gates_record_and_once_the_verdict(self):
        self.assertEqual(self.at(0), [])
        self.record("gates", "2026-12-24", "gates_failed")
        self.assertEqual(self.at(15), ["LS2 gates failed: Placebo (11.2% of the random rankings are beyond 1.96, and at most 9% may "
                                       "be). Nothing is scored, and the paper desk keeps its rule"])
        self.assertEqual(self.at(30), [])
        self.record("gates", "2026-12-25", "gates_failed")  # run again on other data, and failed the same way
        self.assertEqual(len(self.at(45)), 1)
        self.record("gates", "2026-12-25", "gates_passed", earlier=[])  # the same day's file, another record
        self.assertEqual(self.at(60), ["LS2 gates passed: all 4, over 310 weeks. The study is scored once, on a later night"])
        self.record("score", "2026-12-26", "scored_not_proven")
        self.assertEqual(self.at(75), [
            "LS2 verdict: Three rankings averaged NOT PROVEN, +0.34% a week, t 1.7; Funding alone FAIL, -0.12% a week, t -0.6. "
            "Scored once, on 2026-12-26, over 310 weeks; a pass needs a t of 3.6 and four more conditions. Means are percent of "
            "one side, after costs. The paper desk's next list is by Three rankings averaged, labelled not proven"])
        self.assertEqual(self.at(90), [])

    def test_the_other_verdicts(self):
        self.record("gates", "2026-12-24", "gates_passed")
        self.record("score", "2026-12-25", "scored_pass")
        line, = self.at(0)  # the gates are old news beside it
        self.assertTrue(line.endswith("The paper desk's next list is by Three rankings averaged, labelled on trial"), line)
        self.record("score", "2026-12-25", "scored_fail")
        line, = self.at(15)
        self.assertTrue(line.endswith("The paper desk takes no new list; a list it holds runs to its exit"), line)

    def test_a_t_just_below_its_bar_is_not_rounded_up_to_it(self):
        books = copy.deepcopy(LS2_CASES["scored_not_proven"]["books"])
        books[0].update(t=3.598, mean_pct=0.0012)
        self.assertIn("+0.0012% a week, t 3.598;", ia.verdict_line({**LS2_CASES["scored_not_proven"], "books": books}, "x"))

    def test_a_record_that_does_not_verify_is_not_told_until_it_does(self):
        path = self.record("gates", "2026-12-24", "gates_passed")
        ledger = self.box.dir / "ops" / "results_ledger.jsonl"
        line = ledger.read_text()
        ledger.write_text("")  # the moment between the record's two writes, or a lost ledger
        self.assertEqual(self.at(0), [])
        ledger.write_text(line)
        self.assertEqual(len(self.at(15)), 1)
        Path(path).write_text(Path(path).read_text().replace("310", "999"))
        self.assertEqual(self.at(30), [])

    def test_they_do_not_wait_for_the_desk_and_can_be_switched_off(self):
        self.record("gates", "2026-12-24", "gates_passed")
        self.box.config(btc_watch=False, desk_lines=False)
        self.assertEqual(self.at(0), [])
        self.box.config(btc_watch=False)
        self.assertEqual(len(self.at(15)), 1)


class Wording(Desk):
    def test_every_state_of_the_desk_posts_once_and_says_paper(self):
        seen = []
        for case, key in DESK_CASES.items():
            with self.subTest(case=case):
                Path(self.box.paths["state"]).unlink(missing_ok=True)
                self.desk(key)
                now = at(key["written_at"]) + 600
                self.box.ledger([(key["alerts"]["week"] or WEEK, "short", "JCT")])
                marks = {p["symbol"]: p["mark"] * (1.2 if p["side"] == "short" else 0.8) for p in key["positions"]}
                lines = self.at(now, **marks)
                self.assertEqual([line for line in lines if line.startswith("ERROR")], [])
                seen += lines
                for line in lines:
                    if line.startswith("DESK") or (line.startswith("ALERT") and key["alerts"]["week"]):
                        self.assertIn("paper", line)
                    self.assertNotRegex(line, r"(?i)\$|\bsignals?\b|\bedge\b|conviction|trade idea|\border")
                self.assertEqual(self.at(now + 900, **marks), [])
        self.assertEqual(len([line for line in seen if line.startswith("DESK")]), 6)  # four lists and two stops


class TheRealFiles(unittest.TestCase):
    """What scripts/desk_run.py and scripts/ls2_run.py themselves write, read by the alerts as on the box."""

    def paths(self, root):
        return {name: os.path.join(root, os.path.relpath(path, ia.ROOT)) for name, path in ia.PATHS.items()}

    def post(self, root, now, prices):
        paths = self.paths(root)
        os.makedirs(os.path.dirname(paths["marks"]), exist_ok=True)
        Path(paths["marks"]).write_text(json.dumps({"fetched_at": now - 60, "marks": prices}))
        return [line for line in ia.run(now, paths)[0] if not line.startswith("NOTE")]  # these boxes have no risk card

    def test_two_weeks_of_the_desk(self):
        import test_desk as made
        from test_ls_core import walk
        bars = walk(12, 180, pd.Timestamp(made.MONDAY), seed=8, after=40)
        box = made.Box(bars)
        self.addCleanup(shutil.rmtree, box.root)
        Path(box.root, "ops", "alerts.json").write_text(json.dumps({"btc_watch": False}))
        box.list(made.MONDAY, ["C001", "C002", "C003"], ["C004", "C005", "C006"])
        said = []
        for day in range(1, 11):
            for hhmm in ("00:15", "02:00", "17:45", "18:00", "23:45"):
                if hhmm in ("02:00", "18:00"):  # the desk's runs ten minutes before
                    box.run(made.at(f"2026-06-{day:02d}", 1.84 if hhmm == "02:00" else 17.84))
                close = bars.close.loc[f"2026-06-{day if hhmm > '12' else day - 1:02d}" if day > 1 else "2026-06-01"]
                prices = {name[:-4]: value for name, value in close.items()}
                said += [(day, hhmm, line) for line in self.post(box.root, at(f"2026-06-{day:02d}T{hhmm}:00Z"), prices)]
        desk = [one for one in said if one[2].startswith("DESK")]
        self.assertEqual([(day, hhmm, line[:40]) for day, hhmm, line in desk], [
            (2, "02:00", "DESK paper trades for tonight's close (T"), (9, "18:00", "DESK no targets yet, 6 hours to the clos"),
            (10, "00:15", "DESK no paper list was entered at the Tu")])
        self.assertIn("buy C001, C002, C003 1.25% each; sell short C004, C005, C006 1.25% each; BTC hedge", desk[0][2])
        self.assertTrue(desk[1][2].endswith("Why: there is no list for 2026-06-08"), desk)  # not what the script printed
        moves = [one for one in said if one[2].startswith(("ALERT long", "ALERT short"))]
        self.assertGreater(len(moves), 3)
        self.assertEqual([one for one in moves if "% of the paper book, " not in one[2] or not 3 <= one[0] <= 9], [])
        self.assertEqual(len(said), len({line for _, _, line in said}))  # nothing twice

    def test_the_study_s_two_records(self):
        import test_ls2
        made = test_ls2.Runner("go")  # its repository and its small study, without its tests
        made.setUp()
        self.addCleanup(made.doCleanups)
        os.makedirs(os.path.join(made.root, "ops"), exist_ok=True)
        self.assertEqual(self.post(made.root, OPEN, {"BTC": 9}), [])
        self.assertEqual(made.go()[0], 0)
        gates = self.post(made.root, OPEN + 900, {"BTC": 9})
        self.assertEqual(gates, ["LS2 gates passed: all 4, over 30 weeks. The study is scored once, on a later night"])
        self.assertEqual(made.go(now=test_ls2.NOW + test_ls2.DAY)[0], 0)
        verdict, = self.post(made.root, OPEN + 1800, {"BTC": 9})
        self.assertRegex(verdict, r"^LS2 verdict: Three rankings averaged (PASS|NOT PROVEN|FAIL), [+-][\d.e-]+% a week, t "
                                  r"-?[\d.]+; Funding alone .*\. Scored once, on 2026-12-21, over 30 weeks; .* paper desk")
        self.assertEqual(self.post(made.root, OPEN + 2700, {"BTC": 9}), [])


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
