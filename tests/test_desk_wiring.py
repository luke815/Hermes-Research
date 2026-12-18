"""The paper desk and the LS2 study in the box's machinery: the one scheduler loop, the health check's lines, what recover.py
runs and commits, what git ignores, the pushes and the inbox (2026-12-17).

The loop is run against a clock that each job moves by the time it takes. Git runs in temporary repositories with a bare
origin beside them; nothing reaches the network, and no script of the desk or the study is started here.
"""

import contextlib
import fnmatch
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
for path in (REPO, REPO / "scripts", HERE):
    sys.path.insert(0, str(path))

import desk_run  # noqa: E402
import inbox_commands  # noqa: E402
import inbox_lib  # noqa: E402
import ls2_run  # noqa: E402
import push  # noqa: E402
import recover  # noqa: E402
import repair_git  # noqa: E402
import scheduler  # noqa: E402
from regime_tester import results_io  # noqa: E402
from test_scheduler_policy import Base, job_named  # noqa: E402

# every job of main and of the live baskets' branch (ls_live, 2026-12-17), in their order
BEFORE = ["universe_refresh", "daily_refresh", "laevitas_refresh", "rerank", "laevitas_snapshot", "derivatives_key", "heat_stats",
          "risk_state", "macro_pull", "ls_live", "intraday_backfill", "refill_panel_xs", "panel_xs_funding", "panel_xs_long",
          "health"]


def git(repo, *args, check=True):
    got = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=str(repo), capture_output=True, text=True)
    if check and got.returncode:
        raise AssertionError(f"git {args}: {got.stderr}")
    return got.stdout.strip()


def at(day, hhmm="00:00"):
    return datetime.fromisoformat(f"{day}T{hhmm}:00+00:00")


class TheJobs(unittest.TestCase):
    def test_the_two_jobs_and_every_job_that_was_there(self):
        names = [job["name"] for job in scheduler.JOBS]
        self.assertEqual([name for name in names if name not in ("ls2_study", "desk")], BEFORE)
        study, desk = job_named("ls2_study"), job_named("desk")
        self.assertEqual([study[k] for k in ("at", "script", "args", "timeout", "ok_codes", "attempts")],
                         ["02:12", "scripts/ls2_run.py", ["--stage", "auto"], 2400, [0, 75], 1])
        self.assertEqual([desk[k] for k in ("at", "script", "timeout", "ok_codes", "done_codes", "standing")],
                         [":50", "scripts/desk_run.py", 900, [0, 75], [2, 3], desk_run.STANDING])
        self.assertEqual(study["page"], ls2_run.KEY)
        self.assertEqual(names[-2:], ["desk", "health"])  # after the hour's data jobs, and reported on by the next health run
        for job in (study, desk):
            self.assertTrue((REPO / job["script"]).is_file())
            self.assertIn(f"{job['at']}", scheduler.__doc__)

    def test_no_two_jobs_start_in_the_same_minute(self):
        # the merge of 2026-12-18 put ls_live at :10, where ls2_study (02:10) and universe_refresh (04:10) started, beside
        # the desk's :50 (risk_state, 06:50) and panel_xs_funding's :35 (laevitas_refresh, 05:35): each daily job moved two
        # minutes, so each job runs at its own time and none queues behind another due with it
        starts = {}
        for job in scheduler.JOBS:
            hours = [h for h in range(24) if h not in job.get("not_hours", ())] if scheduler.hourly(job) else \
                [int(job["at"][:2])]
            for hour in hours:
                starts.setdefault(f"{hour:02d}:{job['at'][-2:]}", []).append(job["name"])
        self.assertEqual({minute: names for minute, names in starts.items() if len(names) > 1}, {})
        self.assertEqual([job_named(n)["at"] for n in ("ls2_study", "universe_refresh", "laevitas_refresh", "risk_state",
                                                       "ls_live", "desk")],
                         ["02:12", "04:12", "05:37", "06:48", ":10", ":50"])
        slot = '"name": "risk_state", "at": "06:48", "script": "scripts/score_r2.py"'
        self.assertIn(slot, (REPO / "scripts" / "scheduler.py").read_text())  # what score_r2.py records as its slot
        self.assertIn(slot, (REPO / "scripts" / "score_r2.py").read_text())

    def test_the_long_history_job_is_the_third(self):
        long = job_named("panel_xs_long")
        self.assertEqual((long["at"], long["not_hours"], long["standing"]), (":45", (5, 6, 7), "ops/panel_xs_long_refused.json"))


class TheOneLoop(Base):
    """Every job has its time, the loop has one hand, and what comes late still has to come."""
    USUAL = {"intraday_backfill": 240, "refill_panel_xs": 45, "panel_xs_funding": 430, "panel_xs_long": 480, "desk": 60,
             "laevitas_snapshot": 2100, "daily_refresh": 780, "universe_refresh": 120}

    def week_day(self, day, times=None):
        """[(job, its start)] of one UTC day. times: seconds a job takes, by name."""
        ran, clock, times = [], [at(day)], {**self.USUAL, "ls2_study": 5, **(times or {})}
        by_script = {job["script"]: job["name"] for job in scheduler.JOBS}

        def run_script(script, timeout=600, args=(), ok_codes=(0,)):
            name = by_script[script]
            ran.append((name, clock[0]))
            clock[0] += timedelta(seconds=min(times.get(name, 30), timeout))
            return {"exit": 0, "ok": True, "tail": ""} if times.get(name, 30) <= timeout else {
                "exit": None, "ok": False, "tail": f"timeout after {timeout}s: "}

        def health(now):
            ran.append(("health", clock[0]))
            return {"problems": []}
        with mock.patch.object(scheduler, "run_script", run_script), mock.patch.object(scheduler, "health", health):
            while clock[0] < at(day) + timedelta(days=1):
                scheduler.run_due(clock[0].replace(second=0, microsecond=0))
                clock[0] += timedelta(seconds=60)
        return ran

    def starts(self, ran, name):
        return [f"{when:%H:%M}" for job, when in ran if job == name]

    def test_a_tuesday_on_which_the_study_takes_its_whole_time(self):
        for name, seconds in (("a night of waiting", 5), ("the gates or the score", 2399), ("a run that never ends", 99999)):
            shutil.rmtree(os.path.join(self.root, "results"))
            os.makedirs(os.path.join(self.root, "results"))
            ran = self.week_day("2026-12-22", {"ls2_study": seconds})
            self.assertEqual(self.starts(ran, "ls2_study"), ["02:12"], name)  # once a night, also when it is killed
            desk = self.starts(ran, "desk")
            self.assertGreaterEqual(len(desk), 22, (name, desk))
            self.assertEqual(desk[:2], ["00:54", "01:54"], name)  # both before the study starts: the board's list is frozen by then
            self.assertTrue(any("02:50" <= start <= "03:40" for start in desk), (name, desk))
            self.assertGreaterEqual(len([s for s in desk if s >= "16:00"]), 7)  # and after the hour from which it makes do
            for job in scheduler.JOBS:  # nothing that runs once a day is crowded out of its window
                if not scheduler.hourly(job):
                    self.assertEqual(len(self.starts(ran, job["name"])), 1, (name, job["name"]))
            first = self.starts(ran, "universe_refresh")[0]
            self.assertLess(first, "04:30", name)

    def test_the_longest_night_of_all(self):
        """Every hourly job at its own limit as well, so that one round takes more than an hour and most hours have no desk run:
        the list can still be taken before the 06:35 refresh, and hours before its close from 16:00 on.

        Before ls_live's :10 slot came in (2026-12-18) this night also had a desk run before the study (02:20). With its 300
        seconds in every round no order or minute of the jobs keeps one, for any ls_live timeout from 60 to 300 s (simulated
        on 2026-12-18): which hours the desk's ten minutes are reached in is the phase of an overloaded loop. What stands
        behind it is the 06:35 refresh, which runs the board and the desk itself, and the make-do from 16:00."""
        limits = {job["name"]: job.get("timeout", 600) for job in scheduler.JOBS if scheduler.hourly(job)}
        ran = self.week_day("2026-12-22", {**limits, "ls2_study": 2400})
        desk = self.starts(ran, "desk")
        self.assertTrue([s for s in desk if s < "06:35"] and [s for s in desk if "16:00" <= s < "24:00"], desk)

    def test_a_first_day_that_begins_in_the_afternoon(self):
        self.only(job_named("ls2_study"))
        self.fake_exits(75)
        self.drive(at("2026-12-19", "15:00"), at("2026-12-19", "15:02"))
        self.assertEqual(self.calls, [])
        self.assertEqual(scheduler.failed_jobs(at("2026-12-19", "16:05")), [])


class TheHealthLines(Base):
    def night(self, day, code, said, page=None):
        """One night of the study: its exit and what it printed, and the key it left."""
        if page is not None:
            path = os.path.join(self.root, ls2_run.KEY)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as handle:
                json.dump({"schema": 1, **page}, handle)
        self.now = at(day, "02:12")

        def run(argv, **kwargs):
            return types.SimpleNamespace(returncode=code, stdout=said, stderr="")
        with mock.patch.object(scheduler.subprocess, "run", run):
            scheduler.run_due(self.now)
        for hours in (3, 8, 23):
            now = at(day, f"{hours:02d}:05")
            scheduler.post_on_change(scheduler.failed_jobs(now), now)

    def setUp(self):
        super().setUp()
        self.only(job_named("ls2_study"), job_named("desk"))

    def test_before_the_store_is_complete_nothing_is_said(self):
        for day in ("2026-12-18", "2026-12-19", "2026-12-20"):
            self.night(day, 75, "SUMMARY ls2 auto: waiting: the store has no finished round\n",
                       {"stage": "data", "gates": [], "data": {"done": 400, "total": 820}})
        self.assertEqual(self.posts, [])

    def test_a_store_that_is_refused_is_said_once_although_the_exit_is_75(self):
        page = {"stage": "data", "gates": [{"name": "Data", "ok": False, "detail": "LUNAUSDT is missing"}]}
        self.night("2026-12-20", 75, "SUMMARY ls2 auto 2026-12-20: waiting: LUNAUSDT is missing\n", page)
        self.assertEqual(self.posts, ["health new: ls2_study: store refused: Data: LUNAUSDT is missing"])
        page["gates"][0]["detail"] = "LUNAUSDT is missing; AAUSDT has 3 days less than it had"  # the text may change every night
        for day in ("2026-12-21", "2026-12-22"):
            self.night(day, 75, "SUMMARY ls2 auto: waiting: ...\n", page)
        self.assertEqual([p.split(":")[0] for p in self.posts[1:]], ["health daily"] * 2)
        self.night("2026-12-23", 0, "SUMMARY ls2 gates 2026-12-23: passed\n", {"stage": "gates_passed", "gates": [
            {"name": "Data", "ok": True, "detail": ""}]})
        self.assertEqual(self.posts[-1], "health cleared: ls2_study: store refused")

    def test_gates_that_failed_are_one_line_whatever_the_next_nights_say(self):
        page = {"stage": "gates_failed", "gates": [{"name": "Data", "ok": True, "detail": "fine"}, {
            "name": "Placebo", "ok": False, "detail": "11.2% of the random rankings are beyond 1.96"}]}
        for day, code, said in (("2026-12-20", 1, "FAIL Placebo\nSUMMARY ls2 gates 2026-12-20: FAILED, 310 weeks\n"),
                                ("2026-12-21", 1, "SUMMARY ls2 2026-12-21: no verdict, the gates failed in results/x.json\n"),
                                ("2026-12-22", 75, "SUMMARY ls2 auto 2026-12-22: waiting: the weekly round is under way\n"),
                                ("2026-12-23", 1, "SUMMARY ls2 2026-12-23: no verdict, the gates failed in results/x.json\n")):
            self.night(day, code, said, page)
        self.assertEqual(self.posts[0], "health new: ls2_study: gates failed: Placebo: 11.2% of the random rankings are beyond 1.96")
        self.assertEqual([p.split(":")[0] for p in self.posts[1:]], ["health daily"] * 3)
        self.night("2026-12-24", 1, "Traceback (most recent call last):\nMemoryError\n", page)  # something else on top
        self.assertIn("health new: ls2_study: exit 1, 1 attempt(s): Traceback (most recent call last):\nMemoryError\n (+1 standing)",
                      self.posts)

    def test_a_score_that_waits_after_the_gates_passed_is_not_kept_quiet(self):
        page = {"stage": "gates_passed", "gates": [{"name": "Data", "ok": True, "detail": "fine"}]}
        self.night("2026-12-20", 0, "SUMMARY ls2 gates 2026-12-20: passed, 310 weeks; results/x.json\n", page)
        self.night("2026-12-21", 75, "SUMMARY ls2 2026-12-21: another run holds ops/locks/ls2.lock\n", page)
        self.assertEqual(self.posts, [])
        for day in ("2026-12-22", "2026-12-23"):
            self.night(day, 75, f"SUMMARY ls2 auto {day}: waiting: AAUSDT: refused by the puller: closes differ\n", page)
        self.assertEqual(self.posts[0], "health new: ls2_study: score waits: AAUSDT: refused by the puller: closes differ")
        self.assertEqual([p.split(":")[0] for p in self.posts[1:]], ["health daily"])
        self.night("2026-12-24", 0, "SUMMARY ls2 score 2026-12-24: ...\n", {"stage": "scored", "gates": page["gates"]})
        self.assertEqual(self.posts[-1], "health cleared: ls2_study: score waits")

    def test_a_refusal_is_said_by_its_reason_not_by_its_last_words(self):
        line = ("REFUSED ls2 auto 2026-12-25: neither the page nor the desk uses the score record: results/2026-12-24_ls2_score.json "
                "does not verify: no matching line in ops/results_ledger.jsonl. All else about it holds; after a crash or a lost "
                "ledger this line belongs at the end of that file: " + json.dumps({"path": "x" * 40, "payload_sha256": "0" * 64}))
        page = {"stage": "gates_passed", "gates": []}
        for day in ("2026-12-25", "2026-12-26"):
            self.night(day, 3, line + "\n", page)
        self.assertEqual(self.posts[0], f"health new: ls2_study: exit 3, 1 attempt(s): {line[:200]}")
        self.assertIn("does not verify", self.posts[0])
        self.assertTrue(self.posts[1].startswith("health daily"), self.posts)
        self.assertEqual(len(self.posts), 2)

    def test_the_desks_faults_stand_by_name(self):
        def hour(when, code, said, stands):
            path = os.path.join(self.root, desk_run.STANDING)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as handle:
                json.dump(stands, handle)
            calls = []

            def run(argv, **kwargs):
                calls.append(argv)
                return types.SimpleNamespace(returncode=code, stdout=said, stderr="")
            with mock.patch.object(scheduler.subprocess, "run", run):
                for minute in range(50, 60):
                    scheduler.run_due(when + timedelta(minutes=minute))
            self.assertEqual(len(calls), 1)  # a fault that waits for a person is not tried three times an hour
            then = when + timedelta(minutes=65)
            scheduler.post_on_change(scheduler.failed_jobs(then), then)
        config = {"config": {"why": "ops/desk.json cannot be used: brake_pct cannot be '10'", "since": "2026-12-22"}}
        late = {"list": {"why": "none yet for 2026-12-21, to be entered at 24:00 UTC: it waits", "since": "2026-12-22"}}
        start = at("2026-12-22", "08:00")
        hour(start, 2, "DESK-CONFIG brake_pct cannot be '10'\nDESK 2026-12-21: waiting, rule None\n", config)
        self.assertEqual(self.posts, ["health new: desk: config refused since 2026-12-22: ops/desk.json cannot be used: "
                                      "brake_pct cannot be '10'"])
        hour(start + timedelta(hours=1), 2, "DESK-CONFIG brake_pct cannot be '10'\n", config)
        self.assertEqual(len(self.posts), 1)
        hour(start + timedelta(hours=9), 2, "DESK-LATE\n", {**config, **late})
        self.assertEqual(self.posts[-1], "health new: desk: list refused since 2026-12-22: none yet for 2026-12-21, to be entered at "
                                         "24:00 UTC: it waits (+1 standing)")
        hour(start + timedelta(hours=10), 0, "DESK 2026-12-21: waiting, rule ALT_LS\n", {})
        self.assertEqual(self.posts[-1], "health cleared: desk: config refused; desk: list refused")

    def test_a_failure_without_a_standing_file_is_still_told(self):
        for code, said, want in ((3, "DESK-REFUSED OSError: No space left on device. The book was not written\n",
                                  "desk: exit 3, 1 attempt(s): DESK-REFUSED OSError: No space left on device. The book was not "
                                  "written"),
                                 (1, "Traceback\nMemoryError\n", "desk: exit 1, 1 attempt(s): Traceback\nMemoryError\n")):
            self.now = at("2026-12-22", "09:50")
            for name in os.listdir(os.path.join(self.root, "results")):
                os.remove(os.path.join(self.root, "results", name))
            with mock.patch.object(scheduler.subprocess, "run",
                                   lambda argv, code=code, said=said, **kw: types.SimpleNamespace(returncode=code, stdout=said, stderr="")):
                scheduler.run_due(self.now)
            self.assertEqual(scheduler.failed_jobs(at("2026-12-22", "10:05")), [want])
            self.assertEqual(scheduler.problem_key(want), "desk: failed")


class TheFiles(unittest.TestCase):
    """What recover commits. The checkout has the repository's own .gitignore, with its line for every CSV."""
    CSVS = ("results/ls2_ledger.csv", "results/desk_trades.csv", "results/desk_positions.csv", "results/desk_nav.csv")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = pathlib.Path(tmp.name)
        self.origin, self.box = base / "origin.git", base / "box"
        git(base, "init", "-q", "--bare", "-b", "main", str(self.origin))
        git(base, "init", "-q", "-b", "main", str(self.box))
        git(self.box, "remote", "add", "origin", str(self.origin))
        self.put(".gitignore", (REPO / ".gitignore").read_text())
        git(self.box, "add", "-A")
        git(self.box, "commit", "-q", "-m", "start")
        git(self.box, "push", "-q", "origin", "main")
        git(self.box, "fetch", "-q", "origin")
        self.out = io.StringIO()
        for p in (mock.patch.object(recover, "ROOT", self.box), mock.patch.object(recover, "ENV", base / "none.env"),
                  contextlib.redirect_stdout(self.out)):
            p.__enter__()
            self.addCleanup(p.__exit__, None, None, None)
        recover.STEPS.clear()
        self.addCleanup(recover.STEPS.clear)
        self.today = datetime.now(timezone.utc).date().isoformat()

    def put(self, path, text):
        (self.box / path).parent.mkdir(parents=True, exist_ok=True)
        (self.box / path).write_text(text)

    def stamped(self, path, **payload):
        payload = {"schema": 1, **payload}
        self.put(path, json.dumps({**payload, "provenance": {"payload_sha256": results_io.payload_sha256(payload)}}))
        return path

    def commit(self):
        before = git(self.box, "rev-parse", "HEAD")
        recover.commit_research("recover refresh", "2026-12-21")
        return sorted(git(self.box, "diff", "--name-only", before, "HEAD").split())

    def test_every_file_the_desk_and_the_study_write_is_on_both_lists(self):
        files = recover.research_files("2026-12-22")
        written = [path for path in desk_run.WRITES if path.startswith("results/")] + [
            ls2_run.LEDGER, "results/2026-12-22_ls2_gates.json", "results/2026-12-22_ls2_score.json",
            "results/desk_targets/2026-12-21.json"]
        self.assertEqual(set(written) - set(files), set())
        self.assertEqual({*self.CSVS}, {path for path in written if path.endswith(".csv")})
        for path in {*files, *written, "results/2026-12-20_ls2_gates.json", "results/desk_targets/2027-01-04.json"}:
            self.assertTrue(repair_git.owned(path, repair_git.box_owned("research")), path)
        for path in ("results/desk_targets.json", "results/desk_nav.csv.next", "data/panel_xs_long/index.csv", "ops/desk.json",
                     desk_run.STANDING):
            self.assertFalse(repair_git.owned(path, repair_git.box_owned("research")), path)
        for day, monday in (("2026-12-21", "2026-12-14"), ("2026-12-22", "2026-12-21"), ("2026-12-28", "2026-12-21"),
                            ("2026-12-27", "2026-12-21")):
            self.assertIn(f"results/desk_targets/{monday}.json", recover.research_files(day))

    def test_every_csv_reaches_a_commit_despite_the_ignore_line(self):
        for path in self.CSVS:
            self.put(path, "a\n")
            self.assertTrue(git(self.box, "check-ignore", path))
        self.assertEqual(self.commit(), sorted(self.CSVS))
        self.put(self.CSVS[3], "a\nb\n")
        self.assertEqual(self.commit(), [self.CSVS[3]])

    def test_records_of_an_earlier_day_or_written_after_midnight(self):
        tomorrow = (datetime.now(timezone.utc) + timedelta(days=1)).date().isoformat()  # this run began before midnight
        paths = [self.stamped(f"results/{day}_ls2_{what}.json", what=what) for day, what in (
            ("2026-12-19", "gates"), ("2026-12-20", "score"), (self.today, "gates"), (tomorrow, "score"))]
        paths += [self.stamped(f"results/desk_targets/{week}.json", week=week) for week in ("2026-12-21", "2026-12-28")]
        self.assertEqual(self.commit(), sorted(paths))
        self.assertEqual(self.commit(), [])
        self.assertEqual(recover.STEPS, [])

    def test_a_record_that_was_changed_does_not_replace_the_good_copy_on_github(self):
        good = self.stamped("results/desk_targets/2026-12-21.json", week="2026-12-21", positions=[])
        score = self.stamped("results/2026-12-20_ls2_score.json", verdicts={"three": "FAIL"})
        self.assertEqual(self.commit(), sorted([good, score]))
        for path, text in ((good, (self.box / good).read_text().replace("[]", '["AAA"]')), (score, '{"verdicts": {"three": "PA')):
            self.put(path, text)
        self.put("results/desk_nav.csv", "a\n")
        self.assertEqual(self.commit(), ["results/desk_nav.csv"])
        self.assertEqual([(row["step"], row["ok"]) for row in recover.STEPS], [("desk_record", False)])
        self.assertIn("2 changed after it was written, not committed: results/2026-12-20_ls2_score.json, "
                      "results/desk_targets/2026-12-21.json", recover.STEPS[0]["detail"])

    def test_files_on_their_way_are_seen_by_no_one(self):
        """What a run that was cut off leaves: git status is clean, no commit takes it, and both pushes go through."""
        left = [f"{path}{desk_run.NEXT}" for path in desk_run.WRITES if path.startswith("results/")]
        left += ["results/desk_targets/2026-12-21.json.4711.tmp", desk_run.STANDING, desk_run.STANDING + desk_run.NEXT,
                 desk_run.COMMIT, desk_run.COMMIT + desk_run.NEXT, ls2_run.LOCK, "ops/locks/desk.lock",
                 "data/panel_xs_long/index.csv", "data/panel_xs_long/binance_BTCUSDT.csv", "data/panel_xs_long/meta.json"]
        for path in left:
            self.put(path, "half")
        self.assertEqual(git(self.box, "status", "--porcelain", "--untracked-files=all"), "")
        self.assertEqual(self.commit(), [])
        target = self.stamped("results/desk_targets/2026-12-21.json", week="2026-12-21")
        self.put("results/desk_nav.csv", "a\n")
        self.assertEqual(self.commit(), ["results/desk_nav.csv", target])
        with mock.patch.dict(push.REPOS, research=str(self.box)), mock.patch.dict(push.REMOTES, research=str(self.origin)), \
                mock.patch.object(push, "auth_env", lambda: dict(os.environ)):
            push.push("research")
        self.assertEqual(git(self.origin, "ls-tree", "-r", "--name-only", "main").split(),
                         [".gitignore", "results/desk_nav.csv", target])
        ok, said = inbox_lib.publish({"outbox/2026-12-21-01-x.md": "done\n"}, "inbox 2026-12-21-01-x: done")
        self.assertTrue(ok, said)
        self.assertEqual(len(git(self.origin, "ls-tree", "-r", "--name-only", "main").split()), 4)
        self.assertTrue(all((self.box / path).exists() for path in left))


class TheInbox(unittest.TestCase):
    def test_the_look_may_be_asked_for_from_outside(self):
        """Any committed script may run; the look has no argument the list would refuse."""
        with tempfile.TemporaryDirectory() as tmp:
            for path in ("scripts/py", "scripts/desk_run.py"):
                os.makedirs(os.path.join(tmp, "scripts"), exist_ok=True)
                shutil.copy(REPO / path, os.path.join(tmp, path))
            git(tmp, "init", "-q")
            git(tmp, "add", "-A")
            git(tmp, "commit", "-q", "-m", "x")
            with mock.patch.object(recover, "ROOT", pathlib.Path(tmp)):
                self.assertEqual(inbox_commands.check("sh scripts/py scripts/desk_run.py --check"),
                                 ("script", ["sh", "scripts/py", "scripts/desk_run.py", "--check"]))


class TheRunbook(unittest.TestCase):
    def test_every_line_and_exit_code_has_its_entry(self):
        with open(REPO / "ops" / "RUNBOOK.md", encoding="utf-8") as handle:
            text = handle.read()
        section = text.split("## The paper desk", 1)[1].split("\n## ", 1)[0]
        lines = set()
        for name in ("desk_run.py", "ls2_run.py"):
            with open(REPO / "scripts" / name, encoding="utf-8") as handle:
                lines |= set(re.findall(r'f?"((?:DESK-[A-Z]+|REFUSED ls2|WAIT|FROZEN|FUNDED))\b', handle.read()))
        self.assertEqual(lines, {"DESK-CONFIG", "DESK-FREEZE", "DESK-LATE", "DESK-REFUSED", "REFUSED ls2", "WAIT", "FROZEN", "FUNDED"})
        for word in (*lines, "gates failed", "store refused", "score waits", "ls2_study", "desk_record", "--check", "epoch", "enabled",
                     "ops/results_ledger.jsonl", desk_run.STANDING, *ls2_run.CODE):
            self.assertIn(word, section)
        for code in ("exit 0", "exit 1", "exit 2", "exit 3", "exit 75"):
            self.assertIn(code, section.lower())


if __name__ == "__main__":
    unittest.main()
