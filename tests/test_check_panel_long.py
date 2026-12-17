"""check_panel_long: a study may read data/panel_xs_long only when nothing in it would mislead it (2026-12-17).

Each test takes a store built by the puller from a fake Binance, breaks it in one way and expects that failure by name.
"""

import contextlib
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
for path in (REPO, os.path.join(REPO, "scripts"), HERE):
    sys.path.insert(0, path)

import pandas as pd  # noqa: E402

import append_panel_xs as ap  # noqa: E402
import check_panel_long as ck  # noqa: E402
import panel_xs_long as px  # noqa: E402
import universe_refresh as ur  # noqa: E402
from fake_binance import FakeBinance  # noqa: E402
from regime_tester import panel_long as pl  # noqa: E402

NOW = datetime(2026, 12, 17, 8, 45, tzinfo=timezone.utc)
YESTERDAY = "2026-12-16"


class Store(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.top = tempfile.mkdtemp()
        net = FakeBinance(NOW)
        net.add("BTCUSDT", "2026-09-20", YESTERDAY, price=60000.0)
        net.add("ETHUSDT", "2026-09-25", YESTERDAY, price=3000.0)
        net.add("SOLUSDT", "2026-10-02", YESTERDAY, price=100.0)
        net.add("BNXUSDT", "2026-09-10", "2026-10-10", price=150.0, listed=False)
        net.add("BNXUSDT", "2026-10-11", YESTERDAY, price=1.4, onboard="2026-10-11")
        net.add("FTTUSDT", "2026-09-12", "2026-11-14", price=20.0, listed=False, flat_to="2026-11-30")
        net.add("GAIBUSDT", "2026-12-20", "2026-12-19", status="PENDING_TRADING", archived=False)
        with cls.patched(os.path.join(cls.top, "whole")):
            out = px.run(getter=net.get, now=NOW)
        assert out["completed"], out

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.top, True)

    @classmethod
    def patched(cls, store):
        stack = contextlib.ExitStack()
        for target, name, value in ((pl, "STORE", store), (ap, "PANEL", os.path.join(cls.top, "none")),
                                    (ur, "MIN_TRADING", 2), (px, "KNOWN", os.path.join(cls.top, "none")),
                                    (ck, "SENTINELS", {"FTTUSDT": ("2026-11-12", "2026-11-15"),
                                                       "BNXUSDT": ("2026-10-09", "2026-10-12")}),
                                    (ck, "STARTS", {"BTCUSDT": "2026-09-30"})):
            stack.enter_context(mock.patch.object(target, name, value))
        return stack

    def setUp(self):
        self.store = os.path.join(tempfile.mkdtemp(dir=self.top), "store")
        shutil.copytree(os.path.join(self.top, "whole"), self.store)
        patches = self.patched(self.store)
        self.addCleanup(patches.close)

    def check(self, **kw):
        return ck.check(now=NOW, **kw)

    def edit(self, contract, change, seal=True):
        """Change one contract's file, and its checksum in the index as the puller would have written it."""
        path = os.path.join(self.store, pl.file_name(contract))
        frame = change(pd.read_csv(path, dtype={"date": str}))
        frame.to_csv(path, index=False)
        if seal:
            with open(path, "rb") as handle:
                self.index(contract, sha256=hashlib.sha256(handle.read()).hexdigest())

    def index(self, contract, **values):
        path = os.path.join(self.store, "index.csv")
        table = pd.read_csv(path, dtype=str, keep_default_na=False)
        for key, value in values.items():
            table.loc[table["id"] == contract, key] = value
        table.to_csv(path, index=False)

    def fails(self, text, only=True, **kw):
        got = self.check(**kw)
        self.assertTrue(any(text in line for line in got["failures"]), got["failures"])
        if only:
            self.assertEqual(len(got["failures"]), 1, got["failures"])
        with self.assertRaises(ck.BadStore) as caught:
            ck.require(now=NOW, **kw)
        self.assertEqual(caught.exception.failures, got["failures"])
        return got


class Whole(Store):
    def test_a_whole_store_is_fit_and_names_its_last_common_day(self):
        got = ck.require(now=NOW)
        self.assertEqual((got["through"], got["contracts"], got["alive"], got["dead"], got["warnings"]),
                         (YESTERDAY, 6, 4, 2, []))
        self.assertEqual([r["id"] for r in got["rows"]], ["BNXUSDT", "BNXUSDT__life2", "BTCUSDT", "ETHUSDT", "FTTUSDT",
                                                        "SOLUSDT"])

    def test_the_command_says_so_last(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(ck.main([], now=NOW), 0)
            self.index("SOLUSDT", alive="0")
            self.assertEqual(ck.main([], now=NOW), 1)
        lines = out.getvalue().splitlines()
        self.assertEqual(lines[0], "SUMMARY check_panel_long: fit to use through 2026-12-16; 6 contracts, 4 alive, 2 dead; "
                                   "0 failures, 0 warnings")
        self.assertIn("FAIL SOLUSDT: status TRADING, but the index has alive 0", lines)
        self.assertTrue(lines[-1].startswith("SUMMARY check_panel_long: NOT FIT"))

    def test_no_store_and_a_first_round_in_progress(self):
        shutil.rmtree(self.store)
        self.fails("the first round is not finished (0 of 0 contracts built)")

    def test_a_round_in_progress_leaves_the_last_one_usable(self):
        # the census is taken first: it knows a coin listed since, and the new status of another
        for name, change in (("census.json", lambda c: c["symbols"].update(
                NEWUSDT={"status": "TRADING", "onboard_date": "2026-12-19", "archived": False},
                GAIBUSDT={"status": "TRADING", "onboard_date": "2026-12-20", "archived": False})),
                             ("meta.json", lambda m: m.update(target="2026-12-23", done={}))):
            path = os.path.join(self.store, name)
            with open(path) as handle:
                value = json.load(handle)
            change(value)
            with open(path, "w") as handle:
                json.dump(value, handle)
        got = ck.require(now=NOW + timedelta(days=7))
        self.assertEqual((got["through"], got["contracts"]), (YESTERDAY, 6))

    def test_an_old_store(self):
        later = NOW + timedelta(days=30)
        self.assertIn("the last finished round ends 2026-12-16, more than 21 days ago",
                      ck.check(now=later)["failures"][0])
        self.assertEqual(ck.check(now=later, max_age=None)["failures"], [])


class Survivorship(Store):
    def test_a_listed_contract_that_is_not_in_the_store(self):
        path = os.path.join(self.store, "census.json")
        with open(path) as handle:
            census = json.load(handle)
        census["symbols"]["LOSTUSDT"] = {"status": "not_listed", "archived": True}
        with open(path, "w") as handle:
            json.dump(census, handle)
        self.fails("LOSTUSDT: listed by the exchange or its archive, not in the store")
        got = ck.require(now=NOW, allow=("LOSTUSDT",))  # a study that has looked may leave it out by name
        self.assertEqual(got["warnings"], ["LOSTUSDT: listed by the exchange or its archive, not in the store"])

    def test_a_refused_name_fails_until_it_is_left_out_by_name(self):
        self.index("SOLUSDT", state="refused", reason="46 of 46 closes differ")
        self.fails("SOLUSDT: refused by the puller: 46 of 46 closes differ")
        self.assertNotIn("SOLUSDT", [r["id"] for r in ck.require(now=NOW, allow=("SOLUSDT",))["rows"]])

    def test_a_known_dead_contract_that_is_missing_cannot_be_allowed_away(self):
        self.index("FTTUSDT", state="empty", status="not_listed", reason="never traded")
        self.fails("survivorship: FTTUSDT ended between 2026-11-12 and 2026-11-15; the store has no dead contract",
                   allow=("FTTUSDT",))

    def test_the_old_life_of_a_relisted_symbol_that_is_missing(self):
        path = os.path.join(self.store, "index.csv")
        table = pd.read_csv(path, dtype=str, keep_default_na=False)
        table[table["id"] != "BNXUSDT"].to_csv(path, index=False)
        self.fails("survivorship: BNXUSDT ended between")

    def test_names_that_all_start_on_one_day(self):
        with mock.patch.object(ck, "SAME_START", 2):
            for contract in ("BTCUSDT", "ETHUSDT", "SOLUSDT"):
                self.edit(contract, lambda f: f[f["date"] >= "2026-10-06"])
                self.index(contract, first_day="2026-10-06")
            got = self.fails("survivorship: 3 contracts start on 2026-10-06: a pull that reached back only so far", only=False)
        self.assertTrue(any("BTCUSDT traded before 2026-09-30; the store starts 2026-10-06" in f for f in got["failures"]))

    def test_a_live_name_that_starts_long_after_its_listing(self):
        self.index("SOLUSDT", onboard_date="2026-04-01")
        self.fails("SOLUSDT: listed 2026-04-01, its file starts 2026-10-02, 184 days later")
        self.index("SOLUSDT", onboard_date="2026-09-25")
        self.assertEqual(ck.require(now=NOW)["warnings"],
                         ["SOLUSDT: listed 2026-09-25, its file starts 2026-10-02, 7 days later"])


class Files(Store):
    def test_a_day_twice_and_days_out_of_order(self):
        self.edit("SOLUSDT", lambda f: pd.concat([f, f.tail(1)]))
        self.fails("SOLUSDT: 1 days twice, first 2026-12-16")
        self.edit("SOLUSDT", lambda f: f.drop_duplicates("date").iloc[::-1])
        self.fails("SOLUSDT: the days are out of order")

    def test_a_day_that_is_not_over(self):
        self.edit("SOLUSDT", lambda f: pd.concat([f, f.tail(1).assign(date="2026-12-17")]))
        self.fails("SOLUSDT: a bar of 2026-12-17, a day that is not over")

    def test_holes(self):
        self.edit("SOLUSDT", lambda f: f[~f["date"].between("2026-11-05", "2026-11-08")])
        self.fails("SOLUSDT: 4 days missing inside its life, first 2026-11-05..2026-11-08")

    def test_an_unadjusted_redenomination(self):
        def scale(frame):
            late = frame["date"] >= "2026-11-10"
            frame.loc[late, ["close", "high", "low"]] *= 1000
            frame.loc[late, "volume_base"] /= 1000
            return frame
        self.edit("SOLUSDT", scale)
        self.fails("SOLUSDT: 2026-11-10: the day's whole range is")

    def test_a_redenomination_inside_one_bar_and_its_acceptance(self):
        def scale(frame):
            at = frame["date"] == "2026-11-10"
            frame.loc[frame["date"] >= "2026-11-10", ["close", "high", "low"]] /= 100
            frame.loc[at, "high"] *= 100
            frame.loc[frame["date"] >= "2026-11-10", "volume_base"] *= 100
            return frame
        self.edit("SOLUSDT", scale)
        self.fails("near a power of ten, in one bar")
        with mock.patch.object(ck, "ACCEPTED", {("SOLUSDT", "2026-11-10"): "the coin fell 99% that day"}):
            self.assertEqual(self.check()["failures"], [])

    def test_a_crash_that_is_a_crash_passes(self):
        def fall(frame):
            frame.loc[frame["date"] == "2026-11-10", ["close", "low"]] *= 0.3
            frame.loc[frame["date"] > "2026-11-10", ["close", "high", "low", "volume_usd"]] *= 0.3
            return frame
        self.edit("SOLUSDT", fall)
        self.assertEqual(self.check()["failures"], [])

    def test_bars_outside_their_range_and_swapped_volumes(self):
        self.edit("SOLUSDT", lambda f: f.assign(high=f["high"].where(f["date"] != "2026-11-10", 1.0)))
        self.fails("SOLUSDT: 1 bars whose close is outside their range or without a number, first 2026-11-10", only=False)
        self.edit("ETHUSDT", lambda f: f.rename(columns={"volume_base": "volume_usd", "volume_usd": "volume_base"})[
            list(pl.COLUMNS)])
        self.fails("ETHUSDT: 83 days whose USD volume over base volume is outside the day's range", only=False)

    def test_stale_ends(self):
        self.edit("SOLUSDT", lambda f: f[f["date"] < "2026-12-10"])
        self.fails("SOLUSDT: alive, but its last day is 2026-12-09 and the round's is 2026-12-16")

    def test_a_live_name_printing_flat_bars(self):
        self.edit("SOLUSDT", lambda f: f.assign(volume_base=f["volume_base"].where(f["date"] < "2026-12-01", 0.0)))
        self.fails("SOLUSDT: alive, but it has not traded since 2026-11-30")

    def test_a_dead_name_with_a_flat_tail(self):
        self.edit("FTTUSDT", lambda f: f.assign(volume_base=f["volume_base"].where(f["date"] < "2026-11-13", 0.0)))
        self.fails("FTTUSDT: dead since 2026-11-12, but flat bars follow to 2026-11-14")

    def test_funding_that_is_missing_or_a_percent(self):
        self.edit("SOLUSDT", lambda f: f.assign(funding_rate=f["funding_rate"].where(f["date"] < "2026-12-01")))
        self.fails("SOLUSDT: 16 of 75 traded days without funding, first 2026-12-01")
        for contract in ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNXUSDT", "BNXUSDT__life2", "FTTUSDT"):
            self.edit(contract, lambda f: f.assign(funding_rate=0.03))
        self.fails("funding: the median name pays 0.0300 a day: a percent, not a fraction")

    def test_a_file_changed_by_hand(self):
        self.edit("SOLUSDT", lambda f: f.assign(close=f["close"] * 1.0001), seal=False)
        self.fails("SOLUSDT: the file is not the one index.csv describes (sha256)")


if __name__ == "__main__":
    unittest.main()
