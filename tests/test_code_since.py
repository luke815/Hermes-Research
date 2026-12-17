"""stale_code means the code changed, not that HEAD moved (2026-12-17).

The box commits its own results several times a day. procmgr status called a daemon stale whenever its version was not
HEAD, so every daemon read stale minutes after a restart, and recover.py restarted the supervisor and the scheduler on
every run (17 Dec: both, on a run that merged nothing). The rule is code_since.stale now, read by procmgr status,
recover's restart_due and box_report's STALE.

git runs only in temporary repositories; the daemons are short-lived sleepers in the same temporary directory, killed
at the end (test_procmgr_lifecycle's Base).
"""

import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

try:
    from tests.test_procmgr_lifecycle import SCRIPTS, Base
    from tests.test_recover_relaunch import commit, git
except ImportError:  # discovered with -s tests: the tests folder itself is on sys.path
    from test_procmgr_lifecycle import SCRIPTS, Base
    from test_recover_relaunch import commit, git

sys.path.insert(0, SCRIPTS)
import recover  # noqa: E402


def short(repo, rev="HEAD"):
    return git(repo, "rev-parse", "--short", rev)


class TheRule(unittest.TestCase):
    def setUp(self):
        import code_since
        self.rule = code_since
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = pathlib.Path(self.tmp.name)
        git(self.repo, "init", "-q", "-b", "main")
        commit(self.repo, "scripts/live_daemon.py", "v = 1\n", "start")
        self.started = short(self.repo)

    def stale(self, version):
        return self.rule.stale(self.repo, version, short(self.repo))

    def test_results_data_and_docs_are_not_code(self):
        for path in ("results/2026-12-17_recover.json", "ops/daemons.default.json", "ops/RUNBOOK.md", "tests/test_x.py"):
            commit(self.repo, path, f"{path}\n")
        self.assertNotEqual(self.started, short(self.repo))
        self.assertFalse(self.stale(self.started))

    def test_code_is(self):
        for path in ("scripts/procmgr.py", "regime_tester/panel.py"):
            with self.subTest(path):
                before = short(self.repo)
                commit(self.repo, path, "v = 2\n")
                self.assertTrue(self.stale(before))
                self.assertEqual(self.rule.code_files(self.repo, before, "HEAD"), [path])

    def test_code_changed_and_changed_back_is_the_code_the_daemon_runs(self):
        commit(self.repo, "scripts/live_daemon.py", "v = 2\n", "PR")
        commit(self.repo, "scripts/live_daemon.py", "v = 1\n", "Revert the PR")
        self.assertFalse(self.stale(self.started))

    def test_the_same_commit_under_a_longer_hash(self):
        # git's --short hash grows with the repository, so a version file can hold one character less than HEAD's
        full = git(self.repo, "rev-parse", "HEAD")
        with mock.patch.object(self.rule, "code_files", side_effect=AssertionError("nothing to compare")):
            self.assertFalse(self.rule.stale(self.repo, full[:7], full[:8]))
            self.assertFalse(self.rule.stale(self.repo, full[:8], full[:7]))

    def test_what_git_cannot_compare_counts_as_changed(self):
        for version in ("unknown", "", "deadbee"):  # no git at the start, an empty file, a commit no longer here
            with self.subTest(version):
                self.assertTrue(self.stale(version))
        self.assertTrue(self.rule.stale(self.repo / "nowhere", self.started, "abc1234"))  # git cannot run at all

    def test_no_version_file_is_never_stale(self):
        commit(self.repo, "scripts/procmgr.py", "v = 2\n")
        self.assertFalse(self.stale("?"))

    def test_a_version_that_is_no_ancestor_is_judged_by_its_code(self):
        # repair_git points the branch at GitHub's: the box's own commit a daemon started on leaves the history
        commit(self.repo, "results/2026-12-17_recover.json", "{}\n", "the box's own commit")
        same = short(self.repo)
        commit(self.repo, "scripts/live_daemon.py", "v = 'edited on the box'\n")
        other = short(self.repo)
        git(self.repo, "reset", "-q", "--hard", self.started)
        commit(self.repo, "results/2026-12-18_recover.json", "{}\n")
        for version in (same, other):
            self.assertNotEqual(subprocess.run(["git", "merge-base", "--is-ancestor", version, "HEAD"],
                                               cwd=self.repo).returncode, 0)
        self.assertFalse(self.stale(same))
        self.assertTrue(self.stale(other))


class StatusAndRecover(Base):
    """procmgr status and recover.py over a temporary checkout with a running supervisor and scheduler."""

    def setUp(self):
        super().setUp()
        self.repo = pathlib.Path(self.dir)
        (self.repo / "scripts").mkdir()
        for name in ("procmgr.py", "code_since.py", "boxfacts.py"):
            shutil.copy(os.path.join(SCRIPTS, name), self.repo / "scripts" / name)
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "add", "scripts")
        git(self.repo, "commit", "-q", "-m", "start")
        self.started = short(self.repo)
        for n in ("live", "scheduler", "supervisor"):
            script = os.path.join(self.dir, f"{n}_sleeper.py")
            pathlib.Path(script).write_text("import time\ntime.sleep(60)\n")
            p = subprocess.run([sys.executable, "-B", "scripts/procmgr.py", "start", n, "--", sys.executable, script],
                               cwd=self.dir, capture_output=True, text=True, timeout=60)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        patch = mock.patch.object(recover, "ROOT", self.repo)
        patch.start()
        self.addCleanup(patch.stop)

    def restarted(self):
        ran = []
        with mock.patch.object(recover, "run", side_effect=lambda name, cmd, **kw: ran.append(name)), \
                mock.patch.object(recover, "record"):
            recover.supervise()  # run() is the only thing that acts; the status rows are procmgr's own
        self.assertEqual(ran[0], "supervise")
        return ran[1:]

    def test_the_boxs_own_commits_make_nothing_stale_and_restart_nothing(self):
        commit(self.repo, "results/2026-12-17_recover.json", "{}\n", "recover all: recovery record")
        rows = recover.daemon_rows()
        self.assertEqual([r["name"] for r in rows if r["alive"]], ["live", "scheduler", "supervisor"])
        for r in rows:  # the two hashes stay in the row, for whoever wants to see that HEAD moved
            self.assertEqual((r["version"], r["head"], r["stale_code"]), (self.started, short(self.repo), False))
        self.assertNotEqual(self.started, short(self.repo))
        self.assertEqual(self.restarted(), [])

    def test_a_code_change_restarts_every_daemon_that_started_before_it(self):
        commit(self.repo, "scripts/hourly_health.py", "v = 2\n", "a pull request")
        self.assertTrue(all(r["stale_code"] for r in recover.daemon_rows()))
        self.assertEqual(self.restarted(), ["restart:live", "restart:scheduler", "restart:supervisor"])

    def test_a_dead_daemon_is_not_stale(self):
        commit(self.repo, "scripts/hourly_health.py", "v = 2\n", "a pull request")
        pathlib.Path(self.ops, "pids", "live.pid").unlink()
        row = next(r for r in recover.daemon_rows() if r["name"] == "live")
        self.assertEqual((row["alive"], row["stale_code"]), (False, False))

    def test_status_without_the_module_falls_back_to_the_old_rule(self):
        (self.repo / "scripts" / "code_since.py").unlink()
        self.assertFalse(any(r["stale_code"] for r in recover.daemon_rows()))
        commit(self.repo, "results/2026-12-17_recover.json", "{}\n")
        self.assertTrue(all(r["stale_code"] for r in recover.daemon_rows()))  # a restart too many, never one too few


class BoxReportSaysStaleForCodeOnly(unittest.TestCase):
    def test_the_same_rule(self):
        spec = importlib.util.spec_from_file_location("box_report_for_stale", os.path.join(SCRIPTS, "box_report.py"))
        report = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(report)
        with tempfile.TemporaryDirectory() as tmp:
            repo = pathlib.Path(tmp)
            git(repo, "init", "-q", "-b", "main")
            commit(repo, "scripts/live_daemon.py", "v = 1\n")
            started = short(repo)
            for sub in ("pids", "locks"):
                (repo / "ops" / sub).mkdir(parents=True)
            (repo / "ops" / "daemons.json").write_text(json.dumps({"live": {"cmd": ["python3", "x.py"]}}))
            (repo / "ops" / "pids" / "live.pid").write_text(str(os.getpid()))
            (repo / "ops" / "pids" / "live.version").write_text(started)

            def row():
                lines = []
                with mock.patch.object(report, "ROOT", repo):
                    report.sec_daemons(lines.append)
                return next(ln for ln in lines if ln.startswith("live: "))
            commit(repo, "results/2026-12-17_recover.json", "{}\n", "the box's own commit")
            self.assertIn(f"version {started} exe", row())
            commit(repo, "scripts/live_daemon.py", "v = 2\n", "a pull request")
            self.assertIn(f"version {started} STALE exe", row())


if __name__ == "__main__":
    unittest.main()
