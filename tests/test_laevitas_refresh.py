"""A deleted day is refilled by the next run, with no model action.

The daily series of backlog N10 (basis, OI-weighted funding, realized vol) are
extended from a fake getter: a good page goes to <stem>_v.json, a page that
fails the guard writes nothing and the run exits 3, and the window and its
60-day cap come from the last saved day of the same quantity.
"""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import laevitas_refresh as refresh  # noqa: E402


def _ms(day):
    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)


class Refill(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        refresh.STORE = self.tmp.name
        refresh.SERIES = (("rr_btc", "/historical/options/type/risk_reversal/deribit/BTC/25d"),)
        # key() reads /opt/data/.env, which exists only on the box; the getter is fake, so any key will do
        self.key = mock.patch.object(refresh, "key", lambda: "test-key")
        self.key.start()

    def tearDown(self):
        self.key.stop()
        self.tmp.cleanup()

    def test_a_deleted_day_is_requested_again(self):
        today = datetime.now(timezone.utc).date().isoformat()
        window = refresh.days(today)
        kept = [window[0], window[2]]
        json.dump([{"date": _ms(day), "30": 1.0} for day in kept],
                  open(os.path.join(self.tmp.name, "rr_btc_a.json"), "w"))
        asked = []

        def getter(url, headers, timeout, allowance):
            asked.append(url)
            return {"items": [{"date": _ms(window[1]), "30": 2.0}]}

        filled = refresh.refill(today, getter)
        self.assertEqual(filled["rr_btc"], [window[1]])
        self.assertEqual(len(asked), 1)
        saved = json.load(open(os.path.join(self.tmp.name, "rr_btc_gap.json")))
        self.assertEqual(saved[0]["30"], 2.0)

    def test_a_complete_window_makes_no_request(self):
        today = datetime.now(timezone.utc).date().isoformat()
        window = refresh.days(today)
        json.dump([{"date": _ms(day), "30": 1.0} for day in window],
                  open(os.path.join(self.tmp.name, "rr_btc_a.json"), "w"))

        def getter(url, headers, timeout, allowance):
            raise AssertionError("nothing was missing")

        filled = refresh.refill(today, getter)
        self.assertEqual(filled["rr_btc"], [])


def _span(first, last):
    start = datetime.strptime(first, "%Y-%m-%d").date()
    end = datetime.strptime(last, "%Y-%m-%d").date()
    return [(start + timedelta(days=i)).isoformat() for i in range((end - start).days + 1)]


def _venues(day, shift=0.0):
    """A venue row as futures_annualized_basis/90 returns it; the values move with the day."""
    n = int(day.replace("-", "")) % 97 / 10
    return {"date": _ms(day), "BINANCE": 5.0 + n + shift, "OKX": 5.5 + n + shift, "DERIBIT": 4.5 + n + shift,
            "HUOBI": None}


def _tenors(day):
    """A row of the OI-weighted tenor curve, the other quantity the old job saved under the basis stem."""
    return {"date": _ms(day), "7": 3.0, "30": 4.0, "90": 5.0, "365": 6.0}


BASIS_BTC = ("basis_btc", "futures_annualized_basis", "BTC", {"days": 90}, "venue")
RV_BTC = ("rv_btc", "realized_volatility", "BTC", {}, "lookback")
OIW_BTC = ("oiw_funding_btc", "oi_weighted_funding", "BTC", {}, "funding")


class Vendor:
    """A fake getter for the v2 funding-history route: it serves `rows(series, day)` inside the asked window,
    under "data" or, as the MCP envelope shows it, without."""

    def __init__(self, rows, wrap=True):
        self.rows = rows
        self.wrap = wrap
        self.asked = []

    def __call__(self, url, headers, timeout, allowance):
        assert allowance == "laevitas" and headers.get("X-API-Key") == "test-key"
        query = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(url).query).items()}
        self.asked.append(query)
        days = _span(query["start"][:10], query["end"][:10])
        items = [row for row in (self.rows(query["series"], day) for day in days) if row is not None]
        body = {"items": items, "meta": {"total_pages": 1}}
        return {"data": body} if self.wrap else {"series": query["series"], **body}


class Daily(unittest.TestCase):
    """The box on 2026-12-17: venue rows to 11-04, the tenor curve 11-05..11-28 under the same stem."""

    TODAY = "2026-12-17"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for patch in (mock.patch.object(refresh, "STORE", self.tmp.name),
                      mock.patch.object(refresh, "SERIES", ()),
                      mock.patch.object(refresh, "DAILY", (BASIS_BTC,)),
                      mock.patch.object(refresh, "key", lambda: "test-key")):
            patch.start()
            self.addCleanup(patch.stop)
        self.old = os.path.join(self.tmp.name, "basis_btc_ai1.json")
        rows = [_venues(day) for day in _span("2026-09-01", "2026-11-04")]
        rows += [_tenors(day) for day in _span("2026-11-05", "2026-11-28")]
        with open(self.old, "w") as fh:
            json.dump(rows, fh)
        with open(self.old, "rb") as fh:
            self.old_bytes = fh.read()

    def path(self, stem="basis_btc"):
        return os.path.join(self.tmp.name, f"{stem}_v.json")

    def run_main(self, vendor, today=TODAY):
        out = io.StringIO()
        seen = {}

        def writer(name, payload, inputs):
            seen.update(name=name, payload=payload)
            return f"results/{today}_{name}.json"

        with contextlib.redirect_stdout(out):
            code = refresh.main(vendor, writer, today)
        return code, out.getvalue(), seen

    def test_a_good_page_is_written_to_the_v_file(self):
        vendor = Vendor(lambda series, day: _venues(day))
        code, out, seen = self.run_main(vendor)
        self.assertEqual(code, 0, out)
        got = seen["payload"]["daily"]["basis_btc"]
        self.assertEqual(got["window"], ["2026-10-21", "2026-12-16"])
        self.assertEqual((got["overlap"], got["agree"], got["last"]), (15, 15, "2026-12-16"))
        self.assertEqual(got["new"], len(_span("2026-11-05", "2026-12-16")))
        with open(self.path()) as fh:
            written = json.load(fh)
        self.assertEqual([refresh._day(r["date"]) for r in written], _span("2026-10-21", "2026-12-16"))
        # the tenor-curve days are restated as venue rows, and the older file is never touched
        by_day = {refresh._day(r["date"]): r for r in written}
        self.assertEqual(by_day["2026-11-10"], _venues("2026-11-10"))
        with open(self.old, "rb") as fh:
            self.assertEqual(fh.read(), self.old_bytes)
        self.assertFalse(os.path.exists(self.path() + ".tmp"))
        self.assertIn("SUMMARY laevitas daily: basis_btc to 2026-12-16", out)
        # the request is fetch_window.py's: series, 90-day tenor, daily samples, full ISO bounds
        asked = vendor.asked[0]
        self.assertEqual((asked["series"], asked["currency"], asked["days"], asked["resolution"]),
                         ("futures_annualized_basis", "BTC", "90", "1d"))
        self.assertEqual((asked["start"], asked["end"]), ("2026-10-21T00:00:00Z", "2026-12-16T00:00:00Z"))

    def test_a_tenor_page_writes_nothing_and_exits_3(self):
        code, out, seen = self.run_main(Vendor(lambda series, day: _tenors(day)))
        self.assertEqual(code, 3)
        self.assertFalse(os.path.exists(self.path()))
        self.assertIn("basis_btc: keys are not venue names", out)
        self.assertIn("nothing written", out)
        self.assertIn("refused", seen["payload"]["daily"]["basis_btc"])

    def test_an_overlap_mismatch_writes_nothing_and_exits_3(self):
        code, out, _ = self.run_main(Vendor(lambda series, day: _venues(day, shift=0.5)))
        self.assertEqual(code, 3)
        self.assertFalse(os.path.exists(self.path()))
        self.assertIn("basis_btc: 0 of 15 overlap days agree with the saved rows, 80% needed, nothing written", out)

    def test_a_revision_inside_the_tolerance_passes_and_eighty_percent_is_enough(self):
        overlap = _span("2026-10-21", "2026-11-04")

        def rows(bad):
            def serve(series, day):
                if day in overlap[:bad]:
                    return _venues(day, shift=0.05)  # 0.05 on values of 9 to 11: outside both tolerances
                return _venues(day, shift=0.00004)  # inside the absolute tolerance
            return serve

        got = refresh.produce(self.TODAY, Vendor(rows(4)))["basis_btc"]
        self.assertIn("11 of 15 overlap days agree", got["refused"])
        self.assertFalse(os.path.exists(self.path()))
        got = refresh.produce(self.TODAY, Vendor(rows(3)))["basis_btc"]
        self.assertEqual((got["overlap"], got["agree"]), (15, 12))
        self.assertTrue(os.path.exists(self.path()))

    def test_a_day_with_no_number_is_a_gap_not_a_refusal(self):
        def serve(series, day):
            if day == "2026-11-22":
                return {"date": _ms(day), "BINANCE": None, "OKX": None}
            return _venues(day)

        got = refresh.produce(self.TODAY, Vendor(serve))["basis_btc"]
        self.assertEqual(got["last"], "2026-12-16")
        with open(self.path()) as fh:
            days = [refresh._day(r["date"]) for r in json.load(fh)]
        self.assertNotIn("2026-11-22", days)
        self.assertIn("2026-11-21", days)

    def test_too_few_overlap_days_is_refused(self):
        # the vendor serves nothing before 11-01: four overlap days are not enough to trust the page
        vendor = Vendor(lambda series, day: _venues(day) if day >= "2026-11-01" else None)
        got = refresh.produce(self.TODAY, vendor)["basis_btc"]
        self.assertEqual(got["refused"], "4 days overlap the saved rows, 5 needed")
        self.assertFalse(os.path.exists(self.path()))

    def test_the_window_counts_from_the_last_venue_row_and_spans_at_most_60_days(self):
        vendor = Vendor(lambda series, day: _venues(day))
        got = refresh.produce("2027-03-01", vendor)["basis_btc"]
        # 14 days before 11-04, not before the last tenor row (11-28); 60 days, not to yesterday
        self.assertEqual(got["window"], ["2026-10-21", "2026-12-19"])
        self.assertEqual(len(_span(*got["window"])), 60)
        # the next run starts 14 days before what this one wrote, so the gap closes over a few runs
        got = refresh.produce("2027-03-01", vendor)["basis_btc"]
        self.assertEqual(got["window"], ["2026-12-05", "2027-02-02"])
        self.assertEqual(got["overlap"], 15)
        self.assertEqual(refresh.daily_window("2026-12-16", "2026-12-18"), ("2026-12-02", "2026-12-17"))

    def test_a_current_series_makes_no_request(self):
        vendor = Vendor(lambda series, day: _venues(day))
        refresh.produce(self.TODAY, vendor)
        asked = len(vendor.asked)
        got = refresh.produce(self.TODAY, vendor)["basis_btc"]
        self.assertEqual(got, {"saved_last": "2026-12-16", "current": True})
        self.assertEqual(len(vendor.asked), asked)

    def test_the_next_run_merges_by_day_into_the_v_file(self):
        vendor = Vendor(lambda series, day: _venues(day))
        refresh.produce(self.TODAY, vendor)
        refresh.produce("2026-12-19", vendor)
        with open(self.path()) as fh:
            days = [refresh._day(r["date"]) for r in json.load(fh)]
        self.assertEqual(days, _span("2026-10-21", "2026-12-18"))
        self.assertEqual(vendor.asked[-1]["start"], "2026-12-02T00:00:00Z")

    def test_rv_asks_for_daily_rows(self):
        with open(os.path.join(self.tmp.name, "rv_btc_ai1.json"), "w") as fh:
            json.dump([{"date": _ms(day), "7": 40.0, "30": 45.0, "365": 50.0}
                       for day in _span("2026-10-01", "2026-11-28")], fh)
        vendor = Vendor(lambda series, day: {"date": _ms(day), "7": 40.0, "30": 45.0, "365": 50.0}, wrap=False)
        with mock.patch.object(refresh, "DAILY", (RV_BTC,)):
            got = refresh.produce(self.TODAY, vendor)["rv_btc"]
        self.assertEqual(vendor.asked[0]["resolution"], "1d")  # the route's default is 1h
        self.assertEqual(vendor.asked[0]["series"], "realized_volatility")
        self.assertNotIn("days", vendor.asked[0])
        self.assertEqual((got["window"], got["last"]), (["2026-11-14", "2026-12-16"], "2026-12-16"))
        self.assertTrue(os.path.exists(self.path("rv_btc")))

    def test_an_hourly_sample_is_refused(self):
        with open(os.path.join(self.tmp.name, "oiw_funding_btc_ai1.json"), "w") as fh:
            json.dump([{"date": _ms(day), "funding": 0.01, "funding_c": 0.01, "funding_u": 0.01}
                       for day in _span("2026-10-01", "2026-11-28")], fh)
        vendor = Vendor(lambda series, day: {"date": _ms(day) + 3_600_000, "funding": 0.01, "funding_c": 0.01,
                                             "funding_u": 0.01})
        with mock.patch.object(refresh, "DAILY", (OIW_BTC,)):
            got = refresh.produce(self.TODAY, vendor)["oiw_funding_btc"]
        self.assertIn("not a millisecond stamp at 00:00 UTC", got["refused"])
        self.assertFalse(os.path.exists(self.path("oiw_funding_btc")))

    def test_a_failed_request_is_exit_1_and_the_other_series_go_on(self):
        with open(os.path.join(self.tmp.name, "rv_btc_ai1.json"), "w") as fh:
            json.dump([{"date": _ms(day), "7": 40.0} for day in _span("2026-10-01", "2026-11-28")], fh)

        def serve(series, day):
            if series == "futures_annualized_basis":
                raise OSError("HTTP Error 502: Bad Gateway")
            return {"date": _ms(day), "7": 40.0}

        with mock.patch.object(refresh, "DAILY", (BASIS_BTC, RV_BTC)):
            code, out, _ = self.run_main(Vendor(serve))
        self.assertEqual(code, 1)  # recover retries a failed request once; a refused page it does not
        self.assertIn("basis_btc: request failed, OSError: HTTP Error 502: Bad Gateway, nothing written", out)
        self.assertFalse(os.path.exists(self.path()))
        self.assertTrue(os.path.exists(self.path("rv_btc")))


if __name__ == "__main__":
    unittest.main()
