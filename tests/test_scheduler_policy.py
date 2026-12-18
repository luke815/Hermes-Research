"""Scheduler policy: how often a job runs and how often the health check posts.

A failing daily job used to re-run every minute until its hour ended (macro_pull
9 times, a throttled refresh against the same key), and a long job ahead of it
could push it past the hour with no record. The health post compared full text,
so an hourly heartbeat age made every run a change and unchanged text went out
again every 6 hours. These tests pin the replacement: args, ok and done codes, a
retry window with capped, spaced attempts, and a keyed post-on-change policy.
"""

import io
import json
import os
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import scheduler  # noqa: E402

REAL_POST = scheduler.post  # Base patches post for every test


def at(hhmm, day=10):
    hour, minute = hhmm.split(":")
    return datetime(2026, 12, day, int(hour), int(minute), tzinfo=timezone.utc)


def minutes(start, end):
    now = start
    while now < end:
        yield now
        now += timedelta(minutes=1)


def job_named(name):
    return next(j for j in scheduler.JOBS if j["name"] == name)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        os.makedirs(os.path.join(self.root, "results"))
        os.makedirs(os.path.join(self.root, "scripts"))
        self.patch(scheduler, "ROOT", self.root)
        self.patch(scheduler, "RESULTS", os.path.join(self.root, "results"))
        self.patch(scheduler, "UNWRITTEN", {})
        self.posts = []
        self.patch(scheduler, "post", lambda text: self.posts.append(text) or {"posted": True})
        stub = types.SimpleNamespace(stall_check=lambda: "- A1. stub")
        p = mock.patch.dict(sys.modules, {"hourly_health": stub})
        p.start()
        self.addCleanup(p.stop)

    def patch(self, target, name, value):
        p = mock.patch.object(target, name, value)
        p.start()
        self.addCleanup(p.stop)

    def fake_exits(self, *codes):
        """subprocess.run stand-in: returns the codes in turn (the last one repeats) and records each call."""
        self.calls = []

        def run(argv, **kwargs):
            self.calls.append({"argv": argv, "now": self.now, **kwargs})
            code = codes[min(len(self.calls), len(codes)) - 1]
            return types.SimpleNamespace(returncode=code, stdout=f"exit {code}\n", stderr="")
        self.patch(scheduler.subprocess, "run", run)

    def only(self, *jobs):
        self.patch(scheduler, "JOBS", list(jobs))
        for job in jobs:
            if job["script"]:
                path = os.path.join(self.root, job["script"])
                os.makedirs(os.path.dirname(path), exist_ok=True)
                open(path, "w").close()

    def drive(self, start, end, errors=None):
        for now in minutes(start, end):
            self.now = now
            try:
                scheduler.run_due(now)
            except OSError as exc:  # run_loop logs it as a cycle error and runs the next minute
                if errors is None:
                    raise
                errors.append(exc)

    def saved(self, job, now):
        return scheduler.read_record(job, now)


class Jobs(Base):
    def test_args_reach_the_command(self):
        job = job_named("daily_refresh")
        self.assertEqual(job["script"], "scripts/refresh_coinalyze.py")
        self.assertEqual(job["args"], ["--deadline", "780"])
        self.assertEqual(job["timeout"], 900)
        self.only(job)
        self.fake_exits(0)
        self.drive(at("05:30"), at("05:31"))
        self.assertEqual(len(self.calls), 1)
        call = self.calls[0]
        self.assertEqual(call["argv"], [scheduler.PY, "scripts/refresh_coinalyze.py", "--deadline", "780"])
        self.assertIs(call["env"], scheduler.ENV)
        self.assertEqual(call["cwd"], self.root)
        self.assertEqual(call["timeout"], 900)
        self.assertTrue(self.saved(job, at("05:30"))["result"]["ok"])

    def test_exit_75_closes_the_refresh_slot(self):
        # Work left after the deadline or a vendor 429: recover's catch-up retries it. Re-running it here every
        # minute against a throttled key is what must stop.
        job = job_named("daily_refresh")
        self.only(job)
        self.fake_exits(75)
        self.drive(at("05:30"), at("09:00"))
        self.assertEqual(len(self.calls), 1)
        rec = self.saved(job, at("05:30"))
        self.assertEqual(rec["result"]["exit"], 75)
        self.assertFalse(rec["result"]["ok"])
        self.assertTrue(scheduler.already_ran(job, at("05:31")))
        self.assertIn("final", rec)
        lines = scheduler.failed_jobs(at("09:05"))
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("daily_refresh: exit 75"))
        self.assertEqual(scheduler.problem_key(lines[0]), "daily_refresh: failed")

    def test_macro_pull_exit_2_is_ok(self):
        job = job_named("macro_pull")
        self.only(job)
        self.fake_exits(2)
        self.drive(at("06:51"), at("09:00"))
        self.assertEqual(len(self.calls), 1)
        rec = self.saved(job, at("06:51"))
        self.assertTrue(rec["result"]["ok"])
        self.assertNotIn("final", rec)
        self.assertEqual(scheduler.failed_jobs(at("09:05")), [])

    def test_heat_stats_exit_3_is_ok(self):
        job = job_named("heat_stats")
        self.only(job)
        self.fake_exits(3)
        self.drive(at("06:45"), at("07:00"))
        self.assertEqual(len(self.calls), 1)
        self.assertTrue(self.saved(job, at("06:45"))["result"]["ok"])

    def test_a_failing_job_runs_at_most_three_times_inside_its_window(self):
        job = {"name": "flaky", "at": "06:51", "script": "scripts/flaky.py"}
        self.only(job)
        self.fake_exits(1)
        self.drive(at("06:00"), at("11:00"))
        times = [c["now"] for c in self.calls]
        self.assertEqual(len(times), 3)
        self.assertEqual(times[0], at("06:51"))
        self.assertTrue(all(at("06:51") <= t < at("08:51") for t in times))
        self.assertTrue(all(b - a >= timedelta(minutes=5) for a, b in zip(times, times[1:])))
        rec = self.saved(job, at("06:51"))
        self.assertEqual(rec["attempts"], 3)
        self.assertEqual(rec["last_attempt"], times[-1].strftime("%Y-%m-%dT%H:%M:%SZ"))
        self.assertIn("08:51", rec["final"])
        self.assertIn("3 attempt(s) without a clean run", rec["final"])

    def test_a_retry_that_succeeds_clears_the_failure(self):
        job = {"name": "flaky", "at": "06:51", "script": "scripts/flaky.py"}
        self.only(job)
        self.fake_exits(1, 0)
        self.drive(at("06:51"), at("06:56"))
        self.assertEqual(len(self.calls), 1)
        self.assertEqual([ln.split(":")[0] for ln in scheduler.failed_jobs(at("06:55"))], ["flaky"])
        self.drive(at("06:56"), at("09:00"))
        self.assertEqual(len(self.calls), 2)
        self.assertNotIn("final", self.saved(job, at("06:51")))
        self.assertEqual(scheduler.failed_jobs(at("09:05")), [])

    def test_a_long_job_ahead_does_not_cost_the_day(self):
        # A 40-minute snapshot at 06:30 used to push 06:45-06:51 jobs past 07:00, and the same-hour rule then
        # skipped them with no record. The window keeps them due until two hours after their minute.
        job = job_named("macro_pull")
        self.assertFalse(scheduler.due(job, at("06:50")))
        self.assertTrue(scheduler.due(job, at("07:30")))
        self.assertTrue(scheduler.due(job, at("08:50")))
        self.assertFalse(scheduler.due(job, at("08:51")))

    def test_a_window_without_an_attempt_gets_a_final_record(self):
        job = {"name": "flaky", "at": "06:51", "script": "scripts/flaky.py"}
        self.only(job)
        self.fake_exits(0)
        scheduler.record(job, at("06:51", day=7), {"exit": 0, "ok": True, "tail": ""})  # it was here before today
        self.drive(at("09:00"), at("09:05"))
        self.assertEqual(self.calls, [])
        rec = self.saved(job, at("09:00"))
        self.assertEqual(rec["attempts"], 0)
        self.assertIn("without an attempt", rec["final"])
        self.assertTrue(scheduler.failed_jobs(at("09:05"))[0].startswith("flaky: "))

    def test_a_job_that_is_new_today_has_not_missed_its_window(self):
        # merged in the afternoon: universe_refresh (04:12) was posted as a failure of a morning it was not here for
        job = job_named("universe_refresh")
        self.only(job)
        self.fake_exits(0)
        self.drive(at("19:00"), at("19:05"))
        self.assertEqual(self.calls, [])
        rec = self.saved(job, at("19:00"))
        self.assertEqual((rec["attempts"], rec["result"]["skipped"]), (0, "first day"))
        self.assertIn("without an attempt", rec["final"])
        self.assertEqual(scheduler.failed_jobs(at("19:05")), [])
        # the next day it has been here all along: a window it misses then is a failure
        self.drive(at("09:00", day=11), at("09:05", day=11))
        self.assertTrue(scheduler.failed_jobs(at("09:05", day=11))[0].startswith("universe_refresh: exit None, window "))

    def test_a_closing_window_leaves_a_foreign_file_alone(self):
        # laevitas_snapshot.py writes results/<day>_laevitas_snapshot.json itself. A run of it outside the
        # scheduler must not be overwritten by a 'not run' record when the window closes.
        job = job_named("laevitas_snapshot")
        self.only(job)
        self.fake_exits(0)
        path = scheduler.record_path(job, at("10:00"))
        own = {"day": "2026-12-10", "pairs": 4, "written": [], "failed": []}
        with open(path, "w") as fh:
            json.dump(own, fh)
        self.drive(at("10:00"), at("10:05"))
        with open(path) as fh:
            self.assertEqual(json.load(fh), own)
        self.assertEqual(self.calls, [])

    def test_a_daily_failure_is_one_key_until_a_clean_run(self):
        job = {"name": "flaky", "at": "06:51", "script": "scripts/flaky.py"}
        self.only(job)
        self.fake_exits(1)
        self.drive(at("06:51"), at("09:00"))
        keys = {scheduler.problem_key(ln) for hour in (7, 8, 9, 23) for ln in
                scheduler.failed_jobs(at(f"{hour:02d}:05"))}
        self.assertEqual(keys, {"flaky: failed"})
        # before today's window, yesterday's record still stands
        self.assertEqual(len(scheduler.failed_jobs(at("05:05", day=11))), 1)
        self.fake_exits(0)
        self.drive(at("06:51", day=11), at("06:52", day=11))
        self.assertEqual(scheduler.failed_jobs(at("07:05", day=11)), [])

    def test_an_hourly_failure_is_read_from_the_previous_hour(self):
        job = job_named("intraday_backfill")
        self.only(job)
        self.fake_exits(1)
        self.drive(at("05:15"), at("05:16"))
        self.assertEqual(scheduler.failed_jobs(at("05:20")), [])
        lines = scheduler.failed_jobs(at("06:05"))
        self.assertEqual([scheduler.problem_key(ln) for ln in lines], ["intraday_backfill: failed"])
        self.assertFalse(scheduler.already_ran(job, at("06:15")))

    def test_an_hour_without_a_slot_clears_nothing(self):
        # a 40-minute snapshot at 06:30 takes the 06:35 slot. Read as a clean run, that hour posted a failure that went on
        # as cleared at 07:05 and as new at 08:05, every day
        job = job_named("panel_xs_funding")
        self.only(job)
        self.fake_exits(1)
        for hour in (5, 7):
            self.drive(at(f"{hour:02d}:35"), at(f"{hour:02d}:36"))
        for hour in (6, 7, 8):
            self.send_failed(at(f"{hour:02d}:05"))
        self.assertEqual(len(self.posts), 1, self.posts)
        self.fake_exits(0)
        self.drive(at("08:35"), at("08:36"))
        self.send_failed(at("10:05"))  # 09 had no slot either, and the last run was clean
        self.assertEqual(self.posts[1:], ["health cleared: panel_xs_funding: failed"])
        self.assertEqual(scheduler.failed_jobs(at("07:40", day=12)), [])

    def test_a_failure_of_days_ago_is_not_the_last_record(self):
        job = job_named("panel_xs_funding")
        self.only(job)
        self.fake_exits(1)
        self.drive(at("05:35"), at("05:36"))
        self.assertEqual(len(scheduler.failed_jobs(at("05:05", day=11))), 1)
        self.assertEqual(scheduler.failed_jobs(at("06:05", day=11)), [])  # the scheduler was down for a day

    def send_failed(self, now):
        scheduler.post_on_change(scheduler.failed_jobs(now), now)

    def test_a_puller_skipped_for_recover_closes_the_slot(self):
        import fcntl
        job = job_named("macro_pull")
        self.only(job)
        self.fake_exits(1)
        os.makedirs(os.path.join(self.root, "ops", "locks"))
        with open(os.path.join(self.root, "ops", "locks", "recover.lock"), "a+") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.drive(at("06:51"), at("06:52"))
        self.drive(at("06:52"), at("09:00"))
        self.assertEqual(self.calls, [])
        rec = self.saved(job, at("06:51"))
        self.assertTrue(rec["result"]["ok"])
        self.assertTrue(scheduler.already_ran(job, at("06:52")))
        self.assertNotIn("final", rec)
        self.assertEqual(scheduler.failed_jobs(at("09:05")), [])

    def test_a_full_disk_keeps_the_cap_and_does_not_repost(self):
        # A record write that fails used to leave the slot looking unrun: the job re-ran every minute of its
        # window (120 runs) and the health post went out every minute of the hour (2026-11-29 filled the disk).
        import errno
        flaky = {"name": "flaky", "at": "06:51", "script": "scripts/flaky.py"}
        self.only(flaky, job_named("health"))
        self.patch(scheduler, "health", lambda now: {"problems": ["x broke"]})
        self.fake_exits(1)
        real_write = scheduler.write_json

        def full(path, payload):
            raise OSError(errno.ENOSPC, "No space left on device")
        self.patch(scheduler, "write_json", full)
        errors = []
        self.drive(at("06:00"), at("09:00"), errors)
        self.assertTrue(errors)  # still a cycle error each time a write fails, as before
        times = [c["now"] for c in self.calls]
        self.assertEqual(len(times), 3)
        self.assertTrue(all(b - a >= timedelta(minutes=5) for a, b in zip(times, times[1:])))
        self.assertEqual(self.posts, ["health new: x broke"])
        self.assertEqual(os.listdir(os.path.join(self.root, "results")), [])
        # room again: the next minute writes what was held, and nothing runs or posts again
        self.patch(scheduler, "write_json", real_write)
        self.drive(at("09:00"), at("09:01"))
        self.assertEqual(scheduler.UNWRITTEN, {})
        with open(scheduler.record_path(flaky, at("09:00"))) as fh:
            rec = json.load(fh)
        self.assertEqual(rec["attempts"], 3)
        self.assertIn("final", rec)
        with open(os.path.join(self.root, "ops", "health_last.json")) as fh:
            self.assertEqual(json.load(fh)["keys"], ["x broke"])
        self.drive(at("09:01"), at("10:30"))
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(self.posts, ["health new: x broke"])


class HealthPolicy(Base):
    STANDING = ["done_check: A1 Done without a passing check",
                "data/panel_xs: 1 files shrank since the last manifest, e.g. binance_CAKEUSDT.csv"]

    def send(self, problems, now):
        return scheduler.post_on_change(problems, now)

    def test_an_unchanged_set_posts_once(self):
        start = at("08:05")
        for hour in range(25):
            self.send(self.STANDING, start + timedelta(hours=hour))
        self.assertEqual(len(self.posts), 1)
        self.assertTrue(self.posts[0].startswith("health new: "))

    def test_a_heartbeat_age_change_alone_does_not_post(self):
        first = self.STANDING + ["supervisor heartbeat 412s old", "hosted live.json 23 min behind",
                                 "claim A1 by hermes expired 1.25h ago without release",
                                 "data loss recorded: 2026-12-10T03:00:00Z swap data/panel_xs: removed 1, shrunk 0, "
                                 "rewritten 0; test"]
        later = self.STANDING + ["supervisor heartbeat 3999s old", "hosted live.json 81 min behind",
                                 "claim A1 by hermes expired 2.25h ago without release",
                                 "data loss recorded: 2026-12-10T04:00:00Z swap data/panel_xs: removed 1, shrunk 0, "
                                 "rewritten 0; test"]
        self.send(first, at("08:05"))
        result = self.send(later, at("09:05"))
        self.assertEqual(len(self.posts), 1)
        self.assertEqual(result["reason"], "unchanged")
        self.send(self.STANDING + ["hosted live.json unreadable: <urlopen error timed out>"], at("10:05"))
        result = self.send(self.STANDING + ["hosted live.json unreadable: HTTP Error 503: Service Unavailable"],
                           at("11:05"))
        self.assertEqual(len(self.posts), 2)  # 10:05: the unreadable line is new, the other four cleared
        self.assertEqual(result["reason"], "unchanged")

    def test_a_new_line_posts_only_the_new_line(self):
        self.send(self.STANDING, at("08:05"))
        self.send(self.STANDING + ["live heartbeat unreadable"], at("09:05"))
        self.assertEqual(self.posts[-1], "health new: live heartbeat unreadable (+2 standing)")

    def test_a_count_change_is_a_new_line(self):
        self.send(self.STANDING, at("08:05"))
        worse = [self.STANDING[0], self.STANDING[1].replace("1 files", "3 files")]
        self.send(worse, at("09:05"))
        self.assertEqual(len(self.posts), 2)
        self.assertIn("3 files shrank", self.posts[-1])

    def test_a_cleared_line_posts_cleared(self):
        self.send(self.STANDING, at("08:05"))
        self.send(self.STANDING[:1], at("09:05"))
        self.assertEqual(self.posts[-1], f"health cleared: {self.STANDING[1]} (1 standing)")
        self.send([], at("10:05"))
        self.assertEqual(self.posts[-1], f"health cleared: {self.STANDING[0]}")
        self.send([], at("11:05"))
        self.assertEqual(len(self.posts), 3)

    def test_a_failed_job_line_is_keyed_by_job(self):
        self.send(["macro_pull: exit 1, 1 attempt(s): boom"], at("06:55"))
        self.send(["macro_pull: exit 1, window 06:51-08:51 closed after 3 attempt(s) without a clean run: bang"],
                  at("07:05"))
        self.assertEqual(len(self.posts), 1)

    def test_the_daily_reminder_posts_once_a_day(self):
        self.send(self.STANDING, at("06:05"))
        daily = []
        for now in (at("06:05") + timedelta(hours=h) for h in range(1, 3 * 24)):
            before = len(self.posts)
            self.send(self.STANDING, now)
            if len(self.posts) > before:
                daily.append((now, self.posts[-1]))
        # day 10: the 06:05 'new' post carried the whole list, so 07:05 does not repeat it
        self.assertEqual([n for n, _ in daily], [at("07:05", day=11), at("07:05", day=12)])
        self.assertTrue(all(text.startswith("health daily: 2 standing: ") for _, text in daily))

    def test_a_failed_post_is_tried_again_next_hour(self):
        def down(text):
            raise RuntimeError("telegram down")
        with mock.patch.object(scheduler, "post", down):
            result = self.send(self.STANDING, at("08:05"))
        self.assertIn("telegram down", result["error"])
        self.assertFalse(os.path.exists(os.path.join(self.root, "ops", "health_last.json")))
        self.send(self.STANDING, at("09:05"))
        self.assertEqual(len(self.posts), 1)
        with open(os.path.join(self.root, "ops", "health_last.json")) as fh:
            state = json.load(fh)
        self.assertEqual(state["keys"], sorted(self.STANDING))

    def test_post_raising_still_records_the_slot(self):
        job = job_named("health")
        self.only(job)
        checks = []
        self.patch(scheduler, "health", lambda now: checks.append(now) or {"problems": ["x broke"]})

        def down(text):
            raise RuntimeError("telegram down")
        self.patch(scheduler, "post", down)
        self.drive(at("08:05"), at("08:30"))
        self.assertEqual(len(checks), 1)
        rec = self.saved(job, at("08:05"))
        self.assertTrue(rec["result"]["ok"])
        self.assertIn("telegram down", rec["result"]["post"]["error"])
        self.assertEqual(rec["result"]["stall"], "- A1. stub")

    def test_a_bad_state_file_still_records_the_slot(self):
        # A hand-edited ops/health_last.json that post_on_change cannot read must not leave the slot open, or the
        # audit and the panel_xs hash re-run every minute of the hour.
        job = job_named("health")
        self.only(job)
        checks = []
        self.patch(scheduler, "health", lambda now: checks.append(now) or {"problems": ["x broke"]})
        os.makedirs(os.path.join(self.root, "ops"))
        with open(os.path.join(self.root, "ops", "health_last.json"), "w") as fh:
            json.dump({"keys": ["x broke"], "full_keys": ["x broke"], "full_ts": "yesterday"}, fh)
        self.drive(at("08:05"), at("08:30"))
        self.assertEqual(len(checks), 1)
        rec = self.saved(job, at("08:05"))
        self.assertIn("ValueError", rec["result"]["post"]["error"])
        self.assertEqual(rec["result"]["stall"], "- A1. stub")

    def test_post_keeps_the_token_out_of_its_error(self):
        # The send URL carries the token, and the health record keeps the error text.
        def fake_open(path, *args, **kwargs):
            return io.StringIO('TELEGRAM_BOT_TOKEN="abc123secret"\n')

        def refuse(url, **kwargs):
            raise ValueError(f"cannot open {url}")
        with mock.patch.dict(scheduler.__dict__, {"open": fake_open}), \
                mock.patch.object(scheduler.urllib.request, "urlopen", refuse):
            with self.assertRaises(RuntimeError) as caught:
                REAL_POST("hello")
        self.assertNotIn("abc123secret", str(caught.exception))
        self.assertIn("<token>", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
