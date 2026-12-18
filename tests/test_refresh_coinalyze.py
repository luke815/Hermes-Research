"""The 2026-12-10 Coinalyze refresh: chunked by symbol, paced by symbol cost, honest exit code.

1. Coinalyze counts each symbol in a request as one call against 40 a minute per key, and the funding and OI files
   hold about 151 series, so the one-request-per-endpoint refresh could never pass funding. Requests now carry at most
   10 symbols, BTC and ETH of every endpoint first, each series from its own last bar; dead series are skipped.
2. rate_budget keeps a cross-process bucket weighted by symbols (36 a minute) and a box-wide cooldown after a 429,
   under new keys only, so daemons still running the old module are not disturbed.
3. A 429 that outlasts the deadline, a request that fails twice, or a busy lock exits 75; the files keep every chunk
   already saved; the SUMMARY line and ops/coinalyze_status.json follow contract C1.
4. (2026-12-18) Coinalyze answers 404 for a whole request that holds one symbol it no longer serves (HK0700USDT_PERP.A),
   which sank the good symbols of its chunk. Such a chunk is now split and each symbol asked for alone; one symbol
   alone answered 400, 404 or 422 is rejected, not retried. The status file remembers it ("rejected_once"), and the
   next run asks for it alone; rejected again, it is listed as "rejected" and no longer holds the run at behind, when
   other series of its file have yesterday. A split that gets nothing back counts toward the three-in-a-row stop; a
   lone rejected request does not.
No network: a fake vendor, a fake clock, temp directories.
"""

import calendar
import contextlib
import email.message
import email.utils
import fcntl
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import rate_budget  # noqa: E402
import refresh_coinalyze as rc  # noqa: E402

DAY = 86400
T0 = calendar.timegm((2026, 12, 10, 5, 30, 0))
END = T0 - T0 % DAY - DAY  # yesterday, 2026-12-09 00:00 UTC
KEY = "test-key-not-real"
ORDER = list(rc.ENDPOINTS.values())
BTC, ETH = "BTCUSDT_PERP.A", "ETHUSDT_PERP.A"
GATE = {BTC, ETH}
BIG = ("funding-rate-history", "open-interest-history")  # the files that hold many series on the box


class Clock:
    def __init__(self, t):
        self.t = float(t)
        self.on_sleep = None

    def time(self):
        return self.t

    def sleep(self, seconds):
        assert seconds >= 0
        self.t += seconds
        if self.on_sleep:
            hook, self.on_sleep = self.on_sleep, None
            hook()


def http_error(code, retry_after=None):
    hdrs = email.message.Message()
    if retry_after is not None:
        hdrs["Retry-After"] = retry_after
    return urllib.error.HTTPError("https://api.coinalyze.net/v1/x", code, "vendor said no", hdrs, None)


class Vendor:
    """Answers every symbol with a bar per day from one day before `from` (already held) to today (in progress).

    `reject` maps symbols to the 4xx the vendor answers for them (a set means 404), on the endpoints in `on` (every
    endpoint when None): a request that holds one is answered that code as a whole, as Coinalyze answered for
    HK0700USDT_PERP.A on 2026-12-18. A symbol in `served_alone` is rejected only in a request with others; asked for
    alone it is served (a transient whole-request 404).
    """

    def __init__(self, clock, fail=None, reject=None, on=None, served_alone=()):
        self.clock, self.fail, self.calls = clock, fail, []
        self.reject = dict(reject) if isinstance(reject, dict) else dict.fromkeys(reject or (), 404)
        self.on, self.served_alone = on, set(served_alone)

    def __call__(self, endpoint, params):
        symbols = params["symbols"].split(",")
        self.calls.append({"t": self.clock.t, "endpoint": endpoint, "symbols": symbols,
                           "from": params["from"], "to": params["to"]})
        self.clock.t += 0.5
        err = self.fail(endpoint, symbols, len(self.calls)) if self.fail else None
        if err is None and (self.on is None or endpoint in self.on):
            bad = [s for s in symbols if s in self.reject and not (len(symbols) == 1 and s in self.served_alone)]
            if bad:
                err = http_error(self.reject[bad[0]])
        if err is not None:
            raise err
        return [{"symbol": s, "history": [{"t": t, "c": 2.0} for t in range(params["from"] - DAY, params["to"] + 2 * DAY, DAY)]}
                for s in symbols]


def bars(last, n=3):
    return [{"t": last - k * DAY, "c": 1.0} for k in reversed(range(n))]


def write_files(raw, last=END - DAY):
    """Alts first in file order, so BTC and ETH going first is the refresh's doing. The big files carry a dead and an
    empty series, BTC funding lags two days and one OI alt lags four."""
    for filename, endpoint in rc.ENDPOINTS.items():
        n = 28 if endpoint in BIG else 18
        tokens = {f"A{i:02d}": f"A{i:02d}USDT_PERP.A" for i in range(n)}
        if endpoint in BIG:
            tokens.update({"D00": "D00USDT_PERP.A", "E00": "E00USDT_PERP.A"})
        tokens.update({"BTC": BTC, "ETH": ETH})
        data = []
        for token, symbol in tokens.items():
            own = last
            if token == "D00":
                own = last - 45 * DAY
            if token == "BTC" and endpoint == "funding-rate-history" and last < END:
                own = last - DAY
            if token == "A05" and endpoint == "open-interest-history" and last < END:
                own = last - 3 * DAY
            data.append({"symbol": symbol, "history": [] if token == "E00" else bars(own)})
        (raw / filename).write_text(json.dumps({"symbols": tokens, "data": data}))


def read(raw, endpoint):
    filename = next(f for f, e in rc.ENDPOINTS.items() if e == endpoint)
    return json.loads((raw / filename).read_text())


def lasts(raw, endpoint):
    return {s["symbol"]: (s["history"][-1]["t"] if s["history"] else None) for s in read(raw, endpoint)["data"]}


def add_series(raw, endpoint, last, *symbols):
    """Append series to an endpoint file, each with three bars through `last`."""
    filename = next(f for f, e in rc.ENDPOINTS.items() if e == endpoint)
    payload = read(raw, endpoint)
    for symbol in symbols:
        payload["symbols"][symbol.split("USDT")[0]] = symbol
        payload["data"].append({"symbol": symbol, "history": bars(last)})
    (raw / filename).write_text(json.dumps(payload))


def within_the_cap(test, calls):
    for c in calls:
        used = sum(len(o["symbols"]) for o in calls if c["t"] - 60 < o["t"] <= c["t"])
        test.assertLessEqual(used, rate_budget.COINALYZE_PER_MINUTE,
                             f"{used} symbol-calls in the minute to {c['t']}")


def summary_line(status, behind, calls):
    return (f"SUMMARY coinalyze status={status} behind={json.dumps(behind, separators=(',', ':'))} "
            f"requests={len(calls)} symbol_calls={sum(len(c['symbols']) for c in calls)}")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.raw = d / "raw"
        self.raw.mkdir()
        (d / ".env").write_text(f"COINALYZE_API_KEY={KEY}\n")
        state = str(d / "rate_bucket.json")
        self.patches = [mock.patch.object(rc, "RAW", self.raw),
                        mock.patch.object(rc, "ENV", d / ".env"),
                        mock.patch.object(rc, "STATUS", d / "ops" / "coinalyze_status.json"),
                        mock.patch.object(rc, "LOCK", d / "ops" / "locks" / "refresh_coinalyze.lock"),
                        mock.patch.object(rc, "LOG_429", d / "ops" / "logs" / "coinalyze_429.log"),
                        mock.patch.object(rate_budget, "STATE", state),
                        mock.patch.object(rate_budget, "LOCK", state + ".lock")]
        for p in self.patches:
            p.start()
        self.clock = Clock(T0)
        write_files(self.raw)

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def run_main(self, vendor, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = rc.main(list(argv), fetch=vendor, clock=self.clock.time, sleep=self.clock.sleep)
        return code, out.getvalue().splitlines()

    def status(self):
        return json.loads(rc.STATUS.read_text())


class Order(Base):
    def test_btc_and_eth_of_every_endpoint_go_first(self):
        vendor = Vendor(self.clock)
        code, _ = self.run_main(vendor)
        self.assertEqual(code, 0)
        gate = [c for c in vendor.calls if set(c["symbols"]) <= GATE]
        self.assertEqual(vendor.calls[:len(gate)], gate)
        # BTC funding lags a day more than ETH, so funding's gate is two requests
        self.assertEqual([c["endpoint"] for c in gate], [ORDER[0], ORDER[1], ORDER[1], ORDER[2], ORDER[3], ORDER[4]])
        rest = vendor.calls[len(gate):]
        self.assertTrue(rest)
        self.assertFalse(any(GATE & set(c["symbols"]) for c in rest))
        self.assertEqual([ORDER.index(c["endpoint"]) for c in rest], sorted(ORDER.index(c["endpoint"]) for c in rest))

    def test_each_symbol_starts_from_its_own_last_bar(self):
        vendor = Vendor(self.clock)
        self.run_main(vendor)
        funding_btc = [c for c in vendor.calls if c["endpoint"] == "funding-rate-history" and BTC in c["symbols"]]
        self.assertEqual([(c["symbols"], c["from"], c["to"]) for c in funding_btc], [([BTC], END - DAY, END)])
        lagging = [c for c in vendor.calls if "A05USDT_PERP.A" in c["symbols"] and c["endpoint"] == "open-interest-history"]
        self.assertEqual([(c["symbols"], c["from"]) for c in lagging], [(["A05USDT_PERP.A"], END - 3 * DAY)])
        for endpoint in ORDER:
            for series in read(self.raw, endpoint)["data"]:
                ts = [b["t"] for b in series["history"]]
                self.assertEqual(len(ts), len(set(ts)), f"{endpoint} {series['symbol']} duplicated a bar")
                self.assertEqual(ts, sorted(ts))
                self.assertFalse([t for t in ts if t > END], "an in-progress bar for today was saved")
        self.assertEqual(lasts(self.raw, "funding-rate-history")[BTC], END)
        self.assertEqual(lasts(self.raw, "open-interest-history")["A05USDT_PERP.A"], END)

    def test_dead_and_empty_series_are_skipped_and_counted(self):
        vendor = Vendor(self.clock)
        code, _ = self.run_main(vendor)
        self.assertEqual(code, 0)
        asked = {s for c in vendor.calls for s in c["symbols"]}
        self.assertNotIn("D00USDT_PERP.A", asked)
        self.assertNotIn("E00USDT_PERP.A", asked)
        funding = lasts(self.raw, "funding-rate-history")
        self.assertEqual(funding["D00USDT_PERP.A"], END - DAY - 45 * DAY)
        self.assertIsNone(funding["E00USDT_PERP.A"])
        self.assertEqual(self.status()["endpoints"]["funding-rate-history"], {"last_day": "2026-12-09", "live": 30, "dead": 2, "series": 32})
        self.assertEqual(self.status()["endpoints"]["ohlcv-history"], {"last_day": "2026-12-09", "live": 20, "dead": 0, "series": 20})

    def test_symbol_cost_never_exceeds_the_cap_in_any_minute(self):
        vendor = Vendor(self.clock)
        code, _ = self.run_main(vendor)
        self.assertEqual(code, 0)
        self.assertLessEqual(max(len(c["symbols"]) for c in vendor.calls), rc.CHUNK)
        total = sum(len(c["symbols"]) for c in vendor.calls)
        self.assertGreater(total, 2 * rate_budget.COINALYZE_PER_MINUTE)  # the cap had to bind
        for c in vendor.calls:
            used = sum(len(o["symbols"]) for o in vendor.calls if c["t"] - 60 < o["t"] <= c["t"])
            self.assertLessEqual(used, rate_budget.COINALYZE_PER_MINUTE, f"{used} symbol-calls in the minute to {c['t']}")
        self.assertGreater(self.clock.t - T0, 120)

    def test_a_bar_the_vendor_did_not_send_stays_a_named_gap(self):
        vendor = Vendor(self.clock)
        answer = vendor.__call__

        def omit(endpoint, params):
            rows = answer(endpoint, params)
            if endpoint == "funding-rate-history":
                rows = [r for r in rows if r["symbol"] != "A03USDT_PERP.A"]
            return rows
        code, lines = self.run_main(omit)
        # the other series have 2026-12-09, so the vendor published the day and stopped serving A03: a named gap,
        # reported as unserved, that does not hold the run at behind (it would age into the dead set in 30 days)
        self.assertEqual(code, 0)
        self.assertTrue([ln for ln in lines if ln.startswith("funding-rate-history:")
                         and ln.endswith("no bar through 2026-12-09 for A03USDT_PERP.A")])
        self.assertEqual(lasts(self.raw, "funding-rate-history")["A03USDT_PERP.A"], END - DAY)
        self.assertEqual(self.status()["behind"], {})
        self.assertEqual(self.status()["endpoints"]["funding-rate-history"]["unserved"], ["A03USDT_PERP.A"])

    def test_btc_without_a_bar_stays_behind(self):
        vendor = Vendor(self.clock)
        answer = vendor.__call__

        def omit(endpoint, params):
            rows = answer(endpoint, params)
            if endpoint == "funding-rate-history":
                rows = [r for r in rows if r["symbol"] not in GATE]
            return rows
        code, _ = self.run_main(omit)
        self.assertEqual(code, 75)  # the panel cannot advance without BTC funding, so it is never 'unserved'
        self.assertEqual(list(self.status()["behind"]), ["funding-rate-history"])
        self.assertNotIn("unserved", self.status()["endpoints"]["funding-rate-history"])

    def test_a_day_nobody_has_is_behind_not_unserved(self):
        vendor = Vendor(self.clock)
        answer = vendor.__call__

        def unpublished(endpoint, params):
            rows = answer(endpoint, params)
            if endpoint == "funding-rate-history":
                rows = [dict(r, history=[]) for r in rows]
            return rows
        code, _ = self.run_main(unpublished)
        self.assertEqual(code, 75)
        self.assertNotIn("unserved", self.status()["endpoints"]["funding-rate-history"])

    def test_a_failed_save_reports_what_the_disk_holds(self):
        write_files(self.raw, last=END)
        payload = read(self.raw, "ohlcv-history")
        for series in payload["data"]:
            if series["symbol"] in GATE:
                series["history"] = bars(END - DAY)
        (self.raw / "coinalyze_ohlcv-history.json").write_text(json.dumps(payload))
        real = rc.write_atomic

        def full_disk(path, text):
            if path.name == "coinalyze_ohlcv-history.json":
                raise OSError(28, "No space left on device")
            real(path, text)
        with mock.patch.object(rc, "write_atomic", full_disk):
            with self.assertRaises(OSError):
                self.run_main(Vendor(self.clock))
        self.assertEqual(self.status()["behind"], {"ohlcv-history": "2026-12-08"})
        self.assertEqual(lasts(self.raw, "ohlcv-history")[BTC], END - DAY)

    def test_an_unreadable_file_is_left_alone_and_the_others_are_refreshed(self):
        """A truncated file (the 2026-11-29 full disk) used to stop every endpoint before a request, with no SUMMARY."""
        bad = self.raw / "coinalyze_liquidation-history.json"
        bad.write_text(bad.read_text()[:500])
        before = bad.read_bytes()
        (self.raw / "coinalyze_long-short-ratio-history.json").write_text(json.dumps({"symbols": {}, "data": {}}))
        vendor = Vendor(self.clock)
        code, lines = self.run_main(vendor)
        self.assertEqual(code, 1)
        self.assertEqual(bad.read_bytes(), before)
        self.assertEqual({c["endpoint"] for c in vendor.calls}, set(ORDER[:3]))
        for endpoint in ORDER[:3]:
            self.assertEqual(lasts(self.raw, endpoint)[BTC], END, endpoint)
        self.assertTrue([ln for ln in lines if ln.startswith("liquidation-history: cannot read")])
        self.assertEqual(lines[-1], 'SUMMARY coinalyze status=behind behind={"liquidation-history":null,'
                                    f'"long-short-ratio-history":null}} requests={len(vendor.calls)} '
                                    f'symbol_calls={sum(len(c["symbols"]) for c in vendor.calls)}')
        status = self.status()
        self.assertEqual(status["endpoints"]["liquidation-history"],
                         {"last_day": None, "live": None, "dead": None, "series": None})
        self.assertEqual(status["endpoints"]["ohlcv-history"]["last_day"], "2026-12-09")

    def test_each_request_line_keeps_the_old_prefix_box_greps_parse(self):
        # box_report.py's REQUESTED, and the diagnosis's grep '[a-z-]*-history: [0-9]* -> [0-9]* ([0-9]* symbols)'
        requested = re.compile(r"([a-z-]+-history): (\d+) -> (\d+) \((\d+) symbols\)")
        vendor = Vendor(self.clock)
        _, lines = self.run_main(vendor)
        got = [m.groups() for m in map(requested.match, lines) if m]
        self.assertEqual(got, [(c["endpoint"], str(c["from"]), str(c["to"]), str(len(c["symbols"])))
                               for c in vendor.calls])

    def test_nothing_behind_sends_nothing_and_needs_no_key(self):
        write_files(self.raw, last=END)
        rc.ENV.unlink()
        vendor = Vendor(self.clock)
        code, lines = self.run_main(vendor)
        self.assertEqual((code, vendor.calls), (0, []))
        self.assertEqual(lines[-1], "SUMMARY coinalyze status=current behind={} requests=0 symbol_calls=0")


class Throttled(Base):
    def test_persistent_429_exits_75_inside_the_deadline_and_keeps_saved_chunks(self):
        def fail(endpoint, symbols, n):
            if endpoint == "funding-rate-history" and not GATE & set(symbols):
                return http_error(429, "60")
        vendor = Vendor(self.clock, fail)
        code, lines = self.run_main(vendor, "--deadline", "780")
        self.assertEqual(code, 75)
        self.assertLessEqual(self.clock.t, T0 + 780)
        stuck = [c for c in vendor.calls if c["endpoint"] == "funding-rate-history" and not GATE & set(c["symbols"])]
        self.assertGreaterEqual(len(stuck), 3)
        gaps = [b["t"] - a["t"] for a, b in zip(stuck, stuck[1:])]
        self.assertEqual(gaps, sorted(gaps))  # backoff grows
        self.assertGreaterEqual(gaps[0], 61)
        self.assertEqual(len({tuple(c["symbols"]) for c in stuck}), 1)  # the same chunk, retried
        # every chunk before the wall is on disk; nothing after it was asked
        self.assertEqual(set(lasts(self.raw, "ohlcv-history").values()), {END})
        for endpoint in ORDER[1:]:
            got = lasts(self.raw, endpoint)
            self.assertEqual((got[BTC], got[ETH]), (END, END), endpoint)
            self.assertEqual(got["A00USDT_PERP.A"], END - DAY, endpoint)
        self.assertFalse([c for c in vendor.calls if ORDER.index(c["endpoint"]) > 1 and not GATE & set(c["symbols"])])
        status = self.status()
        self.assertEqual(status["status"], "behind")
        # OI's lagging alt was never reached, so OI is complete only through its last bar
        self.assertEqual(status["behind"], {"funding-rate-history": "2026-12-08", "open-interest-history": "2026-12-05",
                                            "liquidation-history": "2026-12-08", "long-short-ratio-history": "2026-12-08"})
        self.assertIsInstance(status["retry_after_epoch"], int)
        self.assertGreater(status["retry_after_epoch"], self.clock.t)
        self.assertTrue(any(ln.startswith("stopped:") for ln in lines))
        self.assertEqual(lines[-1], 'SUMMARY coinalyze status=behind behind={"funding-rate-history":"2026-12-08",'
                                    '"open-interest-history":"2026-12-05","liquidation-history":"2026-12-08",'
                                    f'"long-short-ratio-history":"2026-12-08"}} requests={len(vendor.calls)} '
                                    f'symbol_calls={sum(len(c["symbols"]) for c in vendor.calls)}')
        self.assertIn("box used", rc.LOG_429.read_text())

    def test_transient_429_waits_out_the_cooldown_and_completes(self):
        date_header = email.utils.formatdate(T0 + 120, usegmt=True)

        def fail(endpoint, symbols, n):
            if endpoint == "funding-rate-history":
                tries = [c for c in vendor.calls if c["endpoint"] == "funding-rate-history"]
                if len(tries) == 1:
                    return http_error(429, "60")
                if len(tries) == 2:
                    return http_error(429, date_header)  # the HTTP-date form float() used to choke on
        vendor = Vendor(self.clock, fail)
        code, lines = self.run_main(vendor)
        self.assertEqual(code, 0, lines[-5:])
        funding = [c for c in vendor.calls if c["endpoint"] == "funding-rate-history"]
        self.assertEqual(funding[0]["symbols"], funding[1]["symbols"])
        self.assertGreaterEqual(funding[1]["t"] - funding[0]["t"], 61)
        self.assertGreaterEqual(funding[2]["t"] - funding[1]["t"], 61)
        for endpoint in ORDER:
            self.assertEqual({t for s, t in lasts(self.raw, endpoint).items() if not s.startswith(("D00", "E00"))}, {END})
        status = self.status()
        self.assertEqual((status["status"], status["behind"], status["retry_after_epoch"]), ("current", {}, None))

    def test_another_http_error_is_retried_once_then_reported_behind(self):
        def fail(endpoint, symbols, n):
            if endpoint == "long-short-ratio-history" and not GATE & set(symbols):
                return http_error(500)
        vendor = Vendor(self.clock, fail)
        code, lines = self.run_main(vendor)
        self.assertEqual(code, 75)
        lsr = [c for c in vendor.calls if c["endpoint"] == "long-short-ratio-history" and not GATE & set(c["symbols"])]
        # each failing chunk is sent twice, then skipped; the next chunk is still tried
        self.assertEqual(len(lsr) % 2, 0)
        self.assertGreaterEqual(len(lsr), 2)
        for first, again in zip(lsr[::2], lsr[1::2]):
            self.assertEqual(first["symbols"], again["symbols"])
        self.assertEqual(self.status()["behind"], {"long-short-ratio-history": "2026-12-08"})
        self.assertTrue(lines[-1].startswith('SUMMARY coinalyze status=behind behind={"long-short-ratio-history":"2026-12-08"}'))

    def test_a_copy_started_during_the_backoff_waits_it_out(self):
        """The box-wide cooldown carries the escalated backoff, not only Retry-After + 1: the scheduler running on the
        box until its restart re-fires the refresh every minute of hour 05 on a non-zero exit."""
        def fail(endpoint, symbols, n):
            if endpoint == "funding-rate-history" and not GATE & set(symbols):
                return http_error(429, "60")
        first = Vendor(self.clock, fail)
        code, _ = self.run_main(first, "--deadline", "780")
        self.assertEqual(code, 75)
        stuck = [c["t"] for c in first.calls if c["endpoint"] == "funding-rate-history" and not GATE & set(c["symbols"])]
        held = self.status()["retry_after_epoch"]
        self.assertGreater(held - stuck[-1], 2 * 61)  # the next step of the backoff, not just Retry-After + 1
        # a copy re-fired a minute later whose deadline ends inside that wait sends nothing
        self.clock.t += 60
        again = Vendor(self.clock, fail)
        code, lines = self.run_main(again, "--deadline", "60")
        self.assertEqual((code, again.calls), (75, []))
        self.assertIn("requests=0 symbol_calls=0", lines[-1])
        # one with time to spare waits for the end of the backoff before its first request
        later = Vendor(self.clock, fail)
        self.run_main(later, "--deadline", "780")
        self.assertGreaterEqual(later.calls[0]["t"], held - 1)

    def test_a_cooldown_left_by_another_process_holds_the_first_request(self):
        rate_budget.coinalyze_cooldown(100, now=T0)
        vendor = Vendor(self.clock)
        code, _ = self.run_main(vendor)
        self.assertEqual(code, 0)
        self.assertGreaterEqual(vendor.calls[0]["t"], T0 + 100)

    def test_a_cooldown_past_the_deadline_sends_nothing(self):
        rate_budget.coinalyze_cooldown(900, now=T0)
        vendor = Vendor(self.clock)
        code, lines = self.run_main(vendor, "--deadline", "780")
        self.assertEqual((code, vendor.calls), (75, []))
        self.assertEqual(self.status()["retry_after_epoch"], T0 + 900)
        self.assertIn("requests=0 symbol_calls=0", lines[-1])


class Rejected(Base):
    """2026-12-18 on the box: Coinalyze answered 404 for HK0700USDT_PERP.A, LYNUSDT_PERP.A and COPPERUSDT_PERP.A
    (Binance TradFi and new perps). A chunk that failed twice was skipped with its symbols still live, so they held
    funding, OI and liquidations at behind, the run exited 75, and the hourly job kept starting catch-ups.

    A rejection counts only when two runs in a row get it: a minute of 404s from an outage would otherwise excuse every
    alt asked for alone in that minute. The first run records it under "rejected_once" and stays behind; the hourly
    catch-up asks for it alone and, answered the same, excuses it."""

    BOX = ("HK0700USDT_PERP.A", "LYNUSDT_PERP.A", "COPPERUSDT_PERP.A")
    REQUESTED = re.compile(r"([a-z-]+-history): (\d+) -> (\d+) \((\d+) symbols\)")
    FIRST = "the first time, so still counted behind until the next run gets the same answer"

    def catch_up(self, vendor, *argv):
        """The hourly job's catch-up an hour later, the same day: the status file has said behind for 30 minutes."""
        self.clock.t += 3600
        return self.run_main(vendor, *argv)

    def rows(self):
        return self.status()["endpoints"]

    def test_one_bad_symbol_does_not_sink_the_other_nine_of_its_chunk(self):
        bad = "A03USDT_PERP.A"
        vendor = Vendor(self.clock, reject={bad}, on={"open-interest-history"})
        code, lines = self.run_main(vendor)
        oi = [c["symbols"] for c in vendor.calls if c["endpoint"] == "open-interest-history"]
        chunk = next(c for c in oi if bad in c)
        self.assertEqual(len(chunk), rc.CHUNK)
        # the chunk and its one retry, then each of its ten alone in the chunk's order: the bad one once, no retry
        i = oi.index(chunk)
        self.assertEqual(oi[i:i + 2 + rc.CHUNK], [chunk, chunk] + [[s] for s in chunk])
        self.assertEqual(oi.count([bad]), 1)
        got = lasts(self.raw, "open-interest-history")
        self.assertEqual({s: got[s] for s in chunk}, {s: END - DAY if s == bad else END for s in chunk})
        # the first time: recorded, and still behind
        self.assertEqual(code, 75, lines[-5:])
        self.assertEqual(self.status()["behind"], {"open-interest-history": "2026-12-08"})
        self.assertEqual(self.rows()["open-interest-history"]["rejected_once"], [{"symbol": bad, "http": 404}])
        self.assertNotIn("rejected", self.rows()["open-interest-history"])
        self.assertIn(f"open-interest-history: the vendor answers 404 for A03USDT_PERP.A (other series have 2026-12-09); "
                      f"{self.FIRST}", lines)
        within_the_cap(self, vendor.calls)
        self.assertEqual(lines[-1], summary_line("behind", self.status()["behind"], vendor.calls))
        # the catch-up asks for it alone, once; the same answer excuses it
        again = Vendor(self.clock, reject={bad}, on={"open-interest-history"})
        code, lines = self.catch_up(again)
        self.assertEqual(code, 0, lines[-5:])
        self.assertEqual([(c["endpoint"], c["symbols"]) for c in again.calls], [("open-interest-history", [bad])])
        status = self.status()
        self.assertEqual((status["status"], status["behind"]), ("current", {}))
        self.assertEqual(status["endpoints"]["open-interest-history"],
                         {"last_day": "2026-12-09", "live": 30, "dead": 2, "series": 32,
                          "rejected": [{"symbol": bad, "http": 404}]})
        self.assertIn("open-interest-history: the vendor answers 404 for A03USDT_PERP.A "
                      "(other series have 2026-12-09); not counted behind", lines)
        self.assertEqual(lines[-1], "SUMMARY coinalyze status=current behind={} requests=1 symbol_calls=1")

    def test_the_box_case_costs_one_call_a_run_per_symbol_once_recorded(self):
        """Everything else current, the three a day behind on funding, OI and liquidations; then the next day."""
        write_files(self.raw, last=END)
        hit = ("funding-rate-history", "open-interest-history", "liquidation-history")
        for endpoint in hit:
            add_series(self.raw, endpoint, END - DAY, *self.BOX)
        listed = [{"symbol": s, "http": 404} for s in sorted(self.BOX)]
        named = "COPPERUSDT_PERP.A,HK0700USDT_PERP.A,LYNUSDT_PERP.A"
        vendor = Vendor(self.clock, reject=set(self.BOX), on=set(hit))
        code, lines = self.run_main(vendor)
        self.assertEqual(code, 75, lines[-5:])
        for endpoint in hit:
            asked = [c["symbols"] for c in vendor.calls if c["endpoint"] == endpoint]
            self.assertEqual(asked, [list(self.BOX)] * 2 + [[s] for s in self.BOX], endpoint)
            self.assertEqual(self.rows()[endpoint]["rejected_once"], listed)
            self.assertIn(f"{endpoint}: the vendor answers 404 for {named} (other series have 2026-12-09); {self.FIRST}",
                          lines)
            self.assertEqual({lasts(self.raw, endpoint)[s] for s in self.BOX}, {END - DAY})
        # each single request prints its own '(1 symbols)' line, in the prefix box_report.py and the box greps parse
        got = [m.groups() for m in map(self.REQUESTED.match, lines) if m]
        self.assertEqual(got, [(e, str(END), str(END), n) for e in hit for n in ("3", "1", "1", "1")])
        # three splits that got nothing back in a row; the third was the last request, so nothing went unasked
        self.assertEqual([ln for ln in lines if ln.startswith("stopped:")],
                         ["stopped: the vendor rejected each of the 3 symbols alone; 1 of 3 requests left for the next run"])
        self.assertEqual(lines[-1], 'SUMMARY coinalyze status=behind behind={"funding-rate-history":"2026-12-08",'
                                    '"open-interest-history":"2026-12-08","liquidation-history":"2026-12-08"} '
                                    'requests=15 symbol_calls=27')
        # the catch-up: each alone, once per endpoint, no chunk, no retry, and the run is current
        again = Vendor(self.clock, reject=set(self.BOX), on=set(hit))
        code, lines = self.catch_up(again)
        self.assertEqual(code, 0, lines[-5:])
        self.assertEqual([(c["endpoint"], c["symbols"]) for c in again.calls], [(e, [s]) for e in hit for s in self.BOX])
        for endpoint in hit:
            self.assertEqual(self.rows()[endpoint]["rejected"], listed)
            self.assertNotIn("rejected_once", self.rows()[endpoint])
            self.assertIn(f"{endpoint}: the vendor answers 404 for {named} (other series have 2026-12-09); "
                          "not counted behind", lines)
        self.assertEqual(lines[-1], "SUMMARY coinalyze status=current behind={} requests=9 symbol_calls=9")
        # the next day everyone is a day behind: the others go in chunks, and each of the three costs one call per
        # endpoint, after its endpoint's chunks
        self.clock.t = T0 + DAY
        nxt = Vendor(self.clock, reject=set(self.BOX), on=set(hit))
        code, lines = self.run_main(nxt)
        self.assertEqual(code, 0, lines[-5:])
        for endpoint in hit:
            asked = [c["symbols"] for c in nxt.calls if c["endpoint"] == endpoint]
            self.assertEqual([c for c in asked if set(self.BOX) & set(c)], [[s] for s in self.BOX], endpoint)
            self.assertEqual(asked[-3:], [[s] for s in self.BOX], endpoint)
            self.assertEqual(self.rows()[endpoint]["rejected"], listed)
            self.assertEqual({t for s, t in lasts(self.raw, endpoint).items()
                              if s not in self.BOX and not s.startswith(("D00", "E00"))}, {END + DAY}, endpoint)
        self.assertEqual(self.status()["behind"], {})
        within_the_cap(self, nxt.calls)

    def test_a_minute_of_404s_mid_run_is_behind_and_the_catch_up_refills_it(self):
        """A short outage, a CDN or a maintenance page answering 404 to everything once BTC and ETH are in: the alts
        asked for alone in that minute look rejected, but nobody has rejected them twice."""
        start = {}

        def fail(endpoint, symbols, n):
            if n == 7:
                start["t"] = self.clock.t
            if "t" in start and self.clock.t - start["t"] < 60:
                return http_error(404)
        vendor = Vendor(self.clock, fail)
        code, lines = self.run_main(vendor)
        self.assertEqual(code, 75, lines[-5:])
        missing = sorted(s for s, t in lasts(self.raw, "ohlcv-history").items() if t < END)
        self.assertEqual(len(missing), 10)
        self.assertEqual(self.status()["behind"], {"ohlcv-history": "2026-12-08"})
        self.assertNotIn("rejected", self.rows()["ohlcv-history"])
        self.assertEqual([r["symbol"] for r in self.rows()["ohlcv-history"]["rejected_once"]], missing)
        self.assertEqual(lines[-1], summary_line("behind", {"ohlcv-history": "2026-12-08"}, vendor.calls))
        # the catch-up, the vendor well again: each asked for alone and saved, and nothing is remembered
        again = Vendor(self.clock)
        code, lines = self.catch_up(again)
        self.assertEqual(code, 0, lines[-5:])
        self.assertEqual([c["symbols"] for c in again.calls], [[s] for s in missing])
        self.assertEqual(set(lasts(self.raw, "ohlcv-history").values()), {END})
        for endpoint in ORDER:
            self.assertEqual(set(self.rows()[endpoint]), {"last_day", "live", "dead", "series"}, endpoint)
        self.assertEqual(self.status()["behind"], {})

    def test_an_endpoint_answering_404_to_every_alt_is_behind(self):
        def fail(endpoint, symbols, n):
            if endpoint == "funding-rate-history" and not GATE & set(symbols):
                return http_error(404)
        vendor = Vendor(self.clock, fail)
        code, lines = self.run_main(vendor)
        self.assertEqual(code, 75, lines[-5:])
        funding = lasts(self.raw, "funding-rate-history")
        self.assertEqual((funding[BTC], funding[ETH]), (END, END))
        self.assertEqual({t for s, t in funding.items() if s.startswith("A")}, {END - DAY})
        self.assertEqual(self.status()["behind"]["funding-rate-history"], "2026-12-08")
        self.assertNotIn("rejected", self.rows()["funding-rate-history"])
        # three splits that got nothing back stop the run: the vendor is down for funding, so nothing after it is asked
        self.assertEqual(sum(len(c["symbols"]) > 1 for c in vendor.calls if c["endpoint"] == "funding-rate-history"
                             and not GATE & set(c["symbols"])), 3 * 2)
        self.assertFalse([c for c in vendor.calls if ORDER.index(c["endpoint"]) > 1 and not GATE & set(c["symbols"])])
        stopped = [ln for ln in lines if ln.startswith("stopped:")]
        self.assertEqual(len(stopped), 1)
        self.assertTrue(stopped[0].startswith("stopped: the vendor rejected each of the 8 symbols alone;"), stopped)

    def test_a_vendor_answering_404_to_everything_stops_after_three_empty_splits(self):
        vendor = Vendor(self.clock, lambda endpoint, symbols, n: http_error(404))
        code, lines = self.run_main(vendor, "--deadline", "780")
        self.assertEqual(code, 75)
        both, btc, eth = [BTC, ETH], [BTC], [ETH]
        # ohlcv's BTC and ETH split, funding's ETH and BTC asked alone (they lag apart; a lone rejection counts neither
        # way), then OI's and liquidations' splits: three that got nothing back, and no alt was asked
        self.assertEqual([c["symbols"] for c in vendor.calls],
                         [both, both, btc, eth, eth, btc, both, both, btc, eth, both, both, btc, eth])
        self.assertEqual([ln for ln in lines if ln.startswith("stopped:")],
                         ["stopped: the vendor rejected each of the 2 symbols alone; 15 of 19 requests left for the "
                          "next run"])
        self.assertLess(self.clock.t - T0, 60)
        self.assertEqual(list(self.status()["behind"]), ORDER)
        for endpoint in ORDER:
            self.assertEqual(set(self.rows()[endpoint]), {"last_day", "live", "dead", "series"}, endpoint)

    def test_btc_answered_404_stays_behind_and_is_never_rejected(self):
        vendor = Vendor(self.clock, reject={BTC})
        code, lines = self.run_main(vendor)
        self.assertEqual(code, 75)
        status = self.status()
        self.assertEqual(status["behind"], {"ohlcv-history": "2026-12-08", "funding-rate-history": "2026-12-07",
                                            "open-interest-history": "2026-12-08", "liquidation-history": "2026-12-08",
                                            "long-short-ratio-history": "2026-12-08"})
        for endpoint in ORDER:
            self.assertNotIn("rejected", status["endpoints"][endpoint], endpoint)
            self.assertNotIn("rejected_once", status["endpoints"][endpoint], endpoint)
            got = lasts(self.raw, endpoint)
            # ETH shared BTC's request everywhere but funding, and was saved once asked for alone
            self.assertEqual((got[BTC], got[ETH]), (END - (2 if endpoint == "funding-rate-history" else 1) * DAY, END))
            self.assertEqual([c["symbols"] for c in vendor.calls if c["endpoint"] == endpoint].count([BTC]), 1)
            self.assertEqual(got["A00USDT_PERP.A"], END, endpoint)
        self.assertFalse([ln for ln in lines if "the vendor answers" in ln])
        self.assertEqual(lines[-1], summary_line("behind", status["behind"], vendor.calls))

    def test_btc_in_the_status_file_is_still_asked_first_and_never_excused(self):
        """A status file edited by hand, or by a future bug, cannot excuse BTC: it is never remembered."""
        rc.STATUS.parent.mkdir(parents=True, exist_ok=True)
        rc.STATUS.write_text(json.dumps({"endpoints": {e: {"rejected": [{"symbol": BTC, "http": 404}]} for e in ORDER}}))
        vendor = Vendor(self.clock, reject={BTC})
        code, _ = self.run_main(vendor)
        self.assertEqual(code, 75)
        self.assertEqual(vendor.calls[0]["symbols"], [BTC, ETH])
        self.assertEqual(sorted(self.status()["behind"]), sorted(ORDER))
        for endpoint in ORDER:
            self.assertNotIn("rejected", self.rows()[endpoint], endpoint)

    def test_an_unreadable_status_file_remembers_nothing(self):
        bad = "A03USDT_PERP.A"
        rc.STATUS.parent.mkdir(parents=True, exist_ok=True)
        for text in ("{not json", json.dumps([1]), json.dumps({"endpoints": {
                "open-interest-history": {"rejected": bad, "rejected_once": [1, {"symbol": 3}, None]},
                "ohlcv-history": [bad]}})):
            write_files(self.raw)
            rc.STATUS.write_text(text)
            vendor = Vendor(self.clock, reject={bad}, on={"open-interest-history"})
            code, _ = self.run_main(vendor)
            self.assertEqual(code, 75, text)
            # asked in its chunk, as a symbol never rejected before would be
            self.assertEqual([c["symbols"] for c in vendor.calls if c["endpoint"] == "open-interest-history"
                              and bad in c["symbols"]].count([bad]), 1, text)
            self.assertEqual(sum(c["endpoint"] == "open-interest-history" and bad in c["symbols"]
                                 and len(c["symbols"]) == rc.CHUNK for c in vendor.calls), 2, text)
            self.assertEqual(self.rows()["open-interest-history"]["rejected_once"], [{"symbol": bad, "http": 404}])
            self.clock.t += 3600

    def test_a_404_on_a_day_nobody_has_is_behind_not_rejected(self):
        bad = "A03USDT_PERP.A"
        vendor = Vendor(self.clock, reject={bad}, on={"liquidation-history"})
        answer = vendor.__call__

        def unpublished(endpoint, params):
            rows = answer(endpoint, params)
            if endpoint == "liquidation-history":
                rows = [dict(r, history=[]) for r in rows]
            return rows
        code, lines = self.run_main(unpublished)
        self.assertEqual(code, 75)
        self.assertEqual(self.status()["behind"], {"liquidation-history": "2026-12-08"})
        row = self.status()["endpoints"]["liquidation-history"]
        self.assertNotIn("rejected", row)
        self.assertNotIn("rejected_once", row)
        self.assertNotIn("unserved", row)
        # asked for alone once and answered 404, but nobody has 2026-12-09, so the vendor may simply not have it yet
        self.assertEqual([c["symbols"] for c in vendor.calls].count([bad]), 1)
        self.assertFalse([ln for ln in lines if "the vendor answers" in ln])

    def test_the_deadline_in_the_middle_of_a_split_stops_and_keeps_the_saved_singles(self):
        bad = "A03USDT_PERP.A"

        def fail(endpoint, symbols, n):
            singles = [c for c in vendor.calls if c["endpoint"] == "open-interest-history" and len(c["symbols"]) == 1]
            if len(singles) == 3:
                self.clock.t = max(self.clock.t, T0 + 780)  # the deadline arrives while the third single is answered
        vendor = Vendor(self.clock, fail, reject={bad}, on={"open-interest-history"})
        code, lines = self.run_main(vendor, "--deadline", "780")
        self.assertEqual(code, 75)
        first = ["A00USDT_PERP.A", "A01USDT_PERP.A", "A02USDT_PERP.A"]
        self.assertEqual([c["symbols"] for c in vendor.calls[-3:]], [[s] for s in first])
        got = lasts(self.raw, "open-interest-history")
        self.assertEqual([got[s] for s in first], [END] * 3)
        self.assertEqual({got[s] for s in (bad, "A04USDT_PERP.A", "A10USDT_PERP.A")}, {END - DAY})
        self.assertIn("open-interest-history", self.status()["behind"])
        self.assertNotIn("rejected", self.status()["endpoints"]["open-interest-history"])
        self.assertNotIn("rejected_once", self.status()["endpoints"]["open-interest-history"])
        stopped = [ln for ln in lines if ln.startswith("stopped:")]
        self.assertEqual(len(stopped), 1)
        self.assertTrue(stopped[0].startswith("stopped: deadline (3 of the 10 symbols asked for alone);"), stopped)

    def test_rejected_singles_do_not_trip_the_three_in_a_row_stop(self):
        bad = {"A03USDT_PERP.A", "A13USDT_PERP.A", "A23USDT_PERP.A"}
        listed = [{"symbol": s, "http": 404} for s in sorted(bad)]
        vendor = Vendor(self.clock, reject=bad, on=set(BIG))
        code, lines = self.run_main(vendor)
        self.assertEqual(code, 75, lines[-5:])
        self.assertFalse([ln for ln in lines if ln.startswith("stopped:")])
        # funding's three chunks and then OI's three, each holding one bad symbol: six in a row, each split
        chunks = [(c["endpoint"], c["symbols"]) for c in vendor.calls
                  if c["endpoint"] in BIG and len(c["symbols"]) > 1 and bad & set(c["symbols"])]
        self.assertEqual([e for e, _ in chunks], [BIG[0]] * 6 + [BIG[1]] * 6)
        self.assertEqual(chunks[::2], chunks[1::2])  # each sent twice, then split
        singles = [c["symbols"][0] for c in vendor.calls if c["endpoint"] in BIG and len(c["symbols"]) == 1]
        # funding's 28 alts and OI's 27 asked for alone, and three planned alone: funding's BTC and ETH, OI's A05
        self.assertEqual(len(singles), 28 + 27 + 3)
        for endpoint in BIG:
            got = {s: t for s, t in lasts(self.raw, endpoint).items() if not s.startswith(("D00", "E00"))}
            self.assertEqual({s for s, t in got.items() if t != END}, bad, endpoint)
            self.assertEqual(self.rows()[endpoint]["rejected_once"], listed)
        # every other endpoint is complete; the two hold only for their first-time rejections
        self.assertEqual(self.status()["behind"], {e: "2026-12-08" for e in BIG})
        within_the_cap(self, vendor.calls)
        again = Vendor(self.clock, reject=bad, on=set(BIG))
        code, lines = self.catch_up(again)
        self.assertEqual(code, 0, lines[-5:])
        self.assertEqual([(c["endpoint"], c["symbols"]) for c in again.calls],
                         [(e, [s]) for e in BIG for s in sorted(bad)])
        for endpoint in BIG:
            self.assertEqual(self.rows()[endpoint]["rejected"], listed)
        self.assertEqual(self.status()["behind"], {})

    def test_lone_requests_the_vendor_rejects_never_count_as_an_outage(self):
        """Four bad symbols, each its own request (each lags a different number of days), then a good one."""
        write_files(self.raw, last=END)
        bad = [f"X{k}USDT_PERP.A" for k in range(1, 5)]
        listed = [{"symbol": s, "http": 404} for s in bad]
        for k, symbol in enumerate(bad, 1):
            add_series(self.raw, "open-interest-history", END - k * DAY, symbol)
        add_series(self.raw, "open-interest-history", END - 5 * DAY, "G5USDT_PERP.A")
        vendor = Vendor(self.clock, reject=set(bad))
        code, lines = self.run_main(vendor)
        self.assertEqual(code, 75, lines[-5:])
        self.assertFalse([ln for ln in lines if ln.startswith("stopped:")])
        self.assertEqual([c["symbols"] for c in vendor.calls], [[s] for s in bad] + [["G5USDT_PERP.A"]])
        self.assertEqual(lasts(self.raw, "open-interest-history")["G5USDT_PERP.A"], END)
        self.assertEqual(self.rows()["open-interest-history"]["rejected_once"], listed)
        self.assertEqual(lines[-1], 'SUMMARY coinalyze status=behind behind={"open-interest-history":"2026-12-05"} '
                                    'requests=5 symbol_calls=5')
        again = Vendor(self.clock, reject=set(bad))
        code, lines = self.catch_up(again)
        self.assertEqual(code, 0, lines[-5:])
        self.assertEqual([c["symbols"] for c in again.calls], [[s] for s in bad])
        self.assertEqual(self.rows()["open-interest-history"]["rejected"], listed)
        self.assertEqual(lines[-1], "SUMMARY coinalyze status=current behind={} requests=4 symbol_calls=4")

    def test_a_split_whose_singles_all_fail_otherwise_counts_as_one_failure(self):
        def fail(endpoint, symbols, n):
            if endpoint == "funding-rate-history" and not GATE & set(symbols):
                return http_error(404) if len(symbols) > 1 else http_error(503)
        vendor = Vendor(self.clock, fail)
        code, lines = self.run_main(vendor)
        self.assertEqual(code, 75)
        funding = [c["symbols"] for c in vendor.calls
                   if c["endpoint"] == "funding-rate-history" and not GATE & set(c["symbols"])]
        # three chunks, each sent twice, then each of its symbols twice (a 503 keeps its one retry), and nothing after
        self.assertEqual(sum(len(c) > 1 for c in funding), 3 * 2)
        self.assertEqual(sum(len(c) == 1 for c in funding), 2 * 28)
        self.assertFalse([c for c in vendor.calls if ORDER.index(c["endpoint"]) > 1 and not GATE & set(c["symbols"])])
        stopped = [ln for ln in lines if ln.startswith("stopped:")]
        self.assertEqual(len(stopped), 1)
        self.assertTrue(stopped[0].startswith("stopped: failed twice: HTTP Error 503"), stopped)
        self.assertNotIn("rejected", self.status()["endpoints"]["funding-rate-history"])
        self.assertNotIn("rejected_once", self.status()["endpoints"]["funding-rate-history"])

    def test_a_chunk_404_the_vendor_serves_symbol_by_symbol_is_all_saved(self):
        bad = "A03USDT_PERP.A"
        vendor = Vendor(self.clock, reject={bad}, served_alone={bad})
        code, lines = self.run_main(vendor)
        self.assertEqual(code, 0, lines[-5:])
        status = self.status()
        for endpoint in ORDER:
            got = {s: t for s, t in lasts(self.raw, endpoint).items() if not s.startswith(("D00", "E00"))}
            self.assertEqual(set(got.values()), {END}, endpoint)
            self.assertEqual(set(status["endpoints"][endpoint]), {"last_day", "live", "dead", "series"}, endpoint)
            self.assertEqual([c["symbols"] for c in vendor.calls if c["endpoint"] == endpoint].count([bad]), 1)
        self.assertEqual((status["status"], status["behind"]), ("current", {}))
        self.assertFalse([ln for ln in lines if "the vendor answers" in ln])
        within_the_cap(self, vendor.calls)


class Busy(Base):
    def hold(self):
        """Another copy holding the lock. Returns its release()."""
        rc.LOCK.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(rc.LOCK, os.O_RDWR | os.O_CREAT)
        fcntl.flock(fd, fcntl.LOCK_EX)
        held = [True]

        def release():
            if held[0]:
                held[0] = False
                fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)
        self.addCleanup(release)
        return release

    def test_busy_lock_exits_75_without_a_request(self):
        self.hold()
        vendor = Vendor(self.clock)
        code, lines = self.run_main(vendor)
        self.assertEqual((code, vendor.calls), (75, []))
        self.assertEqual(lines[-1], "SUMMARY coinalyze status=busy behind={} requests=0 symbol_calls=0")
        self.assertFalse(rc.STATUS.exists())  # the running copy's status is not overwritten

    def test_wait_lock_gives_up_after_its_wait(self):
        self.hold()
        vendor = Vendor(self.clock)
        code, lines = self.run_main(vendor, "--wait-lock", "30")
        self.assertEqual((code, vendor.calls), (75, []))
        self.assertGreaterEqual(self.clock.t - T0, 30)
        self.assertLess(self.clock.t - T0, 40)
        self.assertIn("status=busy", lines[-1])

    def test_a_full_disk_only_loses_the_pid_in_the_lock_file(self):
        vendor = Vendor(self.clock)
        with mock.patch.object(rc.os, "write", side_effect=OSError(28, "No space left on device")):
            code, lines = self.run_main(vendor)
        self.assertEqual(code, 0)
        self.assertTrue(lines[-1].startswith("SUMMARY coinalyze status=current"))

    def test_wait_lock_runs_once_the_other_copy_is_done(self):
        self.clock.on_sleep = self.hold()
        vendor = Vendor(self.clock)
        code, _ = self.run_main(vendor, "--wait-lock", "900")
        self.assertEqual(code, 0)
        self.assertTrue(vendor.calls)


class StatusContract(Base):
    SUMMARY = re.compile(r"^SUMMARY coinalyze status=(current|behind|busy) behind=(\{\S*\}) requests=(\d+) symbol_calls=(\d+)$")

    def test_summary_and_status_file_match_c1(self):
        vendor = Vendor(self.clock)
        code, lines = self.run_main(vendor)
        self.assertEqual(code, 0)
        m = self.SUMMARY.match(lines[-1])
        self.assertIsNotNone(m, lines[-1])
        self.assertEqual(m.group(1), "current")
        self.assertEqual(json.loads(m.group(2)), {})
        self.assertEqual(int(m.group(3)), len(vendor.calls))
        self.assertEqual(int(m.group(4)), sum(len(c["symbols"]) for c in vendor.calls))
        status = self.status()
        self.assertEqual(set(status), {"ts", "ts_epoch", "status", "behind", "endpoints", "retry_after_epoch"})
        self.assertRegex(status["ts"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertIsInstance(status["ts_epoch"], int)
        self.assertEqual(status["status"], "current")
        self.assertEqual(list(status["endpoints"]), ORDER)
        for endpoint, row in status["endpoints"].items():
            self.assertEqual(set(row), {"last_day", "live", "dead", "series"})
            self.assertEqual(row["last_day"], "2026-12-09")
        # one line per request says what was asked and what was saved
        asked = [ln for ln in lines if " days, saved " in ln]
        self.assertEqual(len(asked), len(vendor.calls))
        self.assertIn(f"ohlcv-history: {END} -> {END} (2 symbols) 2026-12-09..2026-12-09, 1 days, saved 2 bars: "
                      "BTCUSDT_PERP.A,ETHUSDT_PERP.A", lines)

    def test_rejected_symbols_are_in_the_status_file_and_the_summary_is_unchanged(self):
        reject = {"A03USDT_PERP.A": 404, "A04USDT_PERP.A": 400, "A11USDT_PERP.A": 422}
        listed = [{"symbol": s, "http": reject[s]} for s in sorted(reject)]
        for run, (key, verdict, code_, state) in enumerate((
                ("rejected_once", "the first time, so still counted behind until the next run gets the same answer",
                 75, "behind"),
                ("rejected", "not counted behind", 0, "current"))):
            if run:
                self.clock.t += 3600  # the catch-up
            vendor = Vendor(self.clock, reject=reject, on={"ohlcv-history"})
            code, lines = self.run_main(vendor)
            self.assertEqual(code, code_, lines[-5:])
            m = self.SUMMARY.match(lines[-1])
            self.assertIsNotNone(m, lines[-1])
            self.assertEqual((m.group(1), json.loads(m.group(2))),
                             (state, {"ohlcv-history": "2026-12-08"} if code_ else {}))
            self.assertEqual(int(m.group(3)), len(vendor.calls))
            self.assertEqual(int(m.group(4)), sum(len(c["symbols"]) for c in vendor.calls))
            status = self.status()
            self.assertEqual(set(status), {"ts", "ts_epoch", "status", "behind", "endpoints", "retry_after_epoch"})
            self.assertEqual(status["endpoints"]["ohlcv-history"],
                             {"last_day": "2026-12-08" if code_ else "2026-12-09", "live": 20, "dead": 0, "series": 20,
                              key: listed})
            for endpoint in ORDER[1:]:
                self.assertEqual(set(status["endpoints"][endpoint]), {"last_day", "live", "dead", "series"})
            self.assertIn("ohlcv-history: the vendor answers 400 for A04USDT_PERP.A and 404 for A03USDT_PERP.A and 422 "
                          f"for A11USDT_PERP.A (other series have 2026-12-09); {verdict}", lines)

    def test_status_file_is_written_atomically(self):
        self.run_main(Vendor(self.clock))
        self.assertFalse(list(rc.STATUS.parent.glob("*.tmp")))
        self.assertFalse(list(self.raw.glob("*.tmp")))


class HttpLayer(Base):
    def test_key_travels_in_a_header_never_in_the_url(self):
        seen = []

        class Resp:
            def __init__(self, body):
                self.body = body

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return self.body

        def urlopen(req, timeout=None):
            seen.append(req)
            q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(req.full_url).query))
            rows = [{"symbol": s, "history": [{"t": t, "c": 2.0} for t in range(int(q["from"]), int(q["to"]) + 1, DAY)]}
                    for s in q["symbols"].split(",")]
            return Resp(json.dumps(rows).encode())

        out = io.StringIO()
        with mock.patch("urllib.request.urlopen", urlopen), contextlib.redirect_stdout(out):
            code = rc.main([], clock=self.clock.time, sleep=self.clock.sleep)
        self.assertEqual(code, 0)
        self.assertTrue(seen)
        for req in seen:
            self.assertEqual(urllib.parse.urlparse(req.full_url).hostname, "api.coinalyze.net")
            self.assertNotIn(KEY, req.full_url)
            self.assertEqual(req.get_header("Api_key"), KEY)
            self.assertTrue(req.get_header("User-agent"))
        self.assertNotIn(KEY, out.getvalue())


class Bucket(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = os.path.join(self.tmp.name, "rate_bucket.json")
        self.patches = [mock.patch.object(rate_budget, "STATE", self.state),
                        mock.patch.object(rate_budget, "LOCK", self.state + ".lock")]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def other_process(self, code):
        """Run `code` in a second interpreter against the same state file."""
        prog = (f"import sys; sys.path.insert(0, {os.path.join(ROOT, 'scripts')!r}); import rate_budget as r; "
                f"r.STATE = {self.state!r}; r.LOCK = r.STATE + '.lock'; print({code})")
        p = subprocess.run([sys.executable, "-c", prog], capture_output=True, text=True, timeout=60,
                           env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout.strip()

    def test_a_request_over_the_cap_raises(self):
        with self.assertRaises(ValueError):
            rate_budget.take_coinalyze(rate_budget.COINALYZE_PER_MINUTE + 1, now=T0)
        self.assertEqual(rate_budget.take_coinalyze(rate_budget.COINALYZE_PER_MINUTE, now=T0), 0.0)

    def test_window_is_weighted_by_symbols(self):
        take = rate_budget.take_coinalyze
        self.assertEqual(take(30, now=T0), 0.0)
        self.assertAlmostEqual(take(10, now=T0 + 1), 59.1, places=3)
        self.assertEqual(take(6, now=T0 + 1), 0.0)
        self.assertGreater(take(1, now=T0 + 2), 0)
        self.assertEqual(take(30, now=T0 + 60.5), 0.0)  # the 30 aged out, the 6 still count
        self.assertGreater(take(1, now=T0 + 60.5), 0)

    def test_two_processes_share_the_bucket_and_the_cooldown(self):
        self.assertEqual(self.other_process(f"r.take_coinalyze(30, now={T0})"), "0.0")
        self.assertGreater(rate_budget.take_coinalyze(10, now=T0 + 1), 0)
        self.assertEqual(rate_budget.take_coinalyze(6, now=T0 + 1), 0.0)
        self.assertEqual(self.other_process(f"r.coinalyze_usage(now={T0 + 2})[0]"), "36")
        self.other_process(f"r.coinalyze_cooldown(61, now={T0 + 100})")
        self.assertAlmostEqual(rate_budget.take_coinalyze(1, now=T0 + 110), 51.0)
        self.assertEqual(rate_budget.coinalyze_usage(now=T0 + 110), (0, T0 + 161))
        self.assertEqual(rate_budget.take_coinalyze(1, now=T0 + 161), 0.0)

    def test_old_keys_are_left_as_they_are(self):
        with open(self.state, "w") as f:
            json.dump({"shared": [T0 - 5, T0 - 3], "live": [T0 - 1], "laevitas": []}, f)
        rate_budget.take_coinalyze(5, now=T0)
        rate_budget.coinalyze_cooldown(10, now=T0)
        state = json.loads(Path(self.state).read_text())
        self.assertEqual((state["shared"], state["live"], state["laevitas"]), ([T0 - 5, T0 - 3], [T0 - 1], []))
        # the unchanged token bucket, as old daemons run it, still works beside the new keys and keeps them
        self.assertEqual(rate_budget._take(T0, "shared"), 0.0)
        state = json.loads(Path(self.state).read_text())
        self.assertEqual(state["shared"], [T0 - 5, T0 - 3, T0])
        self.assertEqual(state["coinalyze_w"], [[T0, 5]])
        self.assertEqual(state["cooldown"], {"coinalyze": T0 + 10})

    def test_retry_after_reads_seconds_and_http_dates(self):
        ra = rate_budget.retry_after
        self.assertEqual(ra("60"), 60.0)
        self.assertEqual(ra(" 61s "), 61.0)
        self.assertEqual(ra(None), 60.0)
        self.assertEqual(ra("soon"), 60.0)
        self.assertEqual(ra("nan"), 60.0)
        self.assertEqual(ra(email.utils.formatdate(T0 + 90, usegmt=True), now=T0), 90.0)
        self.assertEqual(ra(email.utils.formatdate(T0 - 90, usegmt=True), now=T0), 0.0)

    def test_get_paces_coinalyze_urls_by_symbols_and_leaves_others_alone(self):
        with mock.patch("urllib.request.urlopen", lambda req, timeout=None: io.BytesIO(b"[]")):
            rate_budget.get("https://api.coinalyze.net/v1/ohlcv-history?symbols=A,B,C&interval=daily")
            rate_budget.get("https://fapi.binance.com/fapi/v1/klines?symbol=BTCUSDT")
        state = json.loads(Path(self.state).read_text())
        self.assertEqual([c for _, c in state["coinalyze_w"]], [3])
        self.assertEqual(len(state["shared"]), 2)

    def test_get_429_from_coinalyze_holds_every_caller(self):
        clock = Clock(T0)
        sent = []

        def urlopen(req, timeout=None):
            sent.append(clock.t)
            if len(sent) == 1:
                raise http_error(429, "60")
            return io.BytesIO(b"[1]")
        with mock.patch("urllib.request.urlopen", urlopen), \
                mock.patch.object(rate_budget.time, "time", clock.time), \
                mock.patch.object(rate_budget.time, "sleep", clock.sleep), \
                contextlib.redirect_stdout(io.StringIO()):
            body = rate_budget.get("https://api.coinalyze.net/v1/funding-rate-history?symbols=A,B")
        self.assertEqual(body, b"[1]")
        self.assertGreaterEqual(sent[1] - sent[0], 61)
        self.assertEqual(json.loads(Path(self.state).read_text())["cooldown"], {"coinalyze": T0 + 61})


if __name__ == "__main__":
    unittest.main()
