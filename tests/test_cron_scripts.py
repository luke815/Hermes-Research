"""The no-agent cron job scripts (2026-12-16): Hermes posts their stdout as it is and posts nothing for an empty one.

From 2026-12-15 15:05 to 12-16 14:03 UTC the model's weekly limit stopped every LLM cron job, and with it the hourly
supervisor step: a day of scheduled jobs was missed. These scripts run without the model. regime_hourly.sh prints
hourly_health.py's POST line without the word POST, nothing on QUIET, and a crash line otherwise;
regime_daily_refresh.sh prints recover.py --background's one line. install_cron_scripts.sh writes stubs that run them.
regime_supervise.sh (2026-12-17, every 5 minutes) prints procmgr supervise's line only when a daemon was dead or the
box restarted, and the same dead list at most once in six hours; its tests run under sh and, where it is installed,
dash (the box's /bin/sh). regime_alerts.sh (2026-12-17, every 15 minutes) prints intraday_alerts.py's POST lines
without the word POST, nothing when there are none, and a crash line at most once in six hours.
"""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOURLY = ROOT / "ops" / "cron" / "scripts" / "regime_hourly.sh"
DAILY = ROOT / "ops" / "cron" / "scripts" / "regime_daily_refresh.sh"
SUPERVISE = ROOT / "ops" / "cron" / "scripts" / "regime_supervise.sh"
ALERTS = ROOT / "ops" / "cron" / "scripts" / "regime_alerts.sh"
INSTALL = ROOT / "scripts" / "install_cron_scripts.sh"
SHELLS = ["sh"] + (["dash"] if shutil.which("dash") else [])


class Wrappers(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name) / "repo"
        (self.repo / "scripts").mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def fake_py(self, output, code=0):
        """scripts/py stand-in: prints the given output whatever script it is asked to run."""
        (self.repo / "scripts" / "out.txt").write_text(output)
        (self.repo / "scripts" / "py").write_text(f'#!/bin/sh\ncat "$(dirname "$0")/out.txt"\nexit {code}\n')

    def run_script(self, script, shell="sh", **extra):
        spare = str(Path(self.tmp.name) / "spare")
        env = dict(os.environ, HERMES_REPO=str(self.repo), HERMES_ALERTS_SPARE=spare, **extra)
        p = subprocess.run([shell, str(script)], capture_output=True, text=True, env=env, timeout=30)
        return p.returncode, p.stdout

    def test_post_is_posted_without_the_word(self):
        self.fake_py("FAIL panel_end=2026-12-14\nresults/x.json\nPOST STATUS FAIL panel_end=2026-12-14 age=2d\n", code=1)
        self.assertEqual(self.run_script(HOURLY), (0, "STATUS FAIL panel_end=2026-12-14 age=2d\n"))

    def test_a_traceback_after_quiet_is_a_crash(self):
        self.fake_py("QUIET STATUS OK panel_end=2026-12-15 age=1d\nTraceback (most recent call last):\n  File x\n"
                     "OSError: [Errno 28] No space left on device\n", 1)
        self.assertEqual(self.run_script(HOURLY),
                         (0, "hourly_health crashed: OSError: [Errno 28] No space left on device\n"))

    def test_quiet_posts_nothing(self):
        self.fake_py("PASS panel_end=2026-12-15\n{\"heat\": -0.1}\nQUIET STATUS OK panel_end=2026-12-15 age=1d\n")
        self.assertEqual(self.run_script(HOURLY), (0, ""))

    def test_a_crash_posts_its_last_line(self):
        self.fake_py("Traceback (most recent call last):\n  File x\nModuleNotFoundError: No module named 'pandas'\n\n", 1)
        self.assertEqual(self.run_script(HOURLY),
                         (0, "hourly_health crashed: ModuleNotFoundError: No module named 'pandas'\n"))

    def test_no_interpreter_is_posted(self):
        self.fake_py("scripts/py: no python imports pandas (ops/python_path: ); set HERMES_PY\n", 127)
        code, out = self.run_script(HOURLY)
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("hourly_health crashed: scripts/py: no python imports pandas"))

    def test_daily_refresh_posts_the_one_line(self):
        self.fake_py("started recover --refresh in the background, pid 955, log ops/logs/recover.log; previous run: "
                     "SUMMARY recover refresh: panel_end=2026-12-14 fresh=True pushed=True failed=none\n")
        code, out = self.run_script(DAILY)
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("started recover --refresh in the background, pid 955"))
        self.assertEqual(out.count("\n"), 1)

    def test_no_output_at_all_says_the_exit_code(self):
        # a python killed before it flushed prints nothing: the hourly post says so, and the daily one is not a bare
        # newline, which Hermes would post as nothing while the exit 0 sends no alert either
        self.fake_py("", 137)
        self.assertEqual(self.run_script(HOURLY), (0, "hourly_health crashed: no output, exit 137\n"))
        self.assertEqual(self.run_script(DAILY), (0, "regime-daily-refresh: recover.py printed nothing, exit 137\n"))

    def test_a_missing_repo_is_said(self):
        env = dict(os.environ, HERMES_REPO=str(Path(self.tmp.name) / "nope"))
        p = subprocess.run(["sh", str(HOURLY)], capture_output=True, text=True, env=env, timeout=30)
        self.assertIn("is missing", p.stdout)
        for shell in SHELLS:
            p = subprocess.run([shell, str(SUPERVISE)], capture_output=True, text=True, env=env, timeout=30)
            self.assertEqual((p.returncode, p.stdout), (0, f"regime-supervise: {Path(self.tmp.name) / 'nope'} is missing\n"))

    def test_supervise_posts_only_a_pass_that_found_something(self):
        routine = "supervise: checked 14, dead [], started [], skipped disabled ['sweep_xs']\n"
        dead = ("live: started pid 5 (parent 1), log ops/logs/live.log, version abc1234\n"
                "supervise: checked 14, dead ['live', 'scheduler'], started ['live'], skipped disabled ['sweep_xs'], "
                "started by another process ['scheduler']\n")
        # the other passes had already started everything, but this one saw the restart first; since 2026-12-17 the
        # reason rides in the same parentheses, so the post alone tells an update from a crash
        boot = ("supervise: checked 14, dead [], started [], skipped disabled ['sweep_xs']; box restarted at "
                "2026-12-17T07:52:10Z (previous boot last seen 2026-12-17T07:45:01Z; image 1.0.5 -> 1.0.6)\n")
        for shell in SHELLS:
            with self.subTest(shell=shell):
                self.fake_py(routine)
                self.assertEqual(self.run_script(SUPERVISE, shell), (0, ""))
                self.fake_py(dead)
                self.assertEqual(self.run_script(SUPERVISE, shell), (0, dead.splitlines()[-1] + "\n"))
                self.fake_py(boot)
                self.assertEqual(self.run_script(SUPERVISE, shell), (0, boot))

    def test_supervise_crash_and_silence_are_posted(self):
        for shell in SHELLS:
            with self.subTest(shell=shell):
                self.fake_py("live: started pid 5\nTraceback (most recent call last):\n  File x\n"
                             "OSError: [Errno 28] No space left on device\n\n", 1)
                self.assertEqual(self.run_script(SUPERVISE, shell),
                                 (0, "regime_supervise crashed: OSError: [Errno 28] No space left on device\n"))
                self.fake_py("", 137)
                self.assertEqual(self.run_script(SUPERVISE, shell), (0, "regime_supervise crashed: no output, exit 137\n"))
                self.fake_py("scripts/py: no python imports pandas>=2 and numpy (ops/python_path: ); set HERMES_PY\n", 127)
                code, out = self.run_script(SUPERVISE, shell)
                self.assertEqual(code, 0)
                self.assertTrue(out.startswith("regime_supervise crashed: scripts/py: no python imports pandas"), out)

    def test_supervise_posts_the_same_news_once_in_six_hours(self):
        # a daemon that dies at every start is dead at almost every pass: posted 4 times a day at most, not 288
        state = self.repo / "ops" / "supervise_last_post"
        first = "supervise: checked 14, dead ['live'], started ['live'], skipped disabled ['sweep_xs']\n"
        same = ("supervise: checked 14, dead ['live'], started [], skipped disabled ['sweep_xs'], "
                "started by another process ['live']\n")
        more = ("supervise: checked 14, dead ['live', 'scheduler'], started ['live', 'scheduler'], "
                "skipped disabled ['sweep_xs']\n")
        stuck = more[:-1] + ", still not running ['scheduler']\n"
        boot = more[:-1] + ("; box restarted at 2026-12-17T07:52:10Z (previous boot last seen 2026-12-17T07:45:01Z; "
                            "same image and machine version, prev mem avail 212 MB, prev oom_kill 2 over that boot)\n")
        crash = "Traceback (most recent call last):\nOSError: [Errno 28] No space left on device\n"
        for shell in SHELLS:
            with self.subTest(shell=shell):
                (self.repo / "ops").mkdir(exist_ok=True)
                state.unlink(missing_ok=True)
                self.fake_py(first)
                self.assertEqual(self.run_script(SUPERVISE, shell), (0, first))
                self.assertEqual(state.read_text().splitlines()[1], "dead ['live']")
                self.fake_py(same)
                self.assertEqual(self.run_script(SUPERVISE, shell), (0, ""))  # who started it is not news
                self.fake_py(more)
                self.assertEqual(self.run_script(SUPERVISE, shell), (0, more))
                self.fake_py(stuck)
                self.assertEqual(self.run_script(SUPERVISE, shell), (0, stuck))  # one that will not start is
                self.assertEqual(self.run_script(SUPERVISE, shell), (0, ""))
                at, key = state.read_text().splitlines()
                state.write_text(f"{int(at) - 6 * 3600}\n{key}\n")  # six hours later the same news is posted again
                self.assertEqual(self.run_script(SUPERVISE, shell), (0, stuck))
                self.fake_py(boot)
                for _ in range(2):  # procmgr reports each restart once, so each report is a restart: always posted
                    self.assertEqual(self.run_script(SUPERVISE, shell), (0, boot))
                self.assertEqual(state.read_text().splitlines()[1], "dead ['live', 'scheduler']")  # the reason is no key
                self.fake_py(crash, 1)
                self.assertEqual(self.run_script(SUPERVISE, shell),
                                 (0, "regime_supervise crashed: OSError: [Errno 28] No space left on device\n"))
                self.assertEqual(self.run_script(SUPERVISE, shell), (0, ""))
                for record in ("garbage\n", "0189\ndead ['live']\n"):  # unreadable: post rather than stay quiet
                    state.write_text(record)
                    self.fake_py(first)
                    self.assertEqual(self.run_script(SUPERVISE, shell), (0, first))

    def test_supervise_posts_a_blocked_daemon_and_a_repaired_pidfile(self):
        # 2026-12-17: two daemons read dead by pidfile while their locks were held; the line now says which (both
        # clauses only when non-empty, after the old fields, so the dead list and the quiet case read as before)
        state = self.repo / "ops" / "supervise_last_post"
        routine = "supervise: checked 14, dead [], started [], skipped disabled ['sweep_xs']"
        blocked = (routine + ", blocked ['liq_history'] (liq_history lock held by pid 4242 'python3 -c x', not its "
                   "daemon; not started, not killed)\n")
        repaired = routine + ", pidfile repaired ['liq_history'] (liq_history 612 -> 604)\n"
        for shell in SHELLS:
            with self.subTest(shell=shell):
                (self.repo / "ops").mkdir(exist_ok=True)
                state.unlink(missing_ok=True)
                self.fake_py(blocked)
                self.assertEqual(self.run_script(SUPERVISE, shell), (0, blocked))
                self.assertEqual(state.read_text().splitlines()[1], "dead [], blocked ['liq_history']")
                self.assertEqual(self.run_script(SUPERVISE, shell), (0, ""))  # still blocked: once in six hours
                self.fake_py(routine + "\n")
                self.assertEqual(self.run_script(SUPERVISE, shell), (0, ""))
                self.fake_py(repaired)
                self.assertEqual(self.run_script(SUPERVISE, shell), (0, repaired))
                self.assertEqual(state.read_text().splitlines()[1], "dead [], pidfile repaired ['liq_history']")

    def test_supervise_posts_when_its_record_cannot_be_written(self):
        # no ops/ folder here: every pass that found something is posted, and nothing goes to stderr
        env = dict(os.environ, HERMES_REPO=str(self.repo))
        self.fake_py("supervise: checked 14, dead ['live'], started ['live'], skipped disabled []\n")
        for shell in SHELLS:
            for _ in range(2):
                p = subprocess.run([shell, str(SUPERVISE)], capture_output=True, text=True, env=env, timeout=30)
                self.assertEqual((p.returncode, p.stdout, p.stderr),
                                 (0, "supervise: checked 14, dead ['live'], started ['live'], skipped disabled []\n",
                                  ""))

    def test_supervise_runs_procmgr_supervise_as_cron_supervise(self):
        # procmgr writes by=<PROCMGR_BY> on its START, DEAD and SUPERVISE lines in ops/daemons.log
        (self.repo / "scripts" / "py").write_text(
            '#!/bin/sh\necho "supervise: checked 1, dead [\'x\'], started [\'x\'], skipped disabled [] '
            'by=$PROCMGR_BY args=$*"\n')
        for shell in SHELLS:
            with self.subTest(shell=shell):
                self.assertEqual(self.run_script(SUPERVISE, shell),
                                 (0, "supervise: checked 1, dead ['x'], started ['x'], skipped disabled [] "
                                     "by=cron-supervise args=scripts/procmgr.py supervise\n"))


    def test_alerts_posts_the_post_lines_only(self):
        out = ("/x/pandas/core/frame.py:1: FutureWarning: something\n"
               "POST ALERT long RIVER +12.4% since entry 2026-12-15\n"
               "POST ALERT basket spread -5.2% since entry 2026-12-15 (long leg -3.1%, short leg -2.1%)\n"
               "END regime_alerts lines=2 week=2026-12-14 pending=none marks_age_min=1.0 risk=neutral\n")
        for shell in SHELLS:
            with self.subTest(shell=shell):
                self.fake_py(out)
                self.assertEqual(self.run_script(ALERTS, shell), (0, "ALERT long RIVER +12.4% since entry 2026-12-15\n"
                                 "ALERT basket spread -5.2% since entry 2026-12-15 (long leg -3.1%, short leg -2.1%)\n"))
                self.fake_py("END regime_alerts lines=0 week=2026-12-14 pending=none marks_age_min=2.0 risk=neutral\n")
                self.assertEqual(self.run_script(ALERTS, shell), (0, ""))

    def test_alerts_posts_a_crash_once_in_six_hours(self):
        state = self.repo / "ops" / "alerts_last_crash"
        crash = "POST ALERT long X +10.0%\nTraceback (most recent call last):\n  File x\nValueError: bad\n\n"
        held = ("FAIL regime_alerts: ops/alerts_state.json not written (OSError: [Errno 28] No space left on device); "
                "nothing posted, alerts held\n")
        for shell in SHELLS:
            with self.subTest(shell=shell):
                (self.repo / "ops").mkdir(exist_ok=True)
                state.unlink(missing_ok=True)
                self.fake_py(crash, 1)
                self.assertEqual(self.run_script(ALERTS, shell), (0, "regime_alerts crashed: ValueError: bad\n"))
                self.assertEqual(self.run_script(ALERTS, shell), (0, ""))  # the same crash 15 minutes later
                at, line = state.read_text().splitlines()
                state.write_text(f"{int(at) - 6 * 3600}\n{line}\n")
                self.assertEqual(self.run_script(ALERTS, shell), (0, "regime_alerts crashed: ValueError: bad\n"))
                self.fake_py(held)  # no END: the alerts are held, and that is posted
                self.assertEqual(self.run_script(ALERTS, shell), (0, "regime_alerts crashed: " + held))
                self.fake_py("", 137)
                self.assertEqual(self.run_script(ALERTS, shell), (0, "regime_alerts crashed: no output, exit 137\n"))
                self.fake_py("END regime_alerts lines=0\nTraceback (most recent call last):\nOSError: x\n", 1)
                self.assertEqual(self.run_script(ALERTS, shell), (0, "regime_alerts crashed: OSError: x\n"))

    def test_alerts_posts_a_crash_once_when_ops_cannot_be_written(self):
        # the 2026-12-17 review: the crash is often that ops/ cannot be written (a full disk), and then neither could
        # ops/alerts_last_crash, so the line went out every 15 minutes
        spare = Path(self.tmp.name) / "spare"
        line = "regime_alerts crashed: FAIL regime_alerts: ops/alerts_state.json not written (OSError: [Errno 28] x)\n"
        clock = Path(self.tmp.name) / "bin"
        clock.mkdir()
        (clock / "date").write_text('#!/bin/sh\necho "$FAKE_NOW"\n')
        (clock / "date").chmod(0o755)
        path = f"{clock}:{os.environ['PATH']}"
        self.fake_py(line.split(": ", 1)[1])
        (self.repo / "ops").mkdir()
        # a folder at each record's path: nothing can be written there, whoever runs the test (root ignores modes)
        (self.repo / "ops" / "alerts_last_crash").mkdir()
        start = 1_797_465_600 + 900  # 2026-12-17 00:15 UTC
        for shell in SHELLS:
            with self.subTest(shell=shell):
                spare.unlink(missing_ok=True)
                runs = [self.run_script(ALERTS, shell, FAKE_NOW=str(start + i * 900), PATH=path) for i in range(26)]
                self.assertEqual([i for i, (_, out) in enumerate(runs) if out], [0, 24])  # six hours apart, from /tmp
                self.assertEqual(runs[0], (0, line))
                spare.unlink()
                spare.mkdir()  # no record anywhere: the first run of each six hours, 06:00, 12:00, 18:00 and 00:00
                runs = [self.run_script(ALERTS, shell, FAKE_NOW=str(start + i * 900), PATH=path) for i in range(96)]
                self.assertEqual([i for i, (_, out) in enumerate(runs) if out], [23, 47, 71, 95])
                spare.rmdir()

    def test_alerts_runs_the_alerts_script_and_says_a_missing_repo(self):
        (self.repo / "scripts" / "py").write_text('#!/bin/sh\necho "POST args=$*"\necho "END regime_alerts lines=1"\n')
        env = dict(os.environ, HERMES_REPO=str(Path(self.tmp.name) / "nope"))
        for shell in SHELLS:
            with self.subTest(shell=shell):
                self.assertEqual(self.run_script(ALERTS, shell), (0, "args=scripts/intraday_alerts.py\n"))
                p = subprocess.run([shell, str(ALERTS)], capture_output=True, text=True, env=env, timeout=30)
                self.assertEqual((p.returncode, p.stdout),
                                 (0, f"regime-alerts: {Path(self.tmp.name) / 'nope'} is missing\n"))


class Install(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name) / "data"
        self.data.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def run_install(self, home):
        env = dict(os.environ, HERMES_HOME=str(home), HERMES_DATA_ROOT=str(self.data.resolve()))
        return subprocess.run(["sh", str(INSTALL)], capture_output=True, text=True, env=env, timeout=30)

    def test_stubs_run_the_committed_scripts(self):
        home = self.data / ".hermes"
        p = self.run_install(home)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        names = ("regime_hourly.sh", "regime_daily_refresh.sh", "regime_supervise.sh", "regime_alerts.sh",
                 "regime_inbox.sh", "regime_inbox_ask.sh")
        for name in names:
            self.assertTrue((ROOT / "ops" / "cron" / "scripts" / name).is_file())
            stub = home / "scripts" / name
            self.assertTrue(os.access(stub, os.X_OK))
            self.assertIn(f"exec sh '{ROOT}/ops/cron/scripts/{name}' \"$@\"", stub.read_text())
        self.assertEqual(p.stdout.count("OK   install_cron_scripts"), len(names))
        self.assertEqual([f.name for f in (home / "scripts").iterdir() if f.name.startswith(".")], [])
        self.assertEqual(self.run_install(home).returncode, 0)  # idempotent

    def test_a_stub_runs_a_checkout_whose_path_has_a_space_and_a_quote(self):
        # 2026-12-16: the stub named the path unquoted, so 'Application Support' (this checkout) ran
        # 'sh /Users/.../Application' and failed with 127; and it ran against /opt/data/... whatever checkout wrote it
        repo = Path(self.tmp.name) / "re po's"
        for rel in ("scripts/install_cron_scripts.sh", "ops/cron/scripts/regime_hourly.sh",
                    "ops/cron/scripts/regime_daily_refresh.sh"):
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / rel, repo / rel)
        (repo / "scripts" / "py").write_text('#!/bin/sh\necho "POST STATUS OK from $(pwd -P)"\n')
        home = self.data / ".hermes"
        env = dict(os.environ, HERMES_HOME=str(home), HERMES_DATA_ROOT=str(self.data.resolve()))
        p = subprocess.run(["sh", str(repo / "scripts" / "install_cron_scripts.sh")], capture_output=True, text=True,
                           env=env, timeout=30)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        env.pop("HERMES_REPO", None)
        run = subprocess.run(["sh", str(home / "scripts" / "regime_hourly.sh")], capture_output=True, text=True,
                             env=env, timeout=30, cwd="/")
        self.assertEqual((run.returncode, run.stdout), (0, f"STATUS OK from {repo.resolve()}\n"), run.stderr)

    def test_a_dot_dot_out_of_the_write_root_is_refused(self):
        # canon resolves only the part that exists; mkdir -p would then follow a .. after a folder it creates
        home = self.data / "new" / ".." / ".." / "elsewhere" / ".hermes"
        p = self.run_install(home)
        self.assertEqual(p.returncode, 1)
        self.assertIn("has a .. in it", p.stdout)
        self.assertFalse((Path(self.tmp.name) / "elsewhere").exists())
        self.assertFalse((self.data / "new").exists())

    def test_a_scripts_folder_symlinked_out_of_the_write_root_is_refused(self):
        outside = Path(self.tmp.name) / "elsewhere"
        outside.mkdir()
        home = self.data / ".hermes"
        home.mkdir()
        (home / "scripts").symlink_to(outside)
        p = self.run_install(home)
        self.assertEqual(p.returncode, 1)
        self.assertIn("outside", p.stdout)
        self.assertEqual(list(outside.iterdir()), [])

    def test_a_home_symlinked_into_the_write_root_is_accepted(self):
        (self.data / ".hermes").mkdir()
        link = Path(self.tmp.name) / "home-link"
        link.symlink_to(self.data / ".hermes")
        p = self.run_install(link)
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertTrue((self.data / ".hermes" / "scripts" / "regime_hourly.sh").exists())

    def test_a_home_outside_the_write_root_is_refused(self):
        outside = Path(self.tmp.name) / "elsewhere" / ".hermes"
        p = self.run_install(outside)
        self.assertEqual(p.returncode, 1)
        self.assertIn("outside", p.stdout)
        self.assertFalse((outside / "scripts").exists())


if __name__ == "__main__":
    unittest.main()
