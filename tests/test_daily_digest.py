"""The digest reads the refresh that runs, and no longer reports the withdrawn book.

Since 2026-12-08 the daily refresh is recover.py --refresh, which writes
results/<date>_recover.json. The digest checked for
results/<date>_regime-daily-refresh.json, which nothing writes any more, so it
said FAIL every morning. It also quoted the paper book's -37.01 from a
dashboard key N2(b) withdrew on 2026-12-15, and it crashed when yesterday's
digest was missing.
"""

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "scripts"))

import pandas as pd  # noqa: E402

import digest_counter  # noqa: E402
import record_daily_digest as rdd  # noqa: E402
import write_daily_digest as wdd  # noqa: E402

NOW = datetime(2026, 12, 17, 7, 30, tzinfo=timezone.utc)
STEPS_OK = [{"step": name, "ok": True, "detail": ""} for name in
            ("coinalyze", "panel", "panel_end", "data_json", "macro", "push:dashboard", "push:research")]


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as handle:
        handle.write(text)


class Patch:
    def __init__(self, test):
        self.saved = []
        test.addCleanup(self.restore)

    def set(self, module, name, value):
        self.saved.append((module, name, getattr(module, name)))
        setattr(module, name, value)

    def restore(self):
        for module, name, value in reversed(self.saved):
            setattr(module, name, value)


class Root(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)

    def recover(self, day, written, steps=STEPS_OK, mode="refresh", panel_end="2026-12-16"):
        write(os.path.join(self.root, "results", f"{day}_recover.json"), json.dumps(
            {"mode": mode, "panel_end": panel_end, "steps": steps, "written_utc": written}))


class LastRefresh(Root):
    def test_the_newest_recover_record_is_read(self):
        self.assertIsNone(digest_counter.last_refresh(self.root, NOW))
        self.assertTrue(digest_counter.refresh_missing(None))
        self.recover("2026-12-16", "2026-12-16T20:03:52Z", mode="all", panel_end="2026-12-15")
        self.recover("2026-12-17", "2026-12-17T06:37:56Z")
        refresh = digest_counter.last_refresh(self.root, NOW)
        self.assertEqual(refresh, {"file": os.path.join("results", "2026-12-17_recover.json"), "mode": "refresh",
                                   "written_utc": "2026-12-17T06:37:56Z", "age_hours": 0.9,
                                   "panel_end": "2026-12-16", "failed": [], "pushed": True})
        self.assertFalse(digest_counter.refresh_missing(refresh))

    def test_old_or_failed_records_are_missing_and_a_stale_source_is_not(self):
        self.recover("2026-12-15", "2026-12-15T06:37:59Z")
        self.assertTrue(digest_counter.refresh_missing(digest_counter.last_refresh(self.root, NOW)))  # 48.9 hours
        for failed, missing in (("macro", False), ("panel", True), ("data_json", True), ("push:research", True),
                                ("commit:dashboard", True)):
            steps = [dict(s, ok=s["step"] != failed) for s in STEPS_OK] + (
                [{"step": failed, "ok": False}] if failed.startswith("commit:") else [])
            self.recover("2026-12-17", "2026-12-17T06:37:56Z", steps=steps)
            refresh = digest_counter.last_refresh(self.root, NOW)
            self.assertIn(failed, refresh["failed"])
            self.assertEqual(digest_counter.refresh_missing(refresh), missing, failed)
            self.assertEqual(refresh["pushed"], failed != "push:research", failed)

    def test_a_record_without_push_steps_is_a_run_still_going_for_two_hours_then_missing(self):
        self.recover("2026-12-17", "2026-12-17T06:37:00Z", steps=STEPS_OK[:5])
        refresh = digest_counter.last_refresh(self.root, NOW)
        self.assertEqual((refresh["pushed"], refresh["failed"], refresh["age_hours"]), (False, [], 0.9))
        self.assertFalse(digest_counter.refresh_missing(refresh))
        # The 06:00 digest reads yesterday's record. If a restart killed that run between its two writes, the record
        # has no push step and nothing was published, though no step failed.
        os.remove(os.path.join(self.root, "results", "2026-12-17_recover.json"))
        self.recover("2026-12-16", "2026-12-16T06:37:00Z", steps=STEPS_OK[:5])
        refresh = digest_counter.last_refresh(self.root, NOW)
        self.assertEqual((refresh["pushed"], refresh["failed"], refresh["age_hours"]), (False, [], 24.9))
        self.assertTrue(digest_counter.refresh_missing(refresh))
        self.recover("2026-12-16", "2026-12-16T06:39:00Z")  # the same run, finished: both pushes recorded
        self.assertFalse(digest_counter.refresh_missing(digest_counter.last_refresh(self.root, NOW)))
        write(os.path.join(self.root, "results", "2026-12-17_recover.json"), "{not json")
        self.assertTrue(digest_counter.refresh_missing(digest_counter.last_refresh(self.root, NOW)))


class PriorDigest(Root):
    def test_a_missed_day_falls_back_to_the_newest_earlier_digest(self):
        self.assertIsNone(wdd.prior_digest(self.root, "2026-12-17"))
        for day in ("2026-12-13", "2026-12-15", "2026-12-17"):
            write(os.path.join(self.root, "results", f"{day}_regime-daily-digest.json"), "{}")
        self.assertEqual(wdd.prior_digest(self.root, "2026-12-17"),
                         os.path.join("results", "2026-12-15_regime-daily-digest.json"))
        self.assertEqual(wdd.prior_digest(self.root, "2026-12-15"),
                         os.path.join("results", "2026-12-13_regime-daily-digest.json"))


class Payloads(Root):
    """Both writers end to end in a temp root, with the box-only reads stubbed and write_result captured."""

    def setUp(self):
        super().setUp()
        self.patch = Patch(self)
        self.written = {}
        write(os.path.join(self.root, "dashboard", "data.json"), json.dumps({
            "panel_end": "2026-12-16", "generated_at": "2026-12-17T06:36:06Z",
            "book": {"as_of": "2026-11-05", "lead": "Flat.", "stats": {"paper_return": -37.01,
                                                                       "paper_since": "2026-11-05"}}}))
        write(os.path.join(self.root, "results", "sweeps", "counter.json"), json.dumps({"scored": 1}))
        write(os.path.join(self.root, "results", "sweeps", "confirmations.json"), "[]")
        write(os.path.join(self.root, "research", "log.md"), "# log\n")
        write(os.path.join(self.root, "signals", "ledger.csv"), "status\n")
        self.recover("2026-12-17", "2026-12-17T06:37:56Z")
        for module in (rdd, wdd):
            self.patch.set(module, "ROOT", self.root)
            self.patch.set(module, "NOW", NOW)
            self.patch.set(module, "TODAY", "2026-12-17")
            self.patch.set(module, "runs", lambda: {"completed_24h": 0})
            self.patch.set(module, "daemons", lambda: {"alive": 0})
            self.patch.set(module, "write_result", self.capture)

    def capture(self, name, payload, inputs=()):
        self.written = {"name": name, "payload": payload, "inputs": list(inputs)}
        return os.path.join(self.root, "results", f"2026-12-17_{name}.json")

    def check_common(self):
        payload = self.written["payload"]
        self.assertIsNone(payload["book_paper_return"])
        self.assertEqual(payload["book_note"], "withdrawn 2026-12-15 (N2b); frozen since 2026-11-12, 2 long legs")
        self.assertFalse(payload["refresh_file_missing"])
        self.assertEqual(payload["refresh"]["panel_end"], "2026-12-16")
        self.assertIn(os.path.join("results", "2026-12-17_recover.json"), self.written["inputs"])
        return payload

    def test_the_fail_path_digest(self):
        write(os.path.join(self.root, "results", "2026-12-17_verify_panel.txt"), "FAIL panel_end=2026-12-14 age=3d")
        with contextlib.redirect_stdout(io.StringIO()):
            rdd.main()
        self.check_common()

    def test_the_scored_digest_with_yesterday_missing(self):
        index = pd.date_range("2026-12-15", periods=2, tz="UTC")
        frame = pd.DataFrame({"heat": [0.1, 0.5], **{f"leg_{n}": [0.0, 0.1] for n in wdd.COMPONENTS}}, index=index)
        write(os.path.join(self.root, "data", "panel.csv"), "date,btc_price\n2026-12-15,1\n2026-12-16,2\n")
        write(os.path.join(self.root, "results", "2026-12-15_regime-daily-digest.json"),
              json.dumps({"heat": 0.1, "zone": "middle"}))
        self.patch.set(wdd, "heat_score", lambda panel: frame)
        self.patch.set(wdd, "confirmations", lambda: {"file_rows": 0})
        with contextlib.redirect_stdout(io.StringIO()):
            wdd.main()
        payload = self.check_common()
        self.assertEqual((payload["prior_file"], payload["heat_prior"], payload["zone_changed"]),
                         (os.path.join("results", "2026-12-15_regime-daily-digest.json"), 0.1, True))
        self.assertIn(payload["prior_file"], self.written["inputs"])


if __name__ == "__main__":
    unittest.main()
