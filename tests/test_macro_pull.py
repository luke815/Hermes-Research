"""macro_pull records its writes against the directory it actually writes."""

import io
import os
import sys
import tempfile
import unittest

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


class AHostThatIsDownIsAskedOnce(unittest.TestCase):
    """From 2026-12-12 FRED stopped answering the box; 9 sources x 3 tries x 120 s ran every recover macro step into
    its 900 s kill. A host that failed every try is skipped for the rest of the run, and nothing starts after the
    deadline."""

    def setUp(self):
        self.calls = []
        macro_pull.FAILED.clear()
        macro_pull.DOWN.clear()

    def fake_urlopen(self, req, timeout=None):
        self.calls.append(req.full_url)
        raise TimeoutError("timed out")

    def test_second_series_on_a_dead_host_is_not_requested(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(macro_pull.urllib.request, "urlopen", self.fake_urlopen), \
                mock.patch.object(macro_pull.time, "sleep", lambda s: None):
            open(os.path.join(tmp, "DGS10.csv"), "w").write("x")  # yesterday's file
            a = macro_pull.fetch("https://fred.stlouisfed.org/graph/fredgraph.csv?id=DGS10", os.path.join(tmp, "DGS10.csv"))
            b = macro_pull.fetch("https://fred.stlouisfed.org/graph/fredgraph.csv?id=VIXCLS", os.path.join(tmp, "VIXCLS.csv"))
        self.assertTrue(a)        # the stale file is still usable
        self.assertFalse(b)       # no file, and no call: the host is down
        self.assertEqual(len(self.calls), 2)  # two tries for the first series, none for the second
        self.assertTrue(any("skipped" in f for f in macro_pull.FAILED))

    def test_a_disk_error_does_not_mark_the_host_down(self):
        from unittest import mock

        class Response(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False
        body = b"observation_date,X\n" + b"2026-12-01,1\n" * 40
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(macro_pull.urllib.request, "urlopen", lambda req, timeout=None: Response(body)), \
                mock.patch.object(macro_pull.time, "sleep", lambda s: None), \
                mock.patch.object(macro_pull.os, "fsync", side_effect=OSError(28, "No space left on device")):
            macro_pull.fetch("https://fred.stlouisfed.org/graph/fredgraph.csv?id=DGS10", os.path.join(tmp, "DGS10.csv"))
        self.assertEqual(macro_pull.DOWN, {})

    def test_nothing_starts_after_the_deadline(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(macro_pull.urllib.request, "urlopen", self.fake_urlopen), \
                mock.patch.object(macro_pull, "STARTED", macro_pull.time.monotonic() - macro_pull.DEADLINE - 1):
            ok = macro_pull.fetch("https://stablecoins.llama.fi/stablecoincharts/all?stablecoin=1", os.path.join(tmp, "usdt.json"))
        self.assertFalse(ok)
        self.assertEqual(self.calls, [])

    def test_an_http_status_or_a_short_body_does_not_mark_the_host_down(self):
        # the host answered: a 404 for one series id (or a 429, or a near-empty body) is about that series, and
        # marking FRED down on it skipped the six other FRED series with nothing wrong with them
        from unittest import mock
        import urllib.error
        answers = [urllib.error.HTTPError("u", 404, "Not Found", {}, None), RuntimeError("12 bytes")]
        for answer in answers:
            macro_pull.DOWN.clear()
            self.calls.clear()

            def refuse(req, timeout=None, answer=answer):
                self.calls.append(req.full_url)
                raise answer
            with self.subTest(answer=type(answer).__name__), tempfile.TemporaryDirectory() as tmp, \
                    mock.patch.object(macro_pull.urllib.request, "urlopen", refuse), \
                    mock.patch.object(macro_pull.time, "sleep", lambda s: None):
                macro_pull.fetch("https://fred.stlouisfed.org/graph/fredgraph.csv?id=NOPE", os.path.join(tmp, "NOPE.csv"))
                macro_pull.fetch("https://fred.stlouisfed.org/graph/fredgraph.csv?id=DGS10", os.path.join(tmp, "DGS10.csv"))
                self.assertEqual(macro_pull.DOWN, {})
                self.assertEqual(len(self.calls), 4)  # both series asked, each twice

    def test_no_retry_is_started_after_the_deadline(self):
        # a fetch started just before the deadline gets one try, not a sleep and a second try past it
        from unittest import mock
        sleeps = []

        def slow_timeout(req, timeout=None):
            self.calls.append(req.full_url)
            macro_pull.STARTED = macro_pull.time.monotonic() - macro_pull.DEADLINE - 1  # the try used up the time
            raise TimeoutError("timed out")
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(macro_pull, "STARTED", macro_pull.time.monotonic()), \
                mock.patch.object(macro_pull.urllib.request, "urlopen", slow_timeout), \
                mock.patch.object(macro_pull.time, "sleep", sleeps.append):
            macro_pull.fetch("https://fred.stlouisfed.org/graph/fredgraph.csv?id=DGS10", os.path.join(tmp, "DGS10.csv"))
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(sleeps, [])

    def test_worst_case_is_well_under_both_step_timeouts(self):
        # DEADLINE plus one full fetch started just before it, against the scheduler's macro_pull timeout and
        # recover's macro step (900 s)
        import inspect
        import scheduler
        d = inspect.signature(macro_pull.fetch).parameters
        worst = macro_pull.DEADLINE + d["tries"].default * d["timeout"].default + 5
        job = next(j for j in scheduler.JOBS if j["name"] == "macro_pull")
        self.assertLessEqual(worst, 0.75 * min(job["timeout"], 900))


class ADownHostStillExitsTwoWithTheStaleFiles(unittest.TestCase):
    """main() with FRED not answering: FRED asked once (two tries), DefiLlama still pulled, yesterday's FRED files
    used, exit 2 with the skipped series named."""

    def test_main(self):
        import contextlib
        import json
        from unittest import mock
        macro_pull.FAILED.clear()
        macro_pull.DOWN.clear()
        calls = []
        rows = [{"date": str(1796083200 + 86400 * i), "totalCirculating": {"peggedUSD": 1e9 + i}} for i in range(10)]
        llama = json.dumps(rows).encode()

        class Response(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        def urlopen(req, timeout=None):
            calls.append(req.full_url)
            if "fred" in req.full_url:
                raise TimeoutError("timed out")
            return Response(llama)
        with tempfile.TemporaryDirectory() as tmp:
            out_dir, dash = os.path.join(tmp, "macro"), os.path.join(tmp, "data.json")
            os.makedirs(out_dir)
            for fid in macro_pull.FRED:  # yesterday's files
                with open(os.path.join(out_dir, fid + ".csv"), "w") as fh:
                    fh.write(f"observation_date,{fid}\n" + "".join(f"2026-12-{d:02d},{d}.5\n" for d in range(1, 11)))
            with open(dash, "w") as fh:
                json.dump({"series": {"date": [f"2026-12-{d:02d}" for d in range(1, 11)]}}, fh)
            stdout = io.StringIO()
            with mock.patch.object(macro_pull, "OUT", out_dir), mock.patch.object(macro_pull, "DASH", dash), \
                    mock.patch.object(macro_pull, "STARTED", None), \
                    mock.patch.object(macro_pull, "declare_writes", lambda *a: None), \
                    mock.patch.object(macro_pull.urllib.request, "urlopen", urlopen), \
                    mock.patch.object(macro_pull.time, "sleep", lambda s: None), \
                    contextlib.redirect_stdout(stdout), self.assertRaises(SystemExit) as stop:
                macro_pull.main()
            with open(dash) as fh:
                written = json.load(fh)["series"]
        self.assertEqual(stop.exception.code, 2)
        self.assertEqual(sum("fred" in c for c in calls), 2)  # two tries for DTWEXBGS, then the host is down
        self.assertEqual(sum("llama" in c for c in calls), 2)
        lines = stdout.getvalue().strip().splitlines()
        self.assertTrue(lines[-1].startswith("SUMMARY macro_pull failed="))  # last: what failed, in one line
        report = json.loads(lines[-2])
        self.assertEqual(sum("skipped" in f for f in report["failed_sources"]), len(macro_pull.FRED) - 1)
        self.assertEqual(written["macro_us10y"][-1], 10.5)  # the stale file is used
        self.assertIsNotNone(written["macro_stable_supply"][-1])


if __name__ == "__main__":
    unittest.main()
