"""macro_pull: the agent FRED answers, each series retried inside one budget, the last good file kept, honest ages; and
it records its writes against the directory it actually writes. No request leaves this machine."""

import contextlib
import http.client
import http.server
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from datetime import date
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import macro_pull  # noqa: E402

import pandas as pd  # noqa: E402


class MacroPullRecord(unittest.TestCase):
    def test_record_write_names_data_macro(self):
        # the old call passed "macro_pull", a directory that does not exist, so
        # record_write raised and the daily refresh reported macro as failed
        calls = []

        def fake(rel, files, reason):
            calls.append((rel, list(files), reason))

        import data_guard
        data_guard.record_write = fake
        macro_pull.record_write = fake
        with tempfile.TemporaryDirectory() as tmp:
            open(os.path.join(tmp, "DGS10.csv"), "w").close()
            open(os.path.join(tmp, "usdt.json"), "w").close()
            macro_pull.declare_writes(tmp, os.path.join(tmp, "data.json"))
        self.assertEqual(len(calls), 1)
        rel, files, reason = calls[0]
        self.assertEqual(rel, "data/macro")
        self.assertTrue(all(not os.path.isabs(f) for f in files))
        self.assertIn("DGS10.csv", files)
        self.assertIn("usdt.json", files)
        self.assertNotIn("data.json", files)
        self.assertGreaterEqual(len(reason.strip()), 10)


class FredCarriedAWeekAtMost(unittest.TestCase):
    """Dashboard audit 2026-12-11 item 21: a FRED series was carried forward with no limit (DXY from 4 Dec)."""

    def test_a_print_is_carried_seven_days_and_no_further(self):
        dates = pd.date_range("2026-11-01", "2026-11-30", freq="D")
        prints = pd.Series([1.0, 2.0], index=pd.to_datetime(["2026-11-06", "2026-11-13"]))  # a Friday, then a week on
        got = macro_pull.on_dates(prints, dates)
        self.assertTrue(got.loc[:"2026-11-05"].isna().all())  # nothing before the first print
        self.assertTrue((got.loc["2026-11-06":"2026-11-12"] == 1.0).all())  # weekend and weekdays to the next print
        self.assertTrue((got.loc["2026-11-13":"2026-11-20"] == 2.0).all())  # the print and seven days after it
        self.assertTrue(got.loc["2026-11-21":].isna().all())  # FRED stopped: null, not the last value repeated
        self.assertEqual(macro_pull.FILL_DAYS, 7)

    def test_the_docstring_no_longer_says_no_limit(self):
        self.assertNotIn("with no limit", macro_pull.__doc__)
        self.assertIn("at most FILL_DAYS (7) days", macro_pull.__doc__)


class Response(io.BytesIO):
    """What urlopen returns, as far as macro_pull reads it."""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def fred_body(fid, last, days=40):
    """A fredgraph.csv of business days ending on last, with FRED's blank for a holiday in it."""
    idx = pd.bdate_range(end=last, periods=days)
    rows = [f"{d.date()},{'' if i == 3 else 4 + i / 100}" for i, d in enumerate(idx)]
    return (f"observation_date,{fid}\n" + "\n".join(rows) + "\n").encode()


def llama_body(last, days=40):
    return json.dumps([{"date": str(int(d.timestamp())), "totalCirculating": {"peggedUSD": 1e9 + i}}
                       for i, d in enumerate(pd.date_range(end=pd.Timestamp(last, tz="UTC"), periods=days))]).encode()


TODAY = date(2026, 12, 17)  # a Thursday: before 21:30 UTC the newest WALCL is the Wednesday of the week before
LAST = {"DTWEXBGS": "2026-12-11", "WALCL": "2026-12-09", "DFII10": "2026-12-15", "DGS10": "2026-12-15",
        "SP500": "2026-12-16", "NASDAQCOM": "2026-12-16", "VIXCLS": "2026-12-16"}


class Run(unittest.TestCase):
    """main() in a temporary directory with urlopen and the clock replaced. answer(name, n) is what source `name` does
    on its n-th request: bytes, an exception, or a (seconds, bytes or exception) pair that takes that long."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = os.path.join(self.tmp.name, "macro")
        self.dash = os.path.join(self.tmp.name, "data.json")
        os.makedirs(self.out)
        with open(self.dash, "w") as fh:
            json.dump({"series": {"date": [str(d.date()) for d in pd.date_range("2026-11-20", "2026-12-16")]}}, fh)
        self.asked, self.agents, self.timeouts, self.sleeps, self.now = [], {}, [], [], 1000.0
        self.answer = self.good
        clock = mock.Mock(monotonic=lambda: self.now, sleep=self.sleep, strftime=time.strftime, gmtime=time.gmtime)
        for name, value in (("OUT", self.out), ("DASH", self.dash), ("STARTED", None), ("FAILED", []), ("time", clock),
                            ("declare_writes", lambda *a: None)):
            p = mock.patch.object(macro_pull, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(macro_pull.urllib.request, "urlopen", self.urlopen)
        p.start()
        self.addCleanup(p.stop)

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds

    def good(self, name, n):
        return fred_body(name, LAST[name]) if name in LAST else llama_body(TODAY)

    def urlopen(self, req, timeout=None):
        name = next((k for k, v in macro_pull.LLAMA.items() if req.full_url.endswith(f"stablecoin={v}")),
                    req.full_url.rsplit("=", 1)[1])
        self.asked.append(name)
        self.agents[name] = req.get_header("User-agent")
        self.timeouts.append(timeout)
        took, what = 1, self.answer(name, self.asked.count(name))
        if isinstance(what, tuple):
            took, what = what
        self.now += timeout if isinstance(what, TimeoutError) else took
        if isinstance(what, Exception):
            raise what
        return Response(what)

    def run_main(self, today=TODAY):
        """(exit code, output lines, the JSON report)"""
        out, code = io.StringIO(), 0
        with contextlib.redirect_stdout(out):
            try:
                macro_pull.main(today)
            except SystemExit as stop:
                code = stop.code
        lines = out.getvalue().strip().splitlines()
        return code, lines, json.loads(next(ln for ln in lines if ln.startswith('{"written"')))

    def files(self, last):
        """Earlier good files, every series ending on last, or on its newest print when that is older."""
        for fid in macro_pull.FRED:
            with open(macro_pull.path_of(fid), "wb") as fh:
                fh.write(fred_body(fid, min(last, LAST[fid])))
        for name in macro_pull.LLAMA:
            with open(macro_pull.path_of(name), "wb") as fh:
                fh.write(llama_body(last))

    def series(self):
        with open(self.dash) as fh:
            return json.load(fh)["series"]


class FredIsAskedUnderANameItAnswers(Run):
    """From 2026-12-12 to 12-17 every FRED request timed out. FRED never answers an agent that is only
    'hermes-macro-pull/1.0' and answers the HTTP library's own name, with ours after it too (tried 2026-12-17)."""

    def test_a_fred_that_hangs_on_an_unknown_agent(self):
        def fred(name, n):
            if name in macro_pull.FRED and not self.agents[name].startswith("Python-urllib/"):
                return TimeoutError("The read operation timed out")
            return self.good(name, n)
        self.answer = fred
        code, lines, _ = self.run_main()
        self.assertEqual(code, 0, lines)
        self.assertEqual(len(self.asked), 9)
        for fid in macro_pull.FRED:  # what the client is, then who is asking: no other name is borrowed
            self.assertRegex(self.agents[fid], r"^Python-urllib/3\.\d+ hermes-macro-pull/1\.0$")
        for name in macro_pull.LLAMA:  # it has answered this one on every run
            self.assertEqual(self.agents[name], "hermes-macro-pull/1.0")


class EachSeriesIsRetriedInsideOneBudget(Run):
    def test_one_series_that_times_out_is_asked_again_after_the_others(self):
        self.answer = lambda name, n: TimeoutError("The read operation timed out") if (name, n) == ("DTWEXBGS", 1) \
            else self.good(name, n)
        code, lines, report = self.run_main()
        self.assertEqual((code, report["failed_sources"]), (0, []))
        self.assertEqual(self.asked, ["usdt", "usdc", *macro_pull.FRED, "DTWEXBGS"])  # the six others were not skipped
        self.assertIn(macro_pull.BACKOFF[0], self.sleeps)
        self.assertTrue(lines[-1].startswith("SUMMARY macro_pull stale=none failed=none age: "))

    def test_a_series_that_always_fails_stops_at_tries_with_growing_waits(self):
        self.files("2026-12-16")
        self.answer = lambda name, n: urllib.error.HTTPError("u", 404, "Not Found", {}, None) if name == "VIXCLS" \
            else self.good(name, n)
        code, lines, report = self.run_main()
        self.assertEqual(code, 2)
        self.assertEqual(self.asked.count("VIXCLS"), macro_pull.TRIES)
        self.assertEqual([s for s in self.sleeps if s != macro_pull.PACE], list(macro_pull.BACKOFF))
        self.assertEqual(report["failed_sources"], ["VIXCLS: HTTPError: HTTP Error 404: Not Found (4 tries)"])
        self.assertFalse(report["prints"]["VIXCLS"]["stale"])  # the last good file is a day old: failed, not stale

    def test_requests_to_one_host_are_a_second_apart(self):
        self.run_main()
        self.assertEqual(self.sleeps, [macro_pull.PACE] * 7)  # 1 between the two of DefiLlama, 6 between FRED's seven

    def test_a_fred_that_is_down_ends_with_the_budget_and_costs_defillama_nothing(self):
        self.files("2026-12-16")
        self.answer = lambda name, n: TimeoutError("The read operation timed out") if name in macro_pull.FRED \
            else self.good(name, n)
        code, lines, report = self.run_main()
        self.assertEqual(code, 2)
        self.assertLessEqual(self.now - 1000, macro_pull.DEADLINE)
        self.assertEqual(sorted(set(self.asked)), sorted([*macro_pull.FRED, *macro_pull.LLAMA]))  # each asked once or more
        self.assertEqual(len(report["failed_sources"]), 7)
        self.assertEqual(report["prints"]["usdt"]["last_print"], "2026-12-17")
        self.assertTrue(all(t >= macro_pull.MIN_TRY for t in self.timeouts))
        self.assertLessEqual(max(self.timeouts), macro_pull.TIMEOUT)

    def test_a_source_the_budget_never_reached_says_so(self):
        self.files("2026-12-16")
        self.answer = lambda name, n: (290, self.good(name, n)) if name == "usdc" else self.good(name, n)
        code, _, report = self.run_main()
        self.assertEqual(code, 2)
        self.assertIn("VIXCLS: not asked, the 300 s budget was used up", report["failed_sources"])

    def test_a_disk_error_is_not_retried_and_keeps_the_file(self):
        self.files("2026-12-16")
        with open(macro_pull.path_of("DGS10"), "rb") as fh:
            before = fh.read()
        # store() itself against a full disk, tmp file included: test_dashboard_inputs
        with mock.patch.object(macro_pull, "store", side_effect=OSError(28, "No space left on device")):
            code, _, report = self.run_main()
        self.assertEqual((code, len(self.asked), len(report["failed_sources"])), (2, 9, 9))
        self.assertIn("DGS10: not saved, OSError: [Errno 28] No space left on device", report["failed_sources"])
        with open(macro_pull.path_of("DGS10"), "rb") as fh:
            self.assertEqual(fh.read(), before)

    def test_worst_case_is_well_under_both_step_timeouts(self):
        # DEADLINE plus one request started just before it (a wait each for the connection, TLS and the answer),
        # against the scheduler's macro_pull timeout and recover's macro step (900 s)
        import scheduler
        job = next(j for j in scheduler.JOBS if j["name"] == "macro_pull")
        self.assertLessEqual(macro_pull.DEADLINE + 3 * macro_pull.TIMEOUT, 0.75 * min(job["timeout"], 900))


class TheLastGoodFileIsKept(Run):
    def test_a_page_that_is_not_the_series_does_not_replace_it(self):
        # status 200 and more than 200 bytes was all the old check asked for
        pages = {"DGS10": b"<!DOCTYPE html><html><body>FRED is down for maintenance." + b" " * 500 + b"</body></html>",
                 "VIXCLS": fred_body("DGS10", "2026-12-15"),  # another series
                 "SP500": b"observation_date,SP500\n" + b"2026-12-15,.\n" * 40,  # no value at all
                 "usdt": json.dumps({"message": "Internal server error", "pad": "x" * 500}).encode(), "usdc": b"[]"}
        self.files("2026-12-14")
        self.answer = lambda name, n: pages.get(name) or self.good(name, n)
        code, _, report = self.run_main()
        self.assertEqual(code, 2)
        self.assertEqual(sorted(f.split(":")[0] for f in report["failed_sources"]), sorted(pages))
        for name in pages:
            self.assertEqual(report["prints"][name]["last_print"], "2026-12-14", name)
        self.assertEqual(report["prints"]["DFII10"]["last_print"], "2026-12-15")
        self.assertIsNotNone(self.series()["macro_us10y"][-1])  # the last good file still feeds the page

    def test_a_reply_that_holds_less_than_the_file_does_not_replace_it(self):
        # whole, well formed and the right series: a header with the newest rows only, or an older copy of the series
        bodies = {"DGS10": fred_body("DGS10", "2026-12-15", days=3), "VIXCLS": fred_body("VIXCLS", "2026-12-10", days=60),
                  "usdt": llama_body(TODAY, days=2)}
        self.files("2026-12-14")
        before = {}
        for name in bodies:
            with open(macro_pull.path_of(name), "rb") as fh:
                before[name] = fh.read()
        self.answer = lambda name, n: bodies.get(name) or self.good(name, n)
        code, lines, report = self.run_main()
        self.assertEqual(code, 2)
        self.assertEqual({f.split(":")[0]: f for f in report["failed_sources"]}, {
            "DGS10": "DGS10: ValueError: the reply has 3 values, the saved file 39; kept the file (4 tries)",
            "VIXCLS": "VIXCLS: ValueError: the reply ends 2026-12-10, the saved file 2026-12-14; kept the file (4 tries)",
            "usdt": "usdt: ValueError: the reply has 2 values, the saved file 40; kept the file (4 tries)"})
        for name in bodies:
            with open(macro_pull.path_of(name), "rb") as fh:
                self.assertEqual(fh.read(), before[name], name)
        self.assertEqual(report["prints"]["DGS10"]["last_print"], "2026-12-14")  # its age is the kept file's
        shown = self.series()
        self.assertEqual([x is None for x in shown["macro_us10y"]], [x is None for x in shown["macro_real10"]])

    def test_a_short_reply_is_asked_again(self):
        self.files("2026-12-14")
        self.answer = lambda name, n: fred_body(name, LAST[name], days=3) if (name, n) == ("DGS10", 1) \
            else self.good(name, n)
        code, _, report = self.run_main()
        self.assertEqual((code, self.asked.count("DGS10")), (0, 2))
        self.assertEqual(report["prints"]["DGS10"]["last_print"], "2026-12-15")

    def test_a_rolling_window_or_a_first_file_is_taken(self):
        # SP500 is the last ten years only: a newer reply can be a few values shorter. With no file, or one that cannot
        # be read, any reply of the series is better than none
        self.files("2026-12-14")
        os.remove(macro_pull.path_of("DGS10"))
        with open(macro_pull.path_of("DFII10"), "w") as fh:
            fh.write("<html>")
        days = {"SP500": 38, "DGS10": 5, "DFII10": 5}
        self.answer = lambda name, n: fred_body(name, LAST[name], days=days[name]) if name in days else self.good(name, n)
        code, _, report = self.run_main()
        self.assertEqual((code, report["failed_sources"]), (0, []))
        self.assertEqual([report["prints"][name]["last_print"] for name in days], [LAST[name] for name in days])

    def test_an_unreadable_saved_file_costs_that_series_only(self):
        self.files("2026-12-14")
        with open(macro_pull.path_of("DGS10"), "w") as fh:
            fh.write("<html>")
        self.answer = lambda name, n: TimeoutError("timed out") if name == "DGS10" else self.good(name, n)
        code, lines, report = self.run_main()
        self.assertEqual(code, 3)
        self.assertEqual(report["prints"]["DGS10"], {"last_print": None, "value": None, "age_bd": None, "stale": True})
        self.assertIn("DGS10 no file", lines[-1])
        self.assertNotIn("macro_us10y", self.series())
        self.assertIsNotNone(self.series()["macro_vix"][-1])


class AgesAreHonest(Run):
    def test_ages_count_from_the_print_not_from_the_carried_value(self):
        code, lines, report = self.run_main()
        self.assertEqual(code, 0)
        ages = {name: row["age_bd"] for name, row in report["prints"].items()}
        self.assertEqual(ages, {"DTWEXBGS": 4, "WALCL": 6, "DFII10": 2, "DGS10": 2, "SP500": 1, "NASDAQCOM": 1,
                                "VIXCLS": 1, "usdt": 0, "usdc": 0})
        self.assertIsNotNone(self.series()["macro_dxy"][-1])  # carried to 16 December on the page, last print the 11th
        self.assertEqual(lines[-1], "SUMMARY macro_pull stale=none failed=none age: DTWEXBGS 4bd (12-11, weekly), DFII10 "
                         "2bd (12-15), WALCL 6bd (12-09, weekly), SP500 1bd (12-16), NASDAQCOM 1bd (12-16), VIXCLS 1bd "
                         "(12-16), DGS10 2bd (12-15), usdt 0bd (12-17), usdc 0bd (12-17)")

    def test_the_weekly_two_are_not_stale_just_before_their_release(self):
        cases = {("WALCL", "2026-12-09"): (date(2026, 12, 17), date(2026, 12, 18)),  # H.4.1: out Thursday evening UTC
                 ("DTWEXBGS", "2026-12-11"): (date(2026, 12, 21), date(2026, 12, 22)),  # H.10: out Monday evening UTC
                 ("DGS10", "2026-12-09"): (date(2026, 12, 16), date(2026, 12, 17))}  # daily: more than 5
        for (name, last), (fine, late) in cases.items():
            have = {name: macro_pull.parse(name, fred_body(name, last))}
            with self.subTest(name):
                self.assertFalse(macro_pull.ages(have, fine)[name]["stale"])
                self.assertTrue(macro_pull.ages(have, late)[name]["stale"])

    def test_weekends_and_federal_holidays_do_not_count(self):
        for last, today, want in ((date(2026, 12, 11), date(2026, 12, 13), 0), (date(2026, 12, 11), date(2026, 12, 14), 1),
                                  (date(2026, 12, 24), date(2026, 12, 28), 1), (date(2026, 11, 18), date(2026, 11, 27), 6),
                                  (date(2026, 12, 18), date(2026, 12, 17), 0)):
            self.assertEqual(macro_pull.business_days(last, today), want, (last, today))

    def test_a_series_stuck_for_more_than_five_days_is_exit_3_even_when_the_download_works(self):
        self.answer = lambda name, n: fred_body(name, "2026-12-08") if name == "SP500" else self.good(name, n)
        code, lines, report = self.run_main()
        self.assertEqual((code, report["failed_sources"]), (3, []))
        self.assertEqual(lines[-1], "macro_pull: stale SP500 7bd (12-08)")
        self.assertTrue(lines[-2].startswith("SUMMARY macro_pull stale=SP500 failed=none age: "))

    def test_recover_calls_it_a_fail_and_its_line_shows_every_age(self):
        # the box on 17 December: the files of 11 December, FRED not answering
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(macro_pull.__file__))))
        import recover
        self.files("2026-12-09")
        self.answer = lambda name, n: TimeoutError("The read operation timed out") if name in macro_pull.FRED \
            else self.good(name, n)
        code, lines, _ = self.run_main()
        self.assertEqual(code, 3)
        steps = []

        def ran(cmd, **kw):
            mine = str(cmd[-1]).endswith("macro_pull.py")
            return subprocess.CompletedProcess(cmd, code if mine else 0, "\n".join(lines) + "\n" if mine else "done\n", "")
        with mock.patch.object(recover.subprocess, "run", side_effect=ran), mock.patch.object(recover, "STEPS", steps), \
                mock.patch.object(recover, "record_panel_end"), mock.patch.object(recover, "panel_end"), \
                contextlib.redirect_stdout(io.StringIO()):
            recover.refresh()
        row = next(s for s in steps if s["step"] == "macro")
        self.assertFalse(row["ok"])
        self.assertTrue(row["detail"].startswith("exit 3, 1 attempt(s): SUMMARY macro_pull "
                                                 "stale=DFII10,SP500,NASDAQCOM,VIXCLS,DGS10 failed="), row["detail"])
        for text in ("DGS10 6bd (12-09)", "WALCL 6bd (12-09, weekly)", "usdc 0bd (12-17)"):
            self.assertIn(text, row["detail"])  # inside the 400 characters the record keeps
        self.assertTrue(next(s for s in steps if s["step"] == "ls_board")["ok"])  # the steps after it still ran

    def test_the_scheduler_reports_a_stale_series_once_and_does_not_pull_again(self):
        import scheduler
        job = next(j for j in scheduler.JOBS if j["name"] == "macro_pull")
        self.assertEqual((job["ok_codes"], job["done_codes"]), ([0, 2], [3]))


class OverARealSocket(unittest.TestCase):
    """ask() against a local server: the two ways a download can go wrong that a mocked urlopen cannot show."""

    def serve(self, handler):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                handler(self)

            def log_message(self, *args):
                pass
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}/graph/fredgraph.csv?id=DGS10"

    def test_a_whole_body(self):
        body = fred_body("DGS10", "2026-12-15", days=9000)

        def handler(h):
            h.send_response(200)
            h.send_header("Content-Length", str(len(body)))
            h.end_headers()
            h.wfile.write(body)
        self.assertEqual(macro_pull.ask(self.serve(handler)), body)

    def test_a_body_cut_short_is_an_error(self):
        body = fred_body("DGS10", "2026-12-15", days=400)

        def handler(h):
            h.send_response(200)
            h.send_header("Content-Length", str(len(body)))
            h.end_headers()
            h.wfile.write(body[:3000])  # whole lines or not, the newest rows are missing
        with self.assertRaises(http.client.IncompleteRead):
            macro_pull.ask(self.serve(handler))

    def test_a_body_that_trickles_ends_with_the_budget(self):
        def handler(h):
            h.send_response(200)
            h.end_headers()
            with contextlib.suppress(OSError):
                for _ in range(100):  # each wait is short, so no socket timeout ever fires
                    h.wfile.write(b"2026-12-15,4.84\n")
                    time.sleep(0.1)
        url, t0 = self.serve(handler), time.monotonic()
        with mock.patch.object(macro_pull, "DEADLINE", 1), mock.patch.object(macro_pull, "STARTED", t0):
            with self.assertRaises(TimeoutError):
                macro_pull.ask(url)
        self.assertLess(time.monotonic() - t0, 5)


if __name__ == "__main__":
    unittest.main()
