"""universe_refresh keeps the Binance rows of data/universe.csv current (2026-12-17 review: frozen since 2026-11-02).

A settled contract goes on printing flat zero-volume bars, so a name is retired only when the exchange says it ended and
no bar traded since; its delisting date is the last day it traded. A listing that failed or came back short, or a run
that would retire or add more names than a day explains, writes nothing and prints REFUSED. No name ever leaves the
file. No network: the getter is a fake that answers like exchangeInfo and klines.
"""

import contextlib
import csv
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest import mock
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "scripts"))

import pandas as pd  # noqa: E402

import append_panel_xs as ap  # noqa: E402
import delisted_pull  # noqa: E402
import scheduler  # noqa: E402
import universe_refresh as ur  # noqa: E402
from regime_tester import pit  # noqa: E402

NOW = datetime(2026, 12, 17, 4, 10, tzinfo=timezone.utc)
YESTERDAY = "2026-12-16"
FROZEN = "2026-11-02"


def ms(day):
    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)


def days(first, last):
    d, out = date.fromisoformat(first), []
    while d <= date.fromisoformat(last):
        out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def perp(symbol, status="TRADING", onboard="2021-01-01", settle=None, kind="PERPETUAL", under="COIN", quote="USDT"):
    return {"symbol": symbol, "pair": symbol, "contractType": kind, "underlyingType": under, "status": status,
            "quoteAsset": quote, "marginAsset": quote, "onboardDate": ms(onboard) + 9 * 3_600_000,
            "deliveryDate": ms(settle) + 9 * 3_600_000 if settle else 4133404800000}


class Base(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        data = os.path.join(self.root, "data")
        self.panel = os.path.join(data, "panel_xs")
        os.makedirs(self.panel)
        for target, name, value in (
                (ap, "PANEL", self.panel), (ap, "UNIVERSE", os.path.join(data, "universe.csv")),
                (ur, "SPAN", os.path.join(data, "binance_span.csv")),
                (ur, "LISTINGS", os.path.join(data, "binance_listings.csv")),
                (ur, "HISTORY", os.path.join(data, "universe_history")), (ur, "MIN_TRADING", 4),
                (ur, "RELISTED_STATE", os.path.join(self.root, "ops", "universe_relisted.json"))):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.rows, self.spans, self.listed, self.klines, self.calls = [], [], [], {}, []
        self.server_time = int(NOW.timestamp() * 1000)
        for symbol in ("BTCUSDT", "ETHUSDT", "SOLUSDT", "ADAUSDT"):
            self.name(symbol)

    # ------------------------------------------------ fixtures
    def name(self, symbol, first="2021-01-01", last=FROZEN, dead=False, listed=True, traded_to=YESTERDAY, flat_to=None,
             panel=True, **kw):
        self.rows.append({"exchange": "binance", "symbol": symbol, "first_bar": first, "last_bar": last,
                          "delisted": int(dead), "delisting_date": last if dead else "",
                          "delisted_basis": "last_bar_stale" if dead else ""})
        self.spans.append({"symbol": symbol, "first": first, "last": last, "days": 100})
        if listed:
            self.listed.append(perp(symbol, onboard=kw.pop("onboard", first), **kw))
        if panel:
            self.panel_file(symbol, traded_to, flat_to)

    def panel_file(self, symbol, traded_to, flat_to=None, start="2026-09-01"):
        rows = [{"date": d, "close": 2.0, "volume_base": 5.0, "volume_usd": 10.0} for d in days(start, traded_to)]
        if flat_to:
            rows += [{"date": d, "close": 2.0, "volume_base": 0.0, "volume_usd": 0.0}
                     for d in days(traded_to, flat_to)[1:]]
        pd.DataFrame(rows).to_csv(ap.path_for(symbol), index=False)

    def write(self):
        with open(ap.UNIVERSE, "w", newline="") as fh:
            w = csv.DictWriter(fh, ur.UNIVERSE_FIELDS)
            w.writeheader()
            w.writerows(self.rows + [
                {"exchange": "bybit", "symbol": "XRPUSDT", "first_bar": "2021-05-01", "last_bar": FROZEN, "delisted": 0,
                 "delisting_date": "", "delisted_basis": ""},
                {"exchange": "okx", "symbol": "LUNA-USDT-SWAP", "first_bar": "2021-05-01", "last_bar": "2022-05-13",
                 "delisted": 1, "delisting_date": "2022-05-13", "delisted_basis": "span_flag"}])
        with open(ur.SPAN, "w", newline="") as fh:
            w = csv.DictWriter(fh, ["symbol", "first", "last", "days"])
            w.writeheader()
            w.writerows(self.spans)

    def getter(self, url, timeout=30):
        self.calls.append(url)
        if "exchangeInfo" in url:
            return json.dumps({"serverTime": self.server_time, "symbols": self.listed}).encode()
        q = parse_qs(urlparse(url).query)
        bars = self.klines.get(q["symbol"][0])
        if bars is None:
            raise OSError("HTTP Error 400: Bad Request")
        lo, hi = int(q["startTime"][0]), int(q["endTime"][0])
        return json.dumps([[ms(d), "2", "2", "2", "2", str(v), ms(d) + 86_399_999, str(v)] for d, v in bars
                           if lo <= ms(d) <= hi]).encode()

    def go(self, *argv, getter=None):
        self.written = []
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = ur.main(list(argv), getter=getter or self.getter, now=NOW,
                           writer=lambda name, payload, inputs: self.written.append((name, payload)) or "x")
        return code, out.getvalue()

    def table(self, path=None):
        with open(path or ap.UNIVERSE, newline="") as fh:
            return {(r.get("exchange", "binance"), r["symbol"]): r for r in csv.DictReader(fh)}

    def bytes(self):
        out = {}
        for path in (ap.UNIVERSE, ur.SPAN):
            with open(path, "rb") as fh:
                out[path] = fh.read()
        return out


class Retire(Base):
    def test_a_settled_name_printing_flat_bars_is_retired_at_its_last_trade(self):
        self.name("BNXUSDT", traded_to="2026-11-20", flat_to=YESTERDAY, status="SETTLING", settle="2026-11-20")
        self.write()
        code, text = self.go()
        self.assertEqual(code, 0, text)
        row = self.table()[("binance", "BNXUSDT")]
        self.assertEqual((row["delisted"], row["delisting_date"], row["last_bar"], row["delisted_basis"], row["first_bar"]),
                         ("1", "2026-11-20", "2026-11-20", "exchange_settled", "2021-01-01"))
        self.assertIn("RETIRED universe_refresh: BNXUSDT (last traded 2026-11-20)", text)
        self.assertEqual(ap.live_names(), ["ADAUSDT", "BTCUSDT", "ETHUSDT", "SOLUSDT"])
        self.assertTrue(os.path.exists(ap.path_for("BNXUSDT")))  # its history stays
        self.assertEqual(len(self.calls), 1)  # the panel confirmed it, no kline call

    def test_a_trading_name_is_never_retired_whatever_the_panel_says(self):
        self.name("HALTUSDT", traded_to="2026-12-01", flat_to=YESTERDAY)
        self.write()
        code, text = self.go()
        self.assertEqual(code, 0)
        self.assertEqual(self.table()[("binance", "HALTUSDT")]["delisted"], "0")
        self.assertIn("FLAT universe_refresh: HALTUSDT: trading per the exchange, no volume since 2026-12-01", text)

    def test_a_settled_name_with_volume_after_its_settlement_is_held(self):
        self.name("ODDUSDT", traded_to=YESTERDAY, status="SETTLING", settle="2026-12-01")
        self.write()
        code, text = self.go()
        self.assertEqual(self.table()[("binance", "ODDUSDT")]["delisted"], "0")
        self.assertIn("HELD universe_refresh: ODDUSDT: settled 2026-12-01 per the exchange, but the panel has volume on "
                      "2026-12-16", text)

    def test_a_name_settled_yesterday_waits_for_a_closed_day(self):
        self.name("PNUTUSDT", status="SETTLING", settle=YESTERDAY)
        self.write()
        code, text = self.go()
        self.assertEqual(self.table()[("binance", "PNUTUSDT")]["delisted"], "0")
        self.assertIn("1 settling", text)

    def test_a_panel_file_that_stops_early_is_confirmed_by_the_klines_or_held(self):
        for symbol in ("AUSDT", "BUSDT", "CUSDT", "DUSDT"):
            self.name(symbol, traded_to="2026-11-28", status="SETTLING", settle="2026-12-01")
        self.klines = {"AUSDT": [("2026-11-29", 5), ("2026-12-01", 4), ("2026-12-02", 0), ("2026-12-03", 0)],
                       "BUSDT": [("2026-11-29", 5), ("2026-12-03", 7)],  # traded after its settlement
                       "CUSDT": []}  # no bars prove nothing; DUSDT's call fails
        self.write()
        code, text = self.go()
        got = {s: self.table()[("binance", s)]["delisted"] for s in ("AUSDT", "BUSDT", "CUSDT", "DUSDT")}
        self.assertEqual(got, {"AUSDT": "1", "BUSDT": "0", "CUSDT": "0", "DUSDT": "0"})
        self.assertEqual(self.table()[("binance", "AUSDT")]["delisting_date"], "2026-12-01")
        self.assertIn("DUSDT: settled 2026-12-01 per the exchange, not confirmed by the panel or the klines", text)

    def test_a_name_gone_from_a_full_listing_needs_three_flat_days(self):
        self.name("GONEUSDT", traded_to="2026-12-10", flat_to=YESTERDAY, listed=False)
        self.name("THINUSDT", traded_to="2026-12-10", flat_to="2026-12-12", listed=False)
        self.name("BLANKUSDT", listed=False, panel=False)
        self.write()
        code, text = self.go()
        table = self.table()
        self.assertEqual((table[("binance", "GONEUSDT")]["delisted"], table[("binance", "GONEUSDT")]["delisted_basis"],
                          table[("binance", "GONEUSDT")]["delisting_date"]), ("1", "not_listed", "2026-12-10"))
        self.assertEqual(table[("binance", "THINUSDT")]["delisted"], "0")
        self.assertEqual(table[("binance", "BLANKUSDT")]["delisted"], "0")

    def test_the_backlog_leaves_in_batches_oldest_first(self):
        for i in range(45):
            d = (date(2025, 1, 1) + timedelta(days=i)).isoformat()
            self.name(f"OLD{i:02d}USDT", traded_to="2026-09-01", flat_to=YESTERDAY, status="SETTLING", settle="2026-09-01")
            self.rows[-1]["first_bar"] = d
        self.write()
        sizes = []
        for _ in range(4):
            code, text = self.go()
            self.assertEqual(code, 0, text)
            sizes.append(len(self.written[0][1]["retired"]))
        self.assertEqual(sizes, [20, 20, 5, 0])

    def test_the_backlog_pace_keeps_the_boards_partial_day_rule_quiet(self):
        # 597 coins had a year of closes on 2026-12-17, 139 of them settled (exchangeInfo, that day)
        count, gone = [597] * 10, 0
        while gone < 139:
            gone += min(ur.BATCH, 139 - gone)
            count.append(597 - gone)
        n = pd.Series(count + [458] * 10, dtype=float)
        self.assertTrue((n >= 0.8 * n.rolling(8).median().shift(1)).iloc[8:].all())
        n = pd.Series([597.0] * 10 + [458.0])  # all at once
        self.assertFalse((n >= 0.8 * n.rolling(8).median().shift(1)).iloc[-1])


class Relisted(Base):
    """A new contract under the symbol of a row that is still live: in the backlog, held, or after refused runs."""

    def joined(self, symbol, old_last, flat_to, listed, price=95.0):
        """The old contract's bars, flat ones after its end, and the new contract's from its listing day on."""
        self.name(symbol, traded_to=old_last, flat_to=flat_to, onboard=listed)
        path = ap.path_for(symbol)
        frame = pd.read_csv(path)
        new = [{"date": d, "close": price, "volume_base": 5.0, "volume_usd": 10.0} for d in days(listed, YESTERDAY)]
        pd.concat([frame, pd.DataFrame(new)]).to_csv(path, index=False)

    def test_the_old_contract_is_retired_before_the_new_one_is_joined_to_its_file(self):
        self.name("RELUSDT", traded_to="2026-12-10", flat_to="2026-12-14", onboard="2026-12-15")
        self.name("SOONUSDT", traded_to="2026-12-10", flat_to=YESTERDAY, status="PENDING_TRADING", onboard="2026-12-17")
        self.name("STOCKUSDT", traded_to="2026-12-10", flat_to=YESTERDAY, kind="TRADIFI_PERPETUAL", under="EQUITY",
                  onboard="2026-12-17")
        self.write()
        code, text = self.go()
        self.assertEqual(code, 0, text)
        for symbol in ("RELUSDT", "SOONUSDT", "STOCKUSDT"):
            row = self.table()[("binance", symbol)]
            self.assertEqual((row["delisted"], row["delisting_date"], row["delisted_basis"]),
                             ("1", "2026-12-10", "relisted"))
        self.assertEqual(ap.live_names(), ["ADAUSDT", "BTCUSDT", "ETHUSDT", "SOLUSDT"])  # panel_append leaves the file alone
        self.assertIn("RELUSDT: a new contract listed 2026-12-15, the old one last traded 2026-12-10", text)
        self.assertIn("STOCKUSDT: a new EQUITY contract listed 2026-12-17, the old one last traded 2026-12-10", text)
        code, text = self.go()  # and it stays held, by name, on every later run
        self.assertEqual(self.table()[("binance", "RELUSDT")]["delisted"], "1")
        self.assertIn("RELISTED universe_refresh: RELUSDT: a new contract listed 2026-12-15, the old one ended 2026-12-10", text)

    def test_a_contract_already_in_the_old_file_is_found_and_counted(self):
        self.joined("LATEUSDT", "2026-12-01", "2026-12-14", "2026-12-15")
        self.joined("UNITUSDT", "2026-12-14", None, "2026-12-15")  # a new price unit the next day, as BNXUSDT in 2023
        self.write()
        code, text = self.go()
        self.assertEqual(code, 0, text)
        self.assertEqual([self.table()[("binance", s)]["delisting_date"] for s in ("LATEUSDT", "UNITUSDT")],
                         ["2026-12-01", "2026-12-14"])
        self.assertIn("LATEUSDT: a new contract listed 2026-12-15, the old one last traded 2026-12-01; 2 days of the new one "
                      "are in its file", text)

    def test_it_leaves_at_once_however_long_the_backlog(self):
        for i in range(25):
            self.name(f"OLD{i:02d}USDT", traded_to="2026-09-01", flat_to=YESTERDAY, status="SETTLING", settle="2026-09-01")
        self.name("RELUSDT", traded_to="2026-10-10", flat_to=YESTERDAY, onboard="2026-12-17")
        self.write()
        code, text = self.go()
        self.assertEqual((code, len(self.written[0][1]["retired"])), (0, 20), text)
        self.assertIn("RELUSDT", self.written[0][1]["retired"])

    def test_a_moved_listing_date_retires_no_coin_that_traded_through_it(self):
        self.name("MOVEDUSDT", onboard="2026-12-10")
        self.name("TODAYUSDT", onboard="2026-12-17")
        self.name("OLDJOINUSDT", first="2022-10-06", onboard="2026-09-15", traded_to="2026-09-10")
        frame = pd.read_csv(ap.path_for("OLDJOINUSDT"))
        more = [{"date": d, "close": 9.0, "volume_base": 5.0, "volume_usd": 10.0} for d in days("2026-09-15", YESTERDAY)]
        pd.concat([frame, pd.DataFrame(more)]).to_csv(ap.path_for("OLDJOINUSDT"), index=False)
        self.write()
        code, text = self.go()
        self.assertEqual(code, 0, text)
        self.assertEqual({self.table()[("binance", s)]["delisted"] for s in ("MOVEDUSDT", "TODAYUSDT", "OLDJOINUSDT")}, {"0"})
        self.assertIn("MOVEDUSDT: the exchange now lists it since 2026-12-10, but it traded through that day", text)
        self.assertNotIn("OLDJOINUSDT", text)  # joined long before this script ran; data/panel_xs stays as it is

    def without(self, symbol, *gone):
        """The symbol's panel file lacks these days."""
        frame = pd.read_csv(ap.path_for(symbol))
        frame[~frame["date"].isin(gone)].to_csv(ap.path_for(symbol), index=False)

    def test_a_row_the_panel_lacks_retires_no_living_coin(self):
        # a coin retired by mistake here never came back: its moved listing date is later than its delisting date
        self.name("HOLEUSDT", onboard="2026-12-02")
        self.without("HOLEUSDT", "2026-12-01")
        self.name("BEHINDUSDT", onboard="2026-12-16", traded_to="2026-12-15")
        self.name("ASKUSDT", onboard="2026-12-02")  # the call for its days fails
        self.without("ASKUSDT", "2026-12-01")
        self.klines = {"HOLEUSDT": [(d, 5) for d in days("2026-11-01", YESTERDAY)]}
        self.write()
        for _ in range(2):
            code, text = self.go()
            self.assertEqual(code, 0, text)
            self.assertEqual({self.table()[("binance", s)]["delisted"] for s in ("HOLEUSDT", "BEHINDUSDT", "ASKUSDT")}, {"0"})
            self.assertIn("HOLEUSDT: the exchange now lists it since 2026-12-02, but it traded through that day per the "
                          "klines", text)
            self.assertIn("BEHINDUSDT: the exchange now lists it since 2026-12-16, but its panel file has no day of it", text)
            self.assertIn("ASKUSDT: the exchange now lists it since 2026-12-02, but its panel file lacks days before that, "
                          "and the klines do not say", text)
            self.assertNotIn("RELISTED", text)

    def test_a_break_the_panel_has_no_rows_for_is_shown_by_the_klines(self):
        self.joined("GAPUSDT", "2026-12-01", None, "2026-12-10", price=2.0)
        self.joined("LATERUSDT", "2026-12-01", None, "2026-12-10", price=2.0)
        new = [(d, 5) for d in days("2026-12-10", YESTERDAY)]
        self.klines = {"GAPUSDT": new,  # the new contract's bars are all there is; the next one's old bars are still served
                       "LATERUSDT": [("2026-12-01", 5), ("2026-12-02", 5), ("2026-12-03", 5), ("2026-12-04", 0)] + new}
        self.write()
        code, text = self.go()
        self.assertEqual(code, 0, text)
        self.assertEqual([(self.table()[("binance", s)]["delisted"], self.table()[("binance", s)]["delisting_date"])
                          for s in ("GAPUSDT", "LATERUSDT")], [("1", "2026-12-01"), ("1", "2026-12-03")])

    def test_the_owner_is_told_of_each_relisted_symbol_once(self):
        # exit 0 and a line past the 300 characters the scheduler keeps: nobody read that MDTUSDT had left the universe
        # with 57 days of another contract in its file (2026-12-17 review)
        self.joined("MDTUSDT", "2026-10-12", "2026-10-20", "2026-10-21")
        self.listed[-1].update(contractType="TRADIFI_PERPETUAL", underlyingType="EQUITY")
        self.name("COINUSDT", traded_to="2026-12-10", flat_to="2026-12-14", onboard="2026-12-15")
        self.name("STOCKUSDT", traded_to="2026-12-10", flat_to=YESTERDAY, kind="TRADIFI_PERPETUAL", under="EQUITY",
                  onboard="2026-12-17")  # no day of it in the file, and stocks are not added: nothing to decide
        self.name("LITUSDT", last="2025-11-01", dead=True, onboard="2025-12-23", panel=False)
        self.write()
        job, posts = next(j for j in scheduler.JOBS if j["name"] == "universe_refresh"), []
        results = os.path.join(self.root, "results")
        os.makedirs(results)
        for name, value in (("ROOT", self.root), ("RESULTS", results), ("UNWRITTEN", {}), ("JOBS", [job]),
                            ("guard_problems", lambda: []),
                            ("post", lambda text: posts.append(text) or {"posted": True})):
            p = mock.patch.object(scheduler, name, value)
            p.start()
            self.addCleanup(p.stop)

        def morning(day, getter=None):
            now = NOW + timedelta(days=day)
            code, text = self.go(getter=getter)
            scheduler.record(job, now, {"exit": code, "ok": code == 0, "tail": text[-300:]})
            now += timedelta(minutes=55)
            told = len(posts)
            with mock.patch.object(scheduler.urllib.request, "urlopen", side_effect=OSError("no network")):
                found = [p for p in scheduler.health(now)["problems"] if p.startswith("universe_refresh")]
            scheduler.post_on_change(found, now)
            return code, posts[told:]

        code, new = morning(0)
        self.assertEqual((code, len(new)), (0, 1), new)
        self.assertEqual(new[0].replace("; universe_refresh", "\nuniverse_refresh").splitlines(), [
            "health new: universe_refresh: LITUSDT relisted since 2025-12-23: a new contract, the old one ended 2025-11-01; "
            "not live until the owner decides",
            "universe_refresh: MDTUSDT relisted since 2026-10-21: a new EQUITY contract, the old one ended 2026-10-12; 57 "
            "days of the new one are in its file",
            "universe_refresh: COINUSDT relisted since 2026-12-15: a new contract, the old one ended 2026-12-10; not live "
            "until the owner decides"])
        self.assertEqual(morning(1), (0, []))  # the three rows are delisted now; their lines stand as they were
        code, new = morning(2, getter=lambda url, timeout=30: b"{}")  # a refused run clears none of them
        self.assertEqual((code, len(new), "cleared" in new[0]), (3, 1, False), new)
        with mock.patch.object(ur, "DECIDED", {("LITUSDT", "2025-12-23"): "left out", ("COINUSDT", "2026-12-15"): "left out"}):
            code, new = morning(3)
        self.assertEqual((code, new), (0, ["health cleared: universe_refresh: COINUSDT relisted; universe_refresh: LITUSDT "
                                           "relisted; universe_refresh: failed (1 standing)"]))

    def test_many_new_listing_dates_at_once_are_refused(self):
        for i in range(ur.MAX_FRESH + 1):
            self.name(f"R{i:02d}USDT", traded_to="2026-10-10", flat_to=YESTERDAY, onboard="2026-12-17")
        self.write()
        before = self.bytes()
        code, text = self.go()
        self.assertEqual((code, self.bytes()), (3, before), text)
        self.assertIn("11 names would be retired", text)


class Refuse(Base):
    def refused(self, text, code, before):
        self.assertEqual(code, 3, text)
        self.assertTrue(text.strip().splitlines()[-1].startswith("REFUSED universe_refresh 2026-12-17: "), text)
        self.assertIn("nothing written", text)
        self.assertEqual(self.bytes(), before)
        self.assertFalse(os.path.exists(ur.LISTINGS))
        self.assertTrue(self.written[0][1]["refused"])

    def check(self, getter=None, *argv):
        self.write()
        before = self.bytes()
        code, text = self.go(*argv, getter=getter)
        self.refused(text, code, before)
        return text

    def test_a_failed_call(self):
        def down(url, timeout=30):
            raise TimeoutError("timed out")
        self.assertIn("exchangeInfo failed (TimeoutError", self.check(down))

    def test_an_error_body_a_cut_body_and_an_empty_listing(self):
        for body in (b'{"code":-1003,"msg":"Too many requests"}', b'{"serverTime":17975', b"[]",
                     json.dumps({"serverTime": int(NOW.timestamp() * 1000), "symbols": []}).encode()):
            self.check(lambda url, timeout=30, body=body: body)

    def test_a_short_listing_retires_nobody(self):
        for i in range(6):  # they traded yesterday, but the answer does not carry them
            self.name(f"N{i}USDT", listed=False)
        self.assertIn("lacks 6 live names that traded in the last 3 days the panel has, to 2026-12-16", self.check())

    def test_a_short_listing_is_seen_with_a_panel_that_is_behind(self):
        # panel_append down for days, as in December 2026: no live name has traded in the last 3 calendar days
        for i in range(6):
            self.name(f"N{i}USDT", listed=False)
        for row in self.rows:
            self.panel_file(row["symbol"], "2026-12-05")
        self.assertIn("lacks 6 live names that traded in the last 3 days the panel has, to 2026-12-05", self.check())

    def test_a_name_whose_own_file_stopped_long_ago_does_not_refuse_the_run(self):
        for i in range(6):  # gone from the exchange with no flat bar to show for it: held, as before
            self.name(f"N{i}USDT", listed=False, traded_to="2026-10-01")
            self.name(f"LIVE{i}USDT")  # most files are current, so the six are behind on their own
        self.write()
        code, text = self.go()
        self.assertEqual(code, 0, text)
        self.assertIn("6 held", text)

    def test_btc_missing(self):
        self.listed = [row for row in self.listed if row["symbol"] != "BTCUSDT"] + [perp("AAVEUSDT")]
        self.assertIn("does not list BTCUSDT as trading", self.check())

    def test_a_stale_server_clock(self):
        self.server_time -= 3 * 86_400_000
        self.assertIn("more than a day from this box's clock", self.check())

    def test_too_many_fresh_names_and_the_exact_allowance(self):
        for i in range(12):
            self.name(f"F{i:02d}USDT", traded_to="2026-12-10", flat_to=YESTERDAY, status="SETTLING", settle="2026-12-10")
        text = self.check()
        self.assertIn("12 names would be retired", text)
        self.assertIn("--allow-retire 12", text)
        self.assertEqual(len(self.written[0][1]["found"]["ended"]), 12)  # the record names them
        before = self.bytes()
        code, text = self.go("--allow-retire", "11")
        self.refused(text, code, before)
        code, text = self.go("--allow-retire", "12")
        self.assertEqual(code, 0, text)
        self.assertEqual(sum(r["delisted"] == "1" for r in self.table().values()), 12 + 1)

    def test_too_many_new_names(self):
        self.listed += [perp(f"NEW{i}USDT", onboard="2026-11-20") for i in range(ur.MAX_ADD + 1)]
        self.assertIn("names would be added", self.check())

    def test_a_table_it_does_not_know(self):
        self.write()
        with open(ap.UNIVERSE, "w") as fh:
            fh.write("exchange,symbol,delisted\nbinance,BTCUSDT,0\n")
        code, text = self.go()
        self.assertEqual(code, 3)
        self.assertIn("lacks columns", text)


class Add(Base):
    def test_a_new_coin_is_added_with_its_listing_date_after_a_week(self):
        self.listed += [perp("NEWUSDT", onboard="2026-12-01"), perp("YOUNGUSDT", onboard="2026-12-12"),
                        perp("SOONUSDT", status="PENDING_TRADING", onboard="2026-12-20"),
                        perp("NFLXUSDT", kind="TRADIFI_PERPETUAL", under="EQUITY", onboard="2026-12-01"),
                        perp("BASKETUSDT", under="INDEX", onboard="2026-12-01"),
                        perp("BTCUSDC", quote="USDC"), perp("BAD/NAMEUSDT", onboard="2026-12-01"),
                        {**perp("BTCUSDT"), "symbol": "BTCUSDT_261225", "contractType": "CURRENT_QUARTER"}]
        self.write()
        code, text = self.go()
        self.assertEqual(code, 0, text)
        row = self.table()[("binance", "NEWUSDT")]
        self.assertEqual((row["first_bar"], row["last_bar"], row["delisted"]), ("2026-12-01", YESTERDAY, "0"))
        binance = {s for venue, s in self.table() if venue == "binance"}
        self.assertEqual(binance, {"BTCUSDT", "ETHUSDT", "SOLUSDT", "ADAUSDT", "NEWUSDT"})
        self.assertIn("1 added, 1 listed under 7 days", text)
        self.assertIn("2 not coins", text)
        # every USDT perp is in the listings file, also the ones that do not enter the universe
        kept = self.table(ur.LISTINGS)
        self.assertEqual(kept[("binance", "NFLXUSDT")]["contract_type"], "TRADIFI_PERPETUAL")
        self.assertEqual(kept[("binance", "YOUNGUSDT")]["onboard_date"], "2026-12-12")
        self.assertNotIn(("binance", "BTCUSDC"), kept)
        self.assertNotIn(("binance", "BAD/NAMEUSDT"), kept)

    def test_a_new_name_is_pulled_by_the_existing_daemons(self):
        import pull_listed_history as plh
        self.listed.append(perp("NEWUSDT", onboard="2026-12-01"))
        self.write()
        self.go()
        self.assertIn("NEWUSDT", ap.live_names())  # panel_append extends it
        with mock.patch.object(plh, "PANEL", self.panel):
            self.assertTrue(plh.needs_pull("binance", "NEWUSDT"))  # listed_pull fetches its history and funding

    def test_a_relisted_symbol_is_held_and_a_wrong_retirement_is_undone(self):
        self.name("LITUSDT", last="2025-11-01", dead=True, onboard="2025-12-23")
        self.name("WRONGUSDT", last="2026-11-25", dead=True, onboard="2021-01-01")
        self.write()
        code, text = self.go()
        table = self.table()
        self.assertEqual(table[("binance", "LITUSDT")]["delisted"], "1")
        self.assertIn("RELISTED universe_refresh: LITUSDT: a new contract listed 2025-12-23, the old one ended "
                      "2025-11-01", text)
        self.assertEqual((table[("binance", "WRONGUSDT")]["delisted"], table[("binance", "WRONGUSDT")]["delisting_date"]),
                         ("0", ""))
        self.assertIn("REVIVED universe_refresh: WRONGUSDT", text)

    def test_a_settlement_announced_for_later_is_named(self):
        self.name("BYEUSDT", settle="2026-12-22")
        self.write()
        code, text = self.go()
        self.assertIn("ENDS-SOON universe_refresh: BYEUSDT 2026-12-22", text)
        self.assertEqual(self.table()[("binance", "BYEUSDT")]["delisted"], "0")


class Files(Base):
    def test_no_name_leaves_and_other_venues_are_kept_as_read(self):
        self.name("CAKEUSDT", first="2021-02-01")
        self.name("CAKEUSDT", first="2021-03-01", listed=False)  # the box's file lists it twice
        self.write()
        before = self.table()
        code, text = self.go()
        after = self.table()
        self.assertEqual(set(before), set(after))
        self.assertEqual(after[("bybit", "XRPUSDT")], before[("bybit", "XRPUSDT")])
        self.assertEqual(after[("okx", "LUNA-USDT-SWAP")], before[("okx", "LUNA-USDT-SWAP")])
        self.assertEqual(after[("binance", "CAKEUSDT")]["first_bar"], "2021-02-01")
        with mock.patch.object(scheduler, "UNIVERSE", ap.UNIVERSE):
            self.assertEqual(scheduler.universe_problems(), [])
        self.assertEqual(self.written[0][1]["repeated_rows_joined"], 1)

    def test_a_second_run_changes_nothing(self):
        self.name("BNXUSDT", traded_to="2026-11-20", flat_to=YESTERDAY, status="SETTLING", settle="2026-11-20")
        self.write()
        self.go()
        first = self.bytes()
        self.go()
        self.assertEqual(self.bytes(), first)

    def test_a_dry_run_writes_nothing(self):
        self.name("BNXUSDT", traded_to="2026-11-20", flat_to=YESTERDAY, status="SETTLING", settle="2026-11-20")
        self.write()
        before = self.bytes()
        code, text = self.go("--dry-run")
        self.assertEqual((code, self.bytes(), self.written), (0, before, []))
        self.assertFalse(os.path.exists(ur.LISTINGS))
        self.assertIn("dry run: live 5 -> 4; 1 retired", text)

    def test_the_files_before_a_change_are_kept(self):
        self.name("BNXUSDT", traded_to="2026-11-20", flat_to=YESTERDAY, status="SETTLING", settle="2026-11-20")
        self.write()
        before = self.bytes()
        self.go()
        with open(os.path.join(ur.HISTORY, "2026-12-17_universe.csv"), "rb") as fh:
            self.assertEqual(fh.read(), before[ap.UNIVERSE])

    def test_the_span_file_moves_with_the_universe(self):
        self.name("BNXUSDT", traded_to="2026-11-20", flat_to=YESTERDAY, status="SETTLING", settle="2026-11-20")
        self.name("DEADUSDT", last="2024-05-28", dead=True, listed=False)
        self.listed.append(perp("NEWUSDT", onboard="2026-12-01"))
        self.write()
        data = os.path.dirname(ur.SPAN)
        for venue, row in (("bybit", "XRPUSDT,2021-05-01,2026-11-02,100,0"), ("okx", "LUNA,2021-05-01,2022-05-13,9,1")):
            with open(os.path.join(data, f"{venue}_span.csv"), "w") as fh:
                fh.write("symbol,first,last,days,stopped\n" + row + "\n")
        self.go()
        spans = {r["symbol"]: r for r in self.table(ur.SPAN).values()}
        self.assertEqual(spans["SOLUSDT"], {"symbol": "SOLUSDT", "first": "2021-01-01", "last": YESTERDAY, "days": "144"})
        self.assertEqual((spans["BNXUSDT"]["last"], spans["DEADUSDT"]["last"], spans["NEWUSDT"]["first"]),
                         ("2026-11-20", "2024-05-28", "2026-12-01"))
        # the listing mask now reaches yesterday for the live names, and only BNX, DEAD and LUNA read as delisted
        found = pit.span_rows(data).set_index("symbol")
        self.assertEqual(sorted(found.index[found["delisted"] == 1]), ["BNXUSDT", "DEADUSDT", "LUNA"])
        mask = pit.listing_mask(["2026-12-10"], ["SOLUSDT", "BNXUSDT"],
                                {s: (r.listed_from, r.listed_to) for s, r in found.iterrows()})
        self.assertEqual(mask.iloc[0].tolist(), [True, False])
        # delisted_pull's walk sees the newly dead names and no live one
        with mock.patch.object(delisted_pull, "ROOT", self.root), mock.patch.object(
                delisted_pull, "VENUES", (("data/binance_span.csv", "BINANCE", lambda s: s),)):
            self.assertEqual({r["symbol"] for r in delisted_pull.dead_names("2026-12-17")}, {"BNXUSDT", "DEADUSDT"})

    def test_the_summary_is_last_and_fits_the_schedulers_tail(self):
        for i in range(30):
            self.name(f"LONGERNAME{i:02d}USDT", traded_to="2026-09-01", flat_to=YESTERDAY, status="SETTLING",
                      settle="2026-09-01")
        self.write()
        code, text = self.go()
        last = text.strip().splitlines()[-1]
        self.assertTrue(last.startswith("SUMMARY universe_refresh 2026-12-17: live 34 -> 14; 20 retired, 10 settled left"))
        self.assertLess(len(last), 298)
        name, payload = self.written[0]
        self.assertEqual(name, "binance_listing")  # not the job's name: the scheduler writes results/<date>_<job>.json
        json.dumps(payload, allow_nan=False)


class Scheduled(unittest.TestCase):
    def test_a_daily_slot_whose_refusal_is_a_failure_and_is_tried_again(self):
        job = next(j for j in scheduler.JOBS if j["name"] == "universe_refresh")
        self.assertEqual((job["script"], job["at"]), ("scripts/universe_refresh.py", "04:12"))
        self.assertFalse(scheduler.clean(job, {"ok": False, "exit": 3}))
        self.assertNotIn(3, job.get("done_codes", ()))
        self.assertTrue(os.path.exists(os.path.join(REPO, job["script"])))


if __name__ == "__main__":
    unittest.main()
