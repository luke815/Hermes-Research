"""The Laevitas puller finishes perpetuals before it opens the futures store."""

import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import laevitas_pull as pull  # noqa: E402


def _day_ms(text):
    return int(datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)


class PullOrder(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.perp = os.path.join(self.root, "perpetuals")
        self.fut = os.path.join(self.root, "futures")
        os.makedirs(self.perp)
        pull.STORE = self.perp
        pull.FUTURES_STORE = self.fut
        pull.INSTRUMENTS = os.path.join(self.root, "instruments.json")
        # every test pends families, and pending() writes the closed-family stamp: keep it in the temp root, or the
        # run rewrites the tracked data/laevitas/family_closed.json (on the box that dirties the checkout)
        pull.CLOSED_STAMP = os.path.join(self.root, "family_closed.json")
        pull._CLOSED = None
        json.dump([
            {"market": "BINANCE", "type": "perpetual", "instrument": "BTCUSDT", "currency": "BTC"},
            {"market": "BINANCE", "type": "future", "instrument": "BTCUSDT_261225", "currency": "BTC"},
        ], open(pull.INSTRUMENTS, "w"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_fully_paged_file_older_than_the_lag_is_pending_today(self):
        """Every page fetched does not make a file current once its last bar ages past the vendor lag."""
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        older = datetime.fromordinal(
            datetime.now(timezone.utc).date().toordinal() - (pull.VENDOR_LAG_DAYS + 1)
        ).strftime("%Y-%m-%d")
        json.dump({
            "meta": {"total_pages": 1, "total": 1},
            "pages_fetched": 1,
            "items": [{"date": _day_ms(older)}],
        }, open(os.path.join(self.perp, "BINANCE_BTCUSDT.json"), "w"))
        self.assertFalse(pull.body_complete(json.load(open(
            os.path.join(self.perp, "BINANCE_BTCUSDT.json"))), today))
        left = pull.pending()
        self.assertEqual(left[0]["instrument"], "BTCUSDT")

    def test_a_bar_two_days_behind_is_current_and_an_older_one_is_not(self):
        """The vendor's newest bar lags the calendar by two days.

        Demanding yesterday refetches that name every cycle and the family
        behind it never starts. A bar older than the lag is still pending.
        """
        today = datetime.now(timezone.utc).date()
        lagged = datetime.fromordinal(today.toordinal() - pull.VENDOR_LAG_DAYS)
        older = datetime.fromordinal(lagged.toordinal() - 1)
        body = {"meta": {"total_pages": 1, "total": 1}, "pages_fetched": 1,
                "items": [{"date": _day_ms(lagged.strftime("%Y-%m-%d"))}]}
        self.assertTrue(pull.body_complete(body, today.strftime("%Y-%m-%d")))
        body["items"] = [{"date": _day_ms(older.strftime("%Y-%m-%d"))}]
        self.assertFalse(pull.body_complete(body, today.strftime("%Y-%m-%d")))

    def test_a_refetch_that_reaches_no_later_bar_closes_the_name(self):
        """A dead name refetched to the same last bar is done for the day.

        Refetching it again keeps the family behind it from ever starting.
        A refetch that returns no bars does not close a file that had some.
        """
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        saved = {"items": [{"date": _day_ms("2026-11-17")}]}
        self.assertTrue(pull.same_end(saved, {"items": [{"date": _day_ms("2026-11-17")}]}))
        self.assertFalse(pull.same_end(saved, {"items": [{"date": _day_ms("2026-11-18")}]}))
        self.assertFalse(pull.same_end(saved, {"items": []}))
        marked = {"items": [{"date": _day_ms("2026-11-17")}], "checked_on": today}
        self.assertTrue(pull.body_complete(marked, today))
        self.assertFalse(pull.body_complete(
            {"items": [{"date": _day_ms("2026-11-17")}], "checked_on": "2026-11-20"}, today))

    def test_a_400_recorded_8_days_ago_is_pending_again(self):
        """A 400 is done for 7 days, then the name is fetched again."""
        today = datetime.now(timezone.utc).date()
        recent = datetime.fromordinal(today.toordinal() - 6).strftime("%Y-%m-%d")
        old = datetime.fromordinal(today.toordinal() - 8).strftime("%Y-%m-%d")
        json.dump({"items": [], "error": 400, "error_on": recent},
                  open(os.path.join(self.perp, "BINANCE_BTCUSDT.json"), "w"))
        self.assertNotIn("perpetual", [r["type"] for r in pull.pending()])
        json.dump({"items": [], "error": 404, "error_on": old},
                  open(os.path.join(self.perp, "BINANCE_BTCUSDT.json"), "w"))
        self.assertEqual(pull.pending()[0]["instrument"], "BTCUSDT")
        json.dump({"items": [], "error": 400},
                  open(os.path.join(self.perp, "BINANCE_BTCUSDT.json"), "w"))
        self.assertEqual(pull.pending()[0]["instrument"], "BTCUSDT")

    def test_a_failing_name_does_not_stall_the_next(self):
        """A 500 defers the name, and the next cycle takes a different one."""
        import urllib.error
        json.dump([
            {"market": "BINANCE", "type": "perpetual", "instrument": "BTCUSDT", "currency": "BTC"},
            {"market": "BINANCE", "type": "perpetual", "instrument": "ETHUSDT", "currency": "ETH"},
        ], open(pull.INSTRUMENTS, "w"))
        pull.DEFERRED = os.path.join(self.root, "deferred.json")

        def fail(row, end):
            raise urllib.error.HTTPError("url", 500, "down", hdrs=None, fp=None)

        pull.pull = fail
        first = pull.cycle({})
        self.assertEqual(first["deferred"], 1)
        left = pull.pending()
        self.assertEqual(left[0]["instrument"], "ETHUSDT")
        self.assertEqual(left[1]["instrument"], "BTCUSDT")

    def test_capped_file_stays_pending_and_futures_wait(self):
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        json.dump({
            "meta": {"total_pages": 3, "total": 2000},
            "pages_fetched": 2,
            "items": [{"date": _day_ms("2024-01-01")}],
        }, open(os.path.join(self.perp, "BINANCE_BTCUSDT.json"), "w"))
        left = pull.pending()
        self.assertEqual([r["instrument"] for r in left], ["BTCUSDT"])
        self.assertFalse(os.path.isdir(self.fut))

    def test_yesterdays_bar_is_current_so_futures_stay_open(self):
        yesterday = (datetime.now(timezone.utc).date().toordinal() - 1)
        text = datetime.fromordinal(yesterday).strftime("%Y-%m-%d")
        json.dump({
            "meta": {"total_pages": 2, "total": 1001},
            "pages_fetched": 1,
            "items": [{"date": _day_ms(text)}],
        }, open(os.path.join(self.perp, "BINANCE_BTCUSDT.json"), "w"))
        left = pull.pending()
        self.assertEqual(left[0]["type"], "future")
        self.assertEqual(left[0]["instrument"], "BTCUSDT_261225")

    def test_current_perpetual_opens_the_futures_store(self):
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        json.dump({
            "meta": {"total_pages": 1, "total": 1},
            "pages_fetched": 1,
            "items": [{"date": _day_ms(today)}],
        }, open(os.path.join(self.perp, "BINANCE_BTCUSDT.json"), "w"))
        left = pull.pending()
        self.assertEqual([r["instrument"] for r in left], ["BTCUSDT_261225"])
        self.assertEqual(left[0]["type"], "future")

    def _current(self, folder, name):
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        os.makedirs(folder, exist_ok=True)
        json.dump({
            "meta": {"total_pages": 1, "total": 1},
            "pages_fetched": 1,
            "items": [{"date": _day_ms(today)}],
        }, open(os.path.join(folder, name), "w"))

    def test_futures_finish_before_options_and_liquidations(self):
        self._current(self.perp, "BINANCE_BTCUSDT.json")
        left = pull.pending()
        self.assertEqual(left[0]["type"], "future")
        self._current(self.fut, "BINANCE_BTCUSDT_261225.json")
        pull.OPTION_CONTRACTS = os.path.join(self.root, "option_contracts.json")
        pull.OPTION_MATURITIES = os.path.join(self.root, "option_maturities.json")
        pull.OPTIONS_STORE = os.path.join(self.root, "options")
        pull.LIQUIDATIONS_STORE = os.path.join(self.root, "liquidations")
        pull.CATALOG = os.path.join(self.root, "catalog.json")
        json.dump({"params": {"maturities": {"data": {
            "deribit": {"BTC": ["25DEC26"]},
        }}}}, open(pull.CATALOG, "w"))
        left = pull.pending()
        self.assertEqual(left[0].get("list"), True)
        self.assertFalse(os.path.isdir(pull.LIQUIDATIONS_STORE))
        json.dump([{
            "market": "DERIBIT", "type": "option", "currency": "BTC",
            "instrument": "BTC-25DEC26-20000-C", "expiry": "25DEC26",
        }], open(pull.OPTION_CONTRACTS, "w"))
        json.dump([["DERIBIT", "BTC", "25DEC26"]], open(pull.OPTION_MATURITIES, "w"))
        left = pull.pending()
        self.assertEqual(left[0]["instrument"], "BTC-25DEC26-20000-C")
        self.assertEqual(left[0]["type"], "option")
        self._current(pull.OPTIONS_STORE, "DERIBIT_BTC-25DEC26-20000-C.json")
        left = pull.pending()
        self.assertEqual(left[0]["type"], "liquidation")
        self.assertIn("BTC", [r["instrument"] for r in left])

    def test_one_saved_strike_does_not_finish_the_maturity(self):
        self._current(self.perp, "BINANCE_BTCUSDT.json")
        self._current(self.fut, "BINANCE_BTCUSDT_261225.json")
        pull.OPTION_CONTRACTS = os.path.join(self.root, "option_contracts.json")
        pull.OPTION_MATURITIES = os.path.join(self.root, "option_maturities.json")
        pull.OPTIONS_STORE = os.path.join(self.root, "options")
        pull.LIQUIDATIONS_STORE = os.path.join(self.root, "liquidations")
        pull.CATALOG = os.path.join(self.root, "catalog.json")
        json.dump({"params": {"maturities": {"data": {
            "deribit": {"TRX": ["17NOV26", "18NOV26"]},
        }}}}, open(pull.CATALOG, "w"))
        json.dump([{
            "market": "DERIBIT", "type": "option", "currency": "TRX",
            "instrument": "TRX_USDC-18NOV26-0d31-P", "expiry": "18NOV26",
        }], open(pull.OPTION_CONTRACTS, "w"))
        left = pull.pending()
        self.assertEqual(left[0].get("list"), True)
        self.assertFalse(os.path.isdir(pull.LIQUIDATIONS_STORE))
        # An empty call is still walked, so the next cycle moves on.
        json.dump([["DERIBIT", "TRX", "17NOV26"]], open(pull.OPTION_MATURITIES, "w"))
        left = pull.pending()
        self.assertEqual(left[0].get("list"), True)
        json.dump([
            ["DERIBIT", "TRX", "17NOV26"],
            ["DERIBIT", "TRX", "18NOV26"],
        ], open(pull.OPTION_MATURITIES, "w"))
        left = pull.pending()
        self.assertEqual(left[0]["type"], "option")
        self.assertEqual(left[0]["instrument"], "TRX_USDC-18NOV26-0d31-P")

    def test_a_closed_family_is_not_reread(self):
        self._current(self.perp, "BINANCE_BTCUSDT.json")
        self._current(self.fut, "BINANCE_BTCUSDT_261225.json")
        pull.CLOSED_STAMP = os.path.join(self.root, "family_closed.json")
        pull._CLOSED = None
        pull.OPTION_CONTRACTS = os.path.join(self.root, "option_contracts.json")
        pull.OPTION_MATURITIES = os.path.join(self.root, "option_maturities.json")
        pull.OPTIONS_STORE = os.path.join(self.root, "options")
        pull.CATALOG = os.path.join(self.root, "catalog.json")
        pull.pending()
        self.assertIn("perpetual", json.load(open(pull.CLOSED_STAMP)))
        os.remove(os.path.join(self.perp, "BINANCE_BTCUSDT.json"))
        time.sleep(0.05)
        open(os.path.join(self.perp, "BINANCE_BTCUSDT.json"), "w").write("{")
        left = pull.pending()
        self.assertEqual(left[0]["instrument"], "BTCUSDT")


if __name__ == "__main__":
    unittest.main()
