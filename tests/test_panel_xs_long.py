"""panel_xs_long builds data/panel_xs_long, every USDT perp from its first day (2026-12-17).

data/panel_xs holds dead names whole and live names only from about 2022-10-06, so a study of earlier years sees the
dead without the survivors. The long store must hold both, never join two contracts that shared a symbol, agree with
data/panel_xs where both have a day, survive being stopped anywhere, and leave data/panel_xs alone. Binance is a fake
(tests/fake_binance.py); nothing here touches the network.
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
import urllib.error
from datetime import datetime, timedelta, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
for path in (REPO, os.path.join(REPO, "scripts"), HERE):
    sys.path.insert(0, path)

import pandas as pd  # noqa: E402

import append_panel_xs as ap  # noqa: E402
import panel_xs_long as px  # noqa: E402
import rate_budget  # noqa: E402
import scheduler  # noqa: E402
import universe_refresh as ur  # noqa: E402
from fake_binance import FakeBinance, days, ms  # noqa: E402
from regime_tester import panel_long as pl  # noqa: E402

NOW = datetime(2026, 12, 17, 8, 45, tzinfo=timezone.utc)
YESTERDAY = "2026-12-16"


class Base(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.store, self.panel = os.path.join(self.root, "panel_xs_long"), os.path.join(self.root, "panel_xs")
        os.makedirs(self.panel)
        for target, name, value in ((pl, "STORE", self.store), (ap, "PANEL", self.panel), (ur, "MIN_TRADING", 2),
                                    (px, "KNOWN", os.path.join(self.root, "known.txt")),
                                    (px, "LOCK", os.path.join(self.root, "locks", "long.lock")),
                                    (px, "REFUSED_STATE", os.path.join(self.root, "ops", "panel_xs_long_refused.json"))):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.net = FakeBinance(NOW)
        self.net.add("BTCUSDT", "2026-10-20", YESTERDAY, price=60000.0)
        self.net.add("ETHUSDT", "2026-10-25", YESTERDAY, price=3000.0)

    def go(self, *argv, now=NOW, net=None):
        self.written = []
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = px.main(list(argv), getter=(net or self.net).get, now=now,
                           writer=lambda name, payload, inputs: self.written.append((name, payload)) or "x")
        return code, out.getvalue()

    def index(self):
        return {row["id"]: row for row in pl.read_index(self.store)}

    def life(self, contract):
        return pl.read_life(self.index()[contract], self.store).set_index("date")

    def in_panel(self, symbol, rows, scale=1.0, funding=3e-4):
        """data/panel_xs's file for a name: the fake's own closes, times scale."""
        pd.DataFrame([{"date": d, "close": self.net.bars[symbol][d][0] * scale, "volume_usd": 1.0,
                       "funding_rate": funding} for d in rows]).to_csv(ap.path_for(symbol), index=False)

    def tree(self, top):
        out = {}
        for base, _dirs, names in os.walk(top):
            for name in names:
                with open(os.path.join(base, name), "rb") as handle:
                    out[os.path.join(base, name)] = handle.read()
        return out


class Build(Base):
    def test_a_first_round_holds_live_and_dead_names_in_the_panels_units(self):
        self.net.add("SRMUSDT", "2026-09-10", "2026-10-28", price=1.0, listed=False, flat_to="2026-12-15")
        self.net.add("MKRUSDT", "2026-09-10", "2026-11-12", price=1500.0, status="SETTLING", settle="2026-11-12",
                     flat_to=YESTERDAY)
        self.in_panel("BTCUSDT", days("2026-11-01", YESTERDAY))
        before = self.tree(self.panel)
        code, text = self.go()
        self.assertEqual(code, 0, text)
        index = self.index()
        self.assertEqual({k: (r["state"], r["alive"], r["first_day"], r["last_day"]) for k, r in index.items()}, {
            "BTCUSDT": ("ok", "1", "2026-10-20", YESTERDAY), "ETHUSDT": ("ok", "1", "2026-10-25", YESTERDAY),
            "SRMUSDT": ("ok", "0", "2026-09-10", "2026-10-28"), "MKRUSDT": ("ok", "0", "2026-09-10", "2026-11-12")})
        btc = self.life("BTCUSDT")
        self.assertEqual(tuple(btc.reset_index().columns), pl.COLUMNS)
        self.assertEqual(list(btc.index), days("2026-10-20", YESTERDAY))
        close, high, low, base, usd = self.net.bars["BTCUSDT"]["2026-12-10"]
        self.assertEqual(tuple(btc.loc["2026-12-10", ["close", "high", "low", "volume_base", "volume_usd"]]),
                         (close, high, low, base, usd))
        # the day's three settlements, summed, as a fraction: the quantity data/panel_xs holds
        self.assertTrue(((btc["funding_rate"] - 3e-4).abs() < 1e-12).all())
        self.assertTrue((btc["funding_count"] == 3).all() and (btc["funding_interval_hours"] == 8).all())
        self.assertEqual(btc["partial"].sum(), 1)  # the listing day; a live name's last day is whole
        self.assertEqual(list(self.life("SRMUSDT")["partial"])[-1], 1)
        # November came from the archive, December from the API
        self.assertEqual(set(btc.loc[:"2026-11-30", "source"]), {"m"})
        self.assertEqual(set(btc.loc["2026-12-01":, "source"]), {"a"})
        self.assertEqual((index["BTCUSDT"]["overlap_days"], index["BTCUSDT"]["overlap_differ"],
                          index["BTCUSDT"]["funding_overlap"], index["BTCUSDT"]["funding_differ"]), ("46", "0", "46", "0"))
        self.assertEqual(self.tree(self.panel), before)  # data/panel_xs is read, never written
        for row in index.values():
            with open(os.path.join(self.store, row["file"]), "rb") as handle:
                self.assertEqual(hashlib.sha256(handle.read()).hexdigest(), row["sha256"])

    def test_days_before_the_archive_starts_come_from_the_api(self):
        self.net.archive_from = "2026-11-01"  # as 2020-01-01 is for the real one
        self.go()
        btc = self.life("BTCUSDT")
        self.assertEqual(btc.index[0], "2026-10-20")
        self.assertEqual(set(btc.loc[:"2026-10-31", "source"]), {"a"})
        self.assertFalse(btc["funding_rate"].isna().any())

    def test_funding_pages_shorter_than_asked_leave_no_day_out_and_no_part_day(self):
        # the endpoint answers 500 rows when 1,000 were asked (scripts/funding_sum.py); 46 days of hourly settlements
        self.net.funding_page = 500
        self.net.add("HOURUSDT", "2026-11-01", YESTERDAY, archived=False, funding=None)
        self.net.prints["HOURUSDT"] = {ms(d) + h * 3_600_000: 1e-5 for d in days("2026-11-01", YESTERDAY) for h in range(24)}
        self.assertEqual(self.go()[0], 0)
        hour = self.life("HOURUSDT")
        self.assertEqual((len(hour), set(hour["funding_count"]), set(hour["funding_interval_hours"])), (46, {24}, {1}))
        self.assertTrue(((hour["funding_rate"] - 24e-5).abs() < 1e-12).all())
        self.assertEqual(len([u for u in self.net.asked("fundingRate?") if "HOURUSDT" in u]), 3)

    def test_a_funding_answer_that_is_not_settlements_is_asked_again(self):
        self.net.broken = {"fundingRate?symbol=ETHUSDT": b'{"code":-1003,"msg":"Too many requests"}'}
        code, text = self.go()
        self.assertEqual(code, 75, text)
        self.assertIn("a request failed for ETHUSDT", text)
        self.net.broken = {}
        self.assertEqual(self.go()[0], 0)
        self.assertFalse(self.life("ETHUSDT")["funding_rate"].isna().any())

    def test_a_relisted_symbol_is_two_files(self):
        # the old contract's February days are missing from the monthly file and the API no longer has them
        old, new = "2026-09-01", "2026-11-12"
        self.net.add("BNXUSDT", old, "2026-11-08", price=150.0, listed=False)
        self.net.bars["BNXUSDT"].pop("2026-11-08")
        self.net.add("BNXUSDT", new, YESTERDAY, price=1.4, onboard=new)
        self.net.api_bars["BNXUSDT"] = {d: b for d, b in self.net.bars["BNXUSDT"].items() if d >= new}
        self.net.not_in_month["BNXUSDT"] = set(days("2026-11-01", "2026-11-07"))
        code, text = self.go()
        self.assertEqual(code, 0, text)
        index = self.index()
        self.assertEqual((index["BNXUSDT"]["first_day"], index["BNXUSDT"]["last_day"], index["BNXUSDT"]["alive"]),
                         (old, "2026-11-07", "0"))
        self.assertEqual((index["BNXUSDT__life2"]["first_day"], index["BNXUSDT__life2"]["alive"],
                          index["BNXUSDT__life2"]["onboard_date"]), (new, "1", new))
        self.assertEqual(index["BNXUSDT__life2"]["starts_by"], "price 113.4 times away")
        self.assertEqual(index["BNXUSDT"]["onboard_date"], "")  # the exchange's date is the new contract's
        self.assertEqual(set(self.life("BNXUSDT").loc["2026-11-01":, "source"]), {"d"})
        self.assertLess(self.life("BNXUSDT__life2")["close"].iloc[0], 2)

    def test_a_contract_settled_and_listed_again_months_later_at_the_same_price(self):
        self.net.add("TLMUSDT", "2026-08-01", "2026-09-10", price=1.0, listed=False, flat_to="2026-09-20")
        self.net.add("TLMUSDT", "2026-11-03", YESTERDAY, price=1.05, onboard="2026-11-03")
        self.go()
        index = self.index()
        self.assertEqual(index["TLMUSDT"]["last_day"], "2026-09-10")  # the flat bars after it belong to no life
        self.assertEqual(index["TLMUSDT__life2"]["first_day"], "2026-11-03")
        self.assertEqual(index["TLMUSDT__life2"]["starts_by"], "53 days without a trade, 43 of them without a bar")

    def test_a_contract_unit_is_kept_with_its_multiplier(self):
        self.net.add("1000SHIBUSDT", "2026-11-01", YESTERDAY, price=0.02)
        self.net.add("NFLXUSDT", "2026-11-01", YESTERDAY, kind="TRADIFI_PERPETUAL", under="EQUITY")
        self.net.add("DEFIUSDT", "2026-11-01", YESTERDAY, under="INDEX")
        self.go()
        index = self.index()
        self.assertEqual((index["1000SHIBUSDT"]["base"], index["1000SHIBUSDT"]["multiplier"]), ("SHIB", "1000"))
        self.assertEqual({k: r["crypto"] for k, r in index.items()},
                         {"1000SHIBUSDT": "1", "BTCUSDT": "1", "ETHUSDT": "1", "NFLXUSDT": "0", "DEFIUSDT": "0"})

    def test_an_index_basket_the_exchange_no_longer_lists_is_no_coin(self):
        for symbol in ("BLUEBIRDUSDT", "BTCDOMUSDT", "DEFIUSDT", "FOOTBALLUSDT", "SRMUSDT"):
            self.net.add(symbol, "2026-09-10", "2026-10-28", listed=False)
        self.go()
        self.assertEqual({k: r["crypto"] for k, r in self.index().items()},
                         {"BLUEBIRDUSDT": "0", "BTCDOMUSDT": "0", "DEFIUSDT": "0", "FOOTBALLUSDT": "0", "SRMUSDT": "1",
                          "BTCUSDT": "1", "ETHUSDT": "1"})

    def test_a_listed_name_that_never_traded_is_in_the_index_not_in_the_store(self):
        self.net.add("GAIBUSDT", "2026-12-20", "2026-12-19", status="PENDING_TRADING", archived=False)
        self.go()
        self.assertEqual(self.index()["GAIBUSDT"]["state"], "empty")
        self.assertEqual(sorted(n for n in os.listdir(self.store) if n.startswith("binance_")),
                         ["binance_BTCUSDT.csv", "binance_ETHUSDT.csv"])

    def test_the_record_has_names_by_year_holes_and_the_agreement(self):
        self.net.add("SRMUSDT", "2025-12-01", "2026-02-10", listed=False)
        self.net.bars["SRMUSDT"].pop("2026-01-15")
        self.in_panel("SRMUSDT", days("2026-01-01", "2026-01-14"))
        self.go()
        name, payload = self.written[0]
        self.assertEqual(name, "long_store")
        got = payload["coverage"]
        self.assertEqual(got["years"]["2025"], {"traded": 1, "alive_now": 0, "dead_now": 1, "listed": 1, "ended": 0, "coins": 1})
        self.assertEqual(got["years"]["2026"], {"traded": 3, "alive_now": 2, "dead_now": 1, "listed": 2, "ended": 1, "coins": 3})
        self.assertEqual(got["holes"], {"SRMUSDT": "2026-01-15..2026-01-15"})
        self.assertEqual((got["overlap"]["days"], got["overlap"]["days_apart"], got["overlap"]["names_without"]),
                         (14, 0, ["BTCUSDT", "ETHUSDT"]))
        json.dumps(payload, allow_nan=False)
        calls = len(self.net.calls)
        code, text = self.go("--report")
        self.assertEqual((code, len(self.net.calls)), (0, calls))
        self.assertIn("2026       3          2         1", text)


    def test_the_census_keeps_the_type_of_a_contract_whose_ticker_was_given_away(self):
        self.net.add("MDTUSDT", "2026-11-01", YESTERDAY, price=0.06)
        self.go()
        later = NOW + timedelta(days=7)
        self.net.now = later
        for symbol in ("BTCUSDT", "ETHUSDT"):
            self.net.add(symbol, "2026-12-17", "2026-12-23", price=self.net.bars[symbol][YESTERDAY][0],
                         onboard=min(self.net.bars[symbol]))
        self.net.add("MDTUSDT", "2026-12-21", "2026-12-23", price=93.3, kind="TRADIFI_PERPETUAL", under="EQUITY")
        # the list of stocks now names the ticker, as it would after the next change to it
        with mock.patch.object(px, "is_crypto", lambda coin: coin not in ("MDT", "BTC")):
            code, text = self.go(now=later)
        self.assertEqual(code, 0, text)
        index = self.index()
        self.assertEqual([(r["kind"], r["crypto"], r["status"], r["onboard_date"], r["alive"]) for r in
                          (index["MDTUSDT"], index["MDTUSDT__life2"])],
                         [("PERPETUAL", "1", "not_listed", "2026-11-01", "0"),
                          ("TRADIFI_PERPETUAL", "0", "TRADING", "2026-12-21", "1")])


class Refuse(Base):
    def test_closes_that_differ_from_the_panel_refuse_the_name(self):
        self.in_panel("ETHUSDT", days("2026-11-01", YESTERDAY), scale=1.001)
        code, text = self.go()
        self.assertEqual(code, 3, text)
        self.assertIn("REFUSED panel_xs_long ETHUSDT: 46 of 46 closes differ from data/panel_xs by more than 0.01%, first "
                      "2026-11-01", text)
        self.assertFalse(os.path.exists(os.path.join(self.store, "binance_ETHUSDT.csv")))
        self.assertTrue(os.path.exists(os.path.join(self.store, "refused", "binance_ETHUSDT.csv")))
        self.assertEqual(self.index()["ETHUSDT"]["state"], "refused")
        self.assertEqual(self.index()["BTCUSDT"]["state"], "ok")
        code, text = self.go()  # nothing due: the refusal still stands
        self.assertEqual(code, 3)
        self.assertIn("1 refused and not in the store: ETHUSDT", text)

    def test_one_odd_panel_day_is_counted_not_refused(self):
        self.in_panel("ETHUSDT", days("2026-11-01", YESTERDAY))
        frame = pd.read_csv(ap.path_for("ETHUSDT"))
        frame.loc[3, "close"] *= 1.2
        frame.to_csv(ap.path_for("ETHUSDT"), index=False)
        code, _ = self.go()
        self.assertEqual((code, self.index()["ETHUSDT"]["overlap_differ"]), (0, "1"))

    def test_a_listing_that_lost_names_starts_no_round(self):
        with open(px.KNOWN, "w") as handle:
            handle.write("\n".join(f"N{i}USDT" for i in range(40)))
        code, text = self.go()
        self.assertEqual(code, 3)
        self.assertIn("REFUSED panel_xs_long 2026-12-17: no new listing: the archive listing lacks 40 of the 40 names", text)
        self.assertFalse(os.path.exists(os.path.join(self.store, "census.json")))

    def test_a_short_exchange_listing_starts_no_round(self):
        self.net.broken = {"exchangeInfo": b'{"serverTime":1,"symbols":[]}'}
        code, text = self.go()
        self.assertEqual(code, 3)
        self.assertIn("server time is 1970-01-01", text)

    def test_files_whose_content_is_wrong(self):
        good = f"{ms('2026-11-05')},1,2,1,1.5,10,{ms('2026-11-05') + 86399999},15,1,1,1,0"
        self.assertEqual(px.parse_klines("open_time,open\n" + good, "2026-11", "m"), {"2026-11-05": [1.5, 2, 1, 10, 15, "m"]})
        micro = good.replace(str(ms("2026-11-05")), str(ms("2026-11-05")) + "000")
        self.assertEqual(list(px.parse_klines(micro, "2026-11", "m")), ["2026-11-05"])
        self.assertEqual(px.parse_klines(f"{ms('2026-11-05')},0,0,0,0,0,1,0,0,0,0,0", "2026-11", "m"), {})
        for text, why in ((good + "\n" + good, "twice"), (good.replace(",2,1,", ",1,1,"), "not a price bar"),
                          (good.replace(str(ms("2026-11-05")), str(ms("2026-11-05") + 8 * 3_600_000)), "not at 00:00 UTC"),
                          (good.replace(str(ms("2026-11-05")), str(ms("2026-12-05"))), "in the file of"),
                          ("<html>", "not a kline")):
            with self.assertRaisesRegex(px.BadFile, why):
                px.parse_klines(text, "2026-11", "m")
        stamp = ms("2026-11-05") + 3
        self.assertEqual(px.parse_funding(f"{stamp},8,0.0001\n{stamp + 8 * 3_600_000},8,\n{stamp + 16 * 3_600_000},4,0.0002",
                                          "2026-11", "m")["2026-11-05"][1:], [2, 4, "m"])
        with self.assertRaisesRegex(px.BadFile, "in the file of"):
            px.parse_funding(f"{stamp},8,0.0001", "2026-10", "m")

    def test_a_file_that_never_matches_its_checksum_refuses_the_name_on_the_third_day(self):
        self.net.broken = {"ETHUSDT-1d-2026-11.zip.CHECKSUM": b"0000  ETHUSDT-1d-2026-11.zip"}
        for day, want in ((0, 75), (1, 75), (2, 3)):
            code, text = self.go(now=NOW + timedelta(days=day))
            self.assertEqual(code, want, text)
        self.assertIn("m:2026-11: failed on 3 days, last: Mismatch", text)
        self.net.broken = {}
        self.assertEqual(self.go("--redo", "ETHUSDT", now=NOW + timedelta(days=2))[0], 0)
        self.assertEqual(self.index()["ETHUSDT"]["state"], "ok")

    def test_an_outage_never_counts_against_a_name(self):
        self.go("--symbols", "BTCUSDT")
        self.net.broken = {"ETHUSDT-1d-": TimeoutError("timed out")}
        for day in range(1, 6):
            code, text = self.go(now=NOW + timedelta(days=day))
            self.assertEqual(code, 75, text)
        self.net.broken = {}
        self.assertEqual(self.go(now=NOW + timedelta(days=6))[0], 0)
        self.assertEqual(self.index()["ETHUSDT"]["state"], "ok")


class Standing(Base):
    """The scheduler's view of a refusal: health at :05 reads the job's last record. A run that refused nothing new exited
    75 or 0, so a name still refused was posted as cleared an hour later, without its symbol, and a second one refused
    in the next hour was never posted (2026-12-17 review)."""

    def setUp(self):
        super().setUp()
        for symbol in ("AAAUSDT", "MMMUSDT", "ZZZUSDT"):
            self.net.add(symbol, "2026-11-01", YESTERDAY, price=2.0)
        for symbol in ("AAAUSDT", "MMMUSDT"):
            self.in_panel(symbol, days("2026-11-01", YESTERDAY), scale=1.3)
        self.job, self.posts = next(j for j in scheduler.JOBS if j["name"] == "panel_xs_long"), []
        results = os.path.join(self.root, "results")
        os.makedirs(results)
        for name, value in (("ROOT", self.root), ("RESULTS", results), ("UNWRITTEN", {}), ("JOBS", [self.job]),
                            ("post", lambda text: self.posts.append(text) or {"posted": True})):
            p = mock.patch.object(scheduler, name, value)
            p.start()
            self.addCleanup(p.stop)

    def slot(self, hour, *argv, day=17):
        """The :45 run of an hour and the health check at :05 after it: the run's exit code and what was posted."""
        now = datetime(2026, 12, day, hour, 45, tzinfo=timezone.utc)
        code, text = self.go(*argv, now=now)
        scheduler.record(self.job, now, {"exit": code, "ok": code in self.job["ok_codes"], "tail": text[-300:]})
        return code, self.health(now + timedelta(minutes=20))

    def health(self, now):
        told = len(self.posts)
        scheduler.post_on_change(scheduler.failed_jobs(now), now)
        return self.posts[told:]

    def test_each_refused_name_is_posted_once_and_cleared_when_it_passes(self):
        code, posts = self.slot(9, "--symbols", "BTCUSDT,AAAUSDT")
        self.assertEqual((code, len(posts)), (3, 1), posts)
        self.assertTrue(posts[0].startswith("health new: panel_xs_long: AAAUSDT refused since 2026-12-17: 46 of 46 closes "),
                        posts)
        self.assertEqual(self.slot(10, "--symbols", "ETHUSDT"), (3, []))  # the round goes on past it
        code, posts = self.slot(11, "--symbols", "MMMUSDT")  # a second one, while the first stands
        self.assertEqual((code, len(posts)), (3, 1), posts)
        self.assertTrue(posts[0].startswith("health new: panel_xs_long: MMMUSDT refused since 2026-12-17: "), posts)
        self.assertEqual(self.slot(12), (3, []))  # ZZZUSDT ends the round
        self.assertEqual(self.slot(13), (3, []))  # nothing due
        for symbol in ("AAAUSDT", "MMMUSDT"):
            os.remove(ap.path_for(symbol))
        self.assertEqual(self.slot(14, "--redo", "AAAUSDT"), (3, ["health cleared: panel_xs_long: AAAUSDT refused (1 standing)"]))
        self.assertEqual(self.slot(15, "--redo", "MMMUSDT"), (0, ["health cleared: panel_xs_long: MMMUSDT refused"]))

    def test_the_run_names_what_stands_from_earlier_runs(self):
        self.go("--symbols", "BTCUSDT,AAAUSDT")
        code, text = self.go("--symbols", "ETHUSDT")
        self.assertEqual(code, 3)
        self.assertIn("REFUSED panel_xs_long: 1 still refused since 2026-12-17: AAAUSDT (ops/panel_xs_long_refused.json)", text)
        self.assertTrue(text.strip().splitlines()[-1].startswith("SUMMARY panel_xs_long"))

    def test_a_listing_that_stays_short_and_a_full_disk_stand_under_one_key(self):
        self.net.broken = {"exchangeInfo": b'{"serverTime":1,"symbols":[]}'}
        code, posts = self.slot(9)
        self.assertEqual((code, len(posts)), (3, 1))
        self.assertTrue(posts[0].startswith("health new: panel_xs_long: round refused since 2026-12-17: no new listing: "), posts)
        self.assertEqual(self.slot(10), (3, []))
        self.net.broken = {}
        with mock.patch.object(px.shutil, "disk_usage", return_value=mock.Mock(free=1_000_000_000)):
            self.assertEqual(self.slot(11), (3, []))
        for symbol in ("AAAUSDT", "MMMUSDT"):
            os.remove(ap.path_for(symbol))
        self.assertEqual(self.slot(12), (0, ["health cleared: panel_xs_long: round refused"]))

    def test_a_run_that_finds_the_lock_taken_clears_nothing(self):
        import fcntl
        self.slot(9, "--symbols", "BTCUSDT,AAAUSDT")
        with open(px.LOCK, "a+") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.assertEqual(self.slot(10), (3, []))

    def test_the_hours_the_job_leaves_out_clear_nothing(self):
        self.assertEqual(len(self.slot(4, "--symbols", "BTCUSDT,AAAUSDT")[1]), 1)
        for hour in (6, 7, 8):  # 05 to 07 have no run
            self.assertEqual(self.health(datetime(2026, 12, 17, hour, 5, tzinfo=timezone.utc)), [])
        self.assertEqual(self.slot(8, "--symbols", "ETHUSDT"), (3, []))


class LastDays(Base):
    """A contract that died this month keeps its last days (2026-12-17 review): the archive alone has them when the API
    serves another contract under the symbol, or none."""
    LATER = datetime(2026, 12, 18, 8, 45, tzinfo=timezone.utc)

    def setUp(self):
        super().setUp()
        self.net.add("DEADUSDT", "2026-10-01", "2026-12-09", price=10.0)

    def fall(self, symbol, first, last):
        """The contract loses 30% a day from first to last, its final days."""
        self.net.add(symbol, first, last, price=self.net.bars[symbol][pl.shift(first, -1)][0], drift=-0.3, onboard="2026-10-01")

    def at(self, now, day_to):
        self.net.now, self.net.day_to = now, day_to
        for symbol in ("BTCUSDT", "ETHUSDT"):
            self.net.add(symbol, "2026-12-17", "2026-12-17", price=self.net.bars[symbol][YESTERDAY][0],
                         onboard=min(self.net.bars[symbol]))
        code, text = self.go(now=now)
        self.assertEqual(code, 0, text)
        self.assertIn("round complete", text)
        return self.index()

    def relist(self):
        self.fall("DEADUSDT", "2026-12-10", "2026-12-13")
        self.net.add("DEADUSDT", "2026-12-15", "2026-12-17", price=150.0, onboard="2026-12-15")
        self.net.api_bars["DEADUSDT"] = {d: b for d, b in self.net.bars["DEADUSDT"].items() if d >= "2026-12-15"}

    def ends(self, index, symbol="DEADUSDT"):
        return [(r["last_day"], r["alive"]) for k, r in index.items() if r["symbol"] == symbol]

    def test_a_symbol_listed_again_this_month_keeps_the_old_contracts_days(self):
        self.relist()
        index = self.at(self.LATER, "2026-12-16")  # a first build
        self.assertEqual(self.ends(index), [("2026-12-13", "0"), ("2026-12-17", "1")])
        self.assertEqual(set(self.life("DEADUSDT").loc["2026-12-01":, "source"]), {"d"})
        self.assertLess(self.life("DEADUSDT")["close"].iloc[-1], 3)

    def test_a_name_built_this_month_that_is_then_listed_again(self):
        self.at(datetime(2026, 12, 10, 8, 45, tzinfo=timezone.utc), "2026-12-08")
        self.relist()
        index = self.at(self.LATER, "2026-12-16")
        self.assertEqual(self.ends(index), [("2026-12-13", "0"), ("2026-12-17", "1")])

    def test_a_name_built_this_month_that_is_gone_by_the_next_round(self):
        self.at(datetime(2026, 12, 10, 8, 45, tzinfo=timezone.utc), "2026-12-08")
        self.fall("DEADUSDT", "2026-12-10", "2026-12-14")
        del self.net.info["DEADUSDT"]
        index = self.at(self.LATER, "2026-12-16")
        self.assertEqual(self.ends(index), [("2026-12-14", "0")])
        again = datetime(2026, 12, 25, 8, 45, tzinfo=timezone.utc)
        self.net.now, self.net.day_to = again, "2026-12-23"
        self.net.calls.clear()
        self.go(now=again)  # listed once a round while a day may still come, and no file twice
        self.assertEqual(len([u for u in self.net.asked("prefix=" + px.KLINES_D) if "DEADUSDT" in u]), 1)
        self.assertEqual([u for u in self.net.asked(".zip") if "DEADUSDT" in u], [])
        self.net.calls.clear()
        self.go(now=again + timedelta(hours=1))
        self.assertEqual([u for _, u in self.net.calls if "DEADUSDT" in u], [])

    def test_a_contract_dead_for_months_is_not_listed_again_for_its_flat_bars(self):
        self.net.add("SRMUSDT", "2026-09-10", "2026-10-28", price=1.0, listed=False, flat_to="2026-12-16")
        self.at(datetime(2026, 12, 14, 8, 45, tzinfo=timezone.utc), "2026-12-12")
        self.net.calls.clear()
        self.at(datetime(2026, 12, 22, 8, 45, tzinfo=timezone.utc), "2026-12-20")
        self.assertEqual([u for u in self.net.asked("prefix=data") if "SRMUSDT" in u], [])


class Resume(Base):
    def setUp(self):
        super().setUp()
        for i in range(4):
            self.net.add(f"C{i}USDT", "2026-07-01", YESTERDAY, price=5.0 + i)
        self.net.add("DEADUSDT", "2026-05-01", "2026-08-20", listed=False)

    def test_a_run_stopped_anywhere_ends_at_the_same_store(self):
        self.go()
        whole = {k: v for k, v in self.tree(self.store).items() if "binance_" in k}
        requests = len([1 for a, _ in self.net.calls if a == "archive"])
        shutil.rmtree(self.store)
        self.net.calls.clear()
        runs, code = 0, 75
        with mock.patch.object(px, "CHUNK", 2):
            while code == 75 and runs < 200:
                ticks = iter(range(10_000))
                out = px.run(getter=self.net.get, now=NOW, max_seconds=3, clock=lambda: next(ticks) / 10)
                code, runs = (0 if out["completed"] else 75), runs + 1
        self.assertGreater(runs, 3)
        self.assertEqual({k: v for k, v in self.tree(self.store).items() if "binance_" in k}, whole)
        # what was fetched is not fetched again
        self.assertEqual(len([1 for a, _ in self.net.calls if a == "archive"]), requests)

    def test_a_crash_in_the_middle_of_a_name_keeps_what_came(self):
        real, calls = self.net.get, []

        def dies(url, timeout=30, allowance="shared"):
            calls.append(url)
            if len(calls) == 40:
                raise KeyboardInterrupt
            return real(url, timeout, allowance)
        with self.assertRaises(KeyboardInterrupt), mock.patch.object(px, "WORKERS", 1):
            px.run(getter=dies, now=NOW)
        kept = [n for n in os.listdir(os.path.join(self.store, "parts"))]
        self.assertTrue(kept)
        self.assertEqual(self.go()[0], 0)

    def test_a_kill_before_the_round_is_recorded_as_finished(self):
        real, written = px.save_json, []

        def dies(path, value):
            if path.endswith("meta.json"):
                written.append(path)
                if len(written) == 3:  # the round's start, its last names, then complete_to
                    raise KeyboardInterrupt
            real(path, value)
        with self.assertRaises(KeyboardInterrupt), mock.patch.object(px, "save_json", dies):
            px.run(getter=self.net.get, now=NOW)
        with open(os.path.join(self.store, "meta.json")) as handle:
            self.assertIsNone(json.load(handle)["complete_to"])
        self.net.calls.clear()
        code, text = self.go(now=NOW + timedelta(hours=1))
        self.assertEqual((code, self.net.calls), (0, []), text)
        self.assertIn("0 symbols built, 0 of 7 left", text)
        self.assertIn("round complete", text)
        self.assertEqual([name for name, _ in self.written], ["long_store"])
        with open(os.path.join(self.store, "meta.json")) as handle:
            self.assertEqual(json.load(handle)["complete_to"], YESTERDAY)
        self.assertIn("nothing due", self.go(now=NOW + timedelta(hours=2))[1])

    def test_a_lost_census_starts_a_round_and_never_finishes_one(self):
        self.go("--symbols", "BTCUSDT")
        os.remove(os.path.join(self.store, "census.json"))
        self.net.broken = {"exchangeInfo": OSError("down")}
        code, text = self.go()
        self.assertEqual(code, 3, text)
        with open(os.path.join(self.store, "meta.json")) as handle:
            self.assertIsNone(json.load(handle)["complete_to"])
        self.net.broken = {}
        self.assertEqual(self.go()[0], 0)
        self.assertEqual(len(self.index()), 7)

    def test_the_next_round_asks_only_for_the_new_days(self):
        self.go()
        self.net.calls.clear()
        code, text = self.go(now=NOW + timedelta(hours=1))
        self.assertEqual((code, self.net.calls), (0, []))
        self.assertIn("nothing due", text)
        later = NOW + timedelta(days=7)
        self.net.now = later
        for symbol in [s for s in self.net.bars if s != "DEADUSDT"]:
            last = self.net.bars[symbol][YESTERDAY][0]
            self.net.add(symbol, "2026-12-17", "2026-12-23", price=last, onboard=min(self.net.bars[symbol]))
        before = self.tree(os.path.join(self.store, "parts"))[os.path.join(self.store, "parts", "DEADUSDT.json")]
        code, text = self.go(now=later)
        self.assertEqual(code, 0, text)
        self.assertEqual(self.net.asked(".zip"), [])
        self.assertEqual(len(self.net.asked("klines?")), 6)  # one call for a live name's week, none for a dead one
        self.assertEqual(self.life("BTCUSDT").index[-1], "2026-12-23")
        self.assertEqual(self.tree(os.path.join(self.store, "parts"))[os.path.join(self.store, "parts", "DEADUSDT.json")], before)

    def test_a_new_months_files_replace_the_apis_rows(self):
        self.go()
        later = datetime(2027, 1, 8, 8, 45, tzinfo=timezone.utc)
        self.net.now, self.net.month_to = later, "2026-12-31"
        for symbol in [s for s in self.net.bars if s != "DEADUSDT"]:
            self.net.add(symbol, "2026-12-17", "2027-01-07", price=self.net.bars[symbol][YESTERDAY][0],
                         onboard=min(self.net.bars[symbol]))
        row = self.net.bars["ETHUSDT"]["2026-12-05"]  # the archive gives a day differently from what the API said
        self.net.bars["ETHUSDT"]["2026-12-05"] = (round(row[0] * 1.001, 8), *row[1:])
        code, text = self.go(now=later)
        self.assertEqual(code, 0, text)
        self.assertEqual({k: r["restated"] for k, r in self.index().items() if r["restated"] != "0"}, {"ETHUSDT": "1"})
        btc = self.life("BTCUSDT")
        self.assertEqual((set(btc.loc["2026-12-01":"2026-12-31", "source"]), set(btc.loc["2027-01-01":, "source"])),
                         ({"m"}, {"a"}))

    def test_a_rebuild_with_fewer_lives_than_before(self):
        # a hole of seven days or more reads as two lives until a later file fills it. The second life's file then goes to
        # refused/, which does not exist while no name was ever refused
        hole = days("2026-11-10", "2026-11-18")
        self.net.add("AHOLEUSDT", "2026-10-01", YESTERDAY, price=3.0)
        kept = {d: self.net.bars["AHOLEUSDT"].pop(d) for d in hole}
        self.net.month_to = "2026-10-31"
        self.net.now = first = datetime(2026, 12, 3, 8, 45, tzinfo=timezone.utc)
        self.assertEqual(self.go(now=first)[0], 0)
        self.assertEqual([k for k in self.index() if k.startswith("AHOLE")], ["AHOLEUSDT", "AHOLEUSDT__life2"])
        self.assertFalse(os.path.exists(os.path.join(self.store, "refused")))
        self.net.bars["AHOLEUSDT"].update(kept)
        self.net.month_to = "2026-11-30"
        self.net.now = later = datetime(2026, 12, 11, 8, 45, tzinfo=timezone.utc)
        code, text = self.go(now=later)
        self.assertEqual(code, 0, text)
        self.assertEqual([k for k in self.index() if k.startswith("AHOLE")], ["AHOLEUSDT"])
        self.assertEqual(len(self.life("AHOLEUSDT")), len(days("2026-10-01", "2026-12-10")))
        self.assertEqual(os.listdir(os.path.join(self.store, "refused")), ["binance_AHOLEUSDT__life2.csv"])

    def test_five_failures_in_a_row_end_the_run(self):
        self.go("--symbols", "BTCUSDT")
        self.net.calls.clear()
        self.net.broken = {".zip": OSError("down")}
        code, text = self.go()
        self.assertEqual(code, 75)
        self.assertIn("stopped: 5 failed requests in a row", text)
        self.assertLess(len(self.net.calls), 80)

    def test_the_exchange_shutting_the_address_out_ends_the_run_at_once(self):
        self.net.broken = {"klines?": urllib.error.HTTPError("u", 418, "I'm a teapot", None, None)}
        code, text = self.go()
        self.assertEqual(code, 75)
        self.assertIn("stopped: Binance answered 418", text)
        self.assertEqual(len(self.net.asked("klines?")), 1)

    def test_a_second_run_waits_for_the_first(self):
        import fcntl
        os.makedirs(os.path.dirname(px.LOCK))
        with open(px.LOCK, "a+") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            code, text = self.go()
        self.assertEqual((code, self.net.calls), (75, []))
        self.assertIn("WAITING", text)

    def test_a_nearly_full_disk_fetches_nothing(self):
        with mock.patch.object(px.shutil, "disk_usage", return_value=mock.Mock(free=1_000_000_000)):
            code, text = self.go()
        self.assertEqual((code, self.net.calls), (3, []))
        self.assertIn("under 2 GB free", text)


class Pace(Base):
    def test_archive_and_api_calls_have_their_own_allowances(self):
        self.go()
        self.assertEqual({a for a, url in self.net.calls if "amazonaws" in url}, {"archive"})
        self.assertEqual({a for a, url in self.net.calls if "fapi" in url}, {"long_store"})
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(rate_budget, "STATE", os.path.join(tmp, "b.json")), \
                mock.patch.object(rate_budget, "LOCK", os.path.join(tmp, "b.json.lock")):
            self.assertEqual([rate_budget._take(1000.0, "long_store") for _ in range(41)][39:], [0.0, 60.1])
            self.assertEqual([rate_budget._take(1000.0, "archive") for _ in range(241)][239:], [0.0, 60.1])
            self.assertEqual(rate_budget._take(1000.0, "shared"), 0.0)  # neither touches the shared bucket

    def test_without_a_stub_every_request_goes_through_the_rate_budget(self):
        with mock.patch.object(rate_budget, "get", return_value=b"x") as get:
            net = px.Net()
            net.archive("https://a")
            net.api("https://b", timeout=30)
        self.assertEqual([(c.args[0], c.kwargs) for c in get.call_args_list],
                         [("https://a", {"timeout": 60, "allowance": "archive"}),
                          ("https://b", {"timeout": 30, "allowance": "long_store"})])
        self.assertEqual(net.spacing, 0.25)

    def test_archive_requests_are_spaced(self):
        net = px.Net(clock=lambda: 100.0, sleep=(slept := []).append)
        net.getter = lambda url, timeout, allowance: b""
        for _ in range(5):
            net.archive("u")
        self.assertEqual(slept, [0.25, 0.5, 0.75, 1.0])


class Listing(Base):
    def test_every_page_of_a_listing_is_read(self):
        self.net.page = 7
        net = px.Net(self.net.get)
        keys, _ = px.list_keys(px.KLINES_D + "BTCUSDT/1d/", net)
        self.assertEqual([px.when_of(k) for k in keys], days("2026-10-20", "2026-12-15"))
        self.net.page = 1
        _, folders = px.list_keys(px.KLINES_M, net, delimiter="/")
        self.assertEqual(folders, [px.KLINES_M + "BTCUSDT/", px.KLINES_M + "ETHUSDT/"])

    def test_a_listing_stops_at_the_settlement_day(self):
        self.net.page = 10
        net = px.Net(self.net.get)
        px.list_keys(px.KLINES_D + "BTCUSDT/1d/", net, until="2026-10-22")
        self.assertEqual(len(self.net.calls), 1)


class Scheduled(unittest.TestCase):
    def test_hourly_outside_the_morning_pulls(self):
        job = next(j for j in scheduler.JOBS if j["name"] == "panel_xs_long")
        self.assertEqual((job["at"], job["args"]), (":45", ["--max-seconds", "420"]))
        at = lambda h, m: scheduler.due(job, datetime(2026, 12, 18, h, m, tzinfo=timezone.utc))  # noqa: E731
        self.assertEqual([h for h in range(24) if at(h, 50)], [h for h in range(24) if h not in (5, 6, 7)])
        self.assertFalse(at(8, 44))
        self.assertTrue(scheduler.clean(job, {"ok": True, "exit": 75}))


if __name__ == "__main__":
    unittest.main()
