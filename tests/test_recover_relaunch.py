"""recover.py runs on the code it merges (2026-12-17).

That day the first sync merged three pull requests, PRs 16 to 18 (d46a5fb), and the run went on with the step list and
restart logic it had loaded before them: no internals or risk step, eleven daemons restarted by the old supervise().
The push-time sync then merged the fourth, PR 19 (procmgr, daemon_base, supervisor), and nothing said the daemons now
ran older code.

1. After the syncs and the git check (whose repair can also move the branch), a move of HEAD that changed
   scripts/*.py or regime_tester/*.py re-launches recover.py once, same interpreter and arguments; results or data
   alone do not; a re-launched run never syncs or checks git again and never re-launches; its record carries the
   steps so far and an OK relaunch step; the lock is handed over across the exec, never let go; a recover.py that
   cannot start or does not take over a handed-over run (an older one, a revert) is not exec'd; the interpreter-tier
   re-launch and this one compose.
2. Code that arrives after the daemons were restarted (the push-time merge) is a FAIL code_after_push naming the
   commits, the files and the code of the daemons the next run restarts, and the SUMMARY line and exit code say so.
3. results/<date>_l10_refresh.json, which the N10 notice cites, is committed with the record, an earlier day's left
   behind too, and is box-owned. So is results/<date>_regime-daily-digest.json, as a committed script wrote it: not
   one edited since, nor one holding a key or token.

No network and no vendor call: git runs only in temporary repositories, and os.execve is mocked except in the one
test that execs a second python to check the lock.
"""

import contextlib
import importlib.util
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
sys.path.insert(0, ROOT)
sys.path.insert(0, SCRIPTS)

import code_since  # noqa: E402
import recover  # noqa: E402
from regime_tester.results_io import payload_sha256, write_result  # noqa: E402


def git(repo, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=str(repo),
                          capture_output=True, text=True, check=True).stdout.strip()


def commit(repo, path, text, msg="change"):
    p = pathlib.Path(repo) / path
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    git(repo, "add", "-f", "--", path)
    git(repo, "commit", "-q", "-m", msg)
    return git(repo, "rev-parse", "HEAD")


class Exec(Exception):
    """A mocked os.execve raises this where the real one would replace the process."""

    def __init__(self, path, argv, env):
        super().__init__(path)
        self.path, self.argv, self.env = path, argv, env


def fake_execve(path, argv, env):
    raise Exec(path, argv, env)


class Repo(unittest.TestCase):
    """A temporary research checkout as recover.ROOT, with one commit of code and one of results."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = pathlib.Path(self.tmp.name)
        git(self.repo, "init", "-q")
        self.first = commit(self.repo, "scripts/procmgr.py", "v = 1\n", "start")
        commit(self.repo, "results/2026-12-16_recover.json", "{}\n", "record")
        self.patches = [mock.patch.object(recover, "ROOT", self.repo),
                        mock.patch.object(recover, "REEXEC_FROM", ""),
                        mock.patch.dict(os.environ, {"HERMES_ROOT": str(self.repo)}),
                        contextlib.redirect_stdout(io.StringIO())]  # the step lines recover prints
        for p in self.patches:
            p.__enter__()
        for k in (recover.RESYNCED, recover.CARRY, "HERMES_REEXEC"):
            os.environ.pop(k, None)
        recover.STEPS.clear()

    def tearDown(self):
        for p in reversed(self.patches):
            p.__exit__(None, None, None)
        recover.STEPS.clear()
        self.tmp.cleanup()

    def head(self):
        return git(self.repo, "rev-parse", "HEAD")


class RelaunchAfterTheFirstSync(Repo):
    def sync_row(self):
        recover.record("interpreter", True, "jobs: /x/python3 (tier 1: a fresh shell); this run: /x/python3")
        recover.record("sync:research", True, "was 21 behind and 0 ahead of origin; merged; uncommitted edits left "
                       "as they were: none", behind="21", ahead="0")

    def test_a_merge_that_changed_code_relaunches_once_with_the_same_interpreter_and_arguments(self):
        before = self.head()
        commit(self.repo, "scripts/recover.py", "steps = ['internals', 'risk']\n", "PR 16")
        after = self.head()
        self.sync_row()
        lock = recover.take_lock()
        out = io.StringIO()
        try:
            with mock.patch.object(recover.os, "execve", side_effect=fake_execve), contextlib.redirect_stdout(out):
                with self.assertRaises(Exec) as caught:
                    recover.relaunch(before, lock, ["--by", "hand"])
            self.assertTrue(os.get_inheritable(lock.fileno()))  # the exec keeps the locked file open
        finally:
            lock.close()
        ex = caught.exception
        me = os.path.join(SCRIPTS, "recover.py")
        self.assertEqual(ex.path, sys.executable)
        self.assertEqual(ex.argv, [sys.executable, me, "--by", "hand"])
        rng = f"{before[:7]}..{after[:7]}"
        self.assertEqual(ex.env[recover.RESYNCED], rng)
        self.assertNotIn("HERMES_REEXEC", ex.env)  # the tier guard must not refuse a tier re-launch in the new one
        carry = json.loads(ex.env[recover.CARRY])
        self.assertEqual([s["step"] for s in carry["steps"]], ["sync:research"])  # the new process records its own
        self.assertEqual(carry["steps"][0]["behind"], "21")
        self.assertEqual((carry["count"], carry["files"], carry["to"]), ("1", ["scripts/recover.py"], after[:7]))
        self.assertEqual(carry["how"], "merged")
        self.assertIsInstance(carry["lock_fd"], int)
        self.assertIn(f"relaunch: merged {rng} with code changes to 1 files; re-launching recover.py on {after[:7]}",
                      out.getvalue())

    def test_results_or_data_alone_do_not_relaunch(self):
        before = self.head()
        commit(self.repo, "results/2026-12-17_recover.json", "{\"x\": 1}\n")
        commit(self.repo, "data/macro/usdc.json", "[]\n")
        commit(self.repo, "ops/daemons.default.json", "{}\n")  # read from disk by check_registry after the sync
        commit(self.repo, "tests/test_x.py", "x = 1\n")
        with mock.patch.object(recover.os, "execve", side_effect=fake_execve) as ex:
            recover.relaunch(before, mock.Mock(fileno=lambda: 5))
        ex.assert_not_called()
        self.assertEqual(recover.STEPS, [])

    def test_a_sync_that_merged_nothing_does_not_relaunch(self):
        with mock.patch.object(recover.os, "execve", side_effect=fake_execve) as ex:
            recover.relaunch(self.head(), mock.Mock(fileno=lambda: 5))
            recover.relaunch("", mock.Mock(fileno=lambda: 5))  # HEAD unreadable before the sync
        ex.assert_not_called()

    def test_regime_tester_code_counts(self):
        before = self.head()
        commit(self.repo, "regime_tester/results_io.py", "x = 2\n")  # imported in-process by write_record
        with mock.patch.object(recover.os, "execve", side_effect=fake_execve), \
                contextlib.redirect_stdout(io.StringIO()), self.assertRaises(Exec):
            recover.relaunch(before, None)

    def test_a_merged_recover_that_cannot_start_is_not_execd_and_the_run_goes_on(self):
        before = self.head()
        commit(self.repo, "scripts/recover.py", "def broken(:\n")
        real = subprocess.run

        def smoke_fails(cmd, *a, **kw):
            if "--relaunch-protocol" in cmd:
                return subprocess.CompletedProcess(cmd, 1, "", "SyntaxError: invalid syntax\n")
            return real(cmd, *a, **kw)
        with mock.patch.object(recover.subprocess, "run", side_effect=smoke_fails), \
                mock.patch.object(recover.os, "execve", side_effect=fake_execve) as ex:
            recover.relaunch(before, None)
        ex.assert_not_called()
        row = recover.STEPS[-1]
        self.assertEqual((row["step"], row["ok"]), ("relaunch", False))
        self.assertIn(f"but recover.py at {self.head()[:7]} does not start (exit 1: SyntaxError: invalid syntax)",
                      row["detail"])
        self.assertIn("this run goes on with the code it started with; run recover.py again once a fix is merged",
                      row["detail"])

    def test_a_failed_exec_is_a_fail_and_the_lock_is_not_left_inheritable(self):
        before = self.head()
        commit(self.repo, "scripts/procmgr.py", "v = 2\n")
        lock = recover.take_lock()
        try:
            with mock.patch.object(recover.os, "execve", side_effect=OSError(8, "Exec format error")), \
                    contextlib.redirect_stdout(io.StringIO()):
                recover.relaunch(before, lock)
            self.assertFalse(os.get_inheritable(lock.fileno()))
        finally:
            lock.close()
        self.assertEqual((recover.STEPS[-1]["step"], recover.STEPS[-1]["ok"]), ("relaunch", False))
        self.assertIn("the re-launch failed", recover.STEPS[-1]["detail"])

    def test_this_recover_answers_the_protocol_probe(self):
        p = subprocess.run([sys.executable, os.path.join(SCRIPTS, "recover.py"), "--relaunch-protocol"],
                           cwd=str(self.repo), capture_output=True, text=True, timeout=60)
        self.assertEqual((p.returncode, p.stdout.strip()), (0, recover.PROTOCOL))

    def test_an_older_recover_is_not_execd_so_it_cannot_lock_itself_out(self):
        # exec'd with the lock's fd, a recover.py without the protocol (before this change, or a revert of it) opens
        # recover.lock anew, is refused by the lock it inherited, prints 'another recover is running' and does nothing
        older = self.repo / "older_recover.py"
        older.write_text("import argparse\nap = argparse.ArgumentParser()\nap.add_argument('--last', "
                         "action='store_true')\nap.parse_args()\nprint('none yet')\n")
        before = self.head()
        commit(self.repo, "scripts/recover.py", "# reverted\n", "Revert the relaunch")
        lock = recover.take_lock()
        try:
            with mock.patch.object(recover, "SELF", older), \
                    mock.patch.object(recover.os, "execve", side_effect=fake_execve) as ex:
                recover.relaunch(before, lock)  # the probe runs the older file for real: argparse exit 2
            ex.assert_not_called()
            self.assertFalse(os.get_inheritable(lock.fileno()))
        finally:
            lock.close()
        row = recover.STEPS[-1]
        self.assertEqual((row["step"], row["ok"]), ("relaunch", False))
        self.assertEqual(row["detail"], f"merged {before[:7]}..{self.head()[:7]} with code changes to 1 files, but "
                         f"recover.py at {self.head()[:7]} does not take over a re-launched run (an older recover.py, "
                         "a revert say); this run goes on with the code it started with; run recover.py again")

    def test_a_move_by_the_git_repair_says_so(self):
        before = self.head()
        merged = commit(self.repo, "scripts/procmgr.py", "v = 18\n", "PR 18")
        commit(self.repo, "scripts/recover.py", "steps = ['internals', 'risk']\n", "reset to GitHub's")
        after = self.head()
        for synced, how in ((before, "git repair moved"), (merged, "merged and git repair moved"), (after, "merged")):
            recover.STEPS.clear()
            out = io.StringIO()
            with mock.patch.object(recover.os, "execve", side_effect=fake_execve), contextlib.redirect_stdout(out):
                with self.assertRaises(Exec) as caught:
                    recover.relaunch(before, None, [], synced=synced)
            self.assertEqual(json.loads(caught.exception.env[recover.CARRY])["how"], how)
            self.assertIn(f"relaunch: {how} {before[:7]}..{after[:7]} with code changes to 2 files", out.getvalue())


class TheLockIsHandedOverAcrossTheExec(unittest.TestCase):
    """A real exec: the first python takes recover.lock and execs a second one, which finds it still held, adopts
    the inherited fd and keeps it from the scripts it starts."""

    FIRST = ("import os, sys; sys.path.insert(0, sys.argv[1]); import recover; fh = recover.take_lock(); "
             "os.set_inheritable(fh.fileno(), True); sys.stdout.flush(); "
             "os.execve(sys.executable, [sys.executable, '-c', sys.argv[2], sys.argv[1], str(fh.fileno())], "
             "dict(os.environ))")
    SECOND = ("import os, sys; sys.path.insert(0, sys.argv[1]); import recover; fd = int(sys.argv[2]); "
              "print('held across the exec', recover.take_lock() is None); "
              "got = recover.take_lock(inherited=fd); "
              "print('adopted', got is not None and got.fileno() == fd); "
              "print('inheritable', os.get_inheritable(fd)); "
              "print('second open refused', recover.take_lock() is None); "
              "print('another fd refused', recover.take_lock(inherited=0) is None)")

    def test_held_across_the_exec_and_adopted(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {k: v for k, v in os.environ.items() if not k.startswith(("RECOVER_", "HERMES_"))}
            env["HERMES_ROOT"] = tmp
            p = subprocess.run([sys.executable, "-c", self.FIRST, SCRIPTS, self.SECOND], env=env, cwd=tmp,
                               capture_output=True, text=True, timeout=60)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(p.stdout.splitlines(), ["held across the exec True", "adopted True", "inheritable False",
                                                     "second open refused True", "another fd refused True"])
            with mock.patch.object(recover, "ROOT", pathlib.Path(tmp)):
                again = recover.take_lock()  # let go when the second process ended
                self.assertIsNotNone(again)
                again.close()


class MainRelaunchesOnceAndCarriesTheRecord(unittest.TestCase):
    """main() twice, as the box runs it: the first run syncs, checks and execs (mocked), the second gets the
    environment the exec passed. The syncs, the checks and everything after them are mocked; head() returns, in
    order: before the sync, after it, after the git check, and the commit the daemons are restarted on."""

    OLD, NEW = "a" * 40, "b" * 40

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.lockfile = open(os.path.join(self.tmp.name, "recover.lock"), "a+")
        self.synced, self.locks = [], []
        for k in (recover.RESYNCED, recover.CARRY, "HERMES_REEXEC"):
            os.environ.pop(k, None)
        recover.STEPS.clear()

    def tearDown(self):
        self.lockfile.close()
        recover.STEPS.clear()
        self.tmp.cleanup()

    def fake_sync(self, name, repo, keep_local=()):
        self.synced.append(name)
        recover.record(f"sync:{name}", True, "was 21 behind and 0 ahead of origin; merged", behind="21", ahead="0")

    def fake_lock(self, wait=0, inherited=None):
        self.locks.append(inherited)
        return self.lockfile

    def fake_push(self, label):
        recover.record("push:dashboard", True, "abc..def  HEAD -> main")
        recover.record("push:research", True, "abc..def  HEAD -> main")

    @contextlib.contextmanager
    def box(self, heads, late=""):
        today = recover.datetime.now(recover.timezone.utc).date().isoformat()
        real = subprocess.run

        def smoke(cmd, *a, **kw):  # the merged recover.py takes over a re-launched run; every other command runs
            if "--relaunch-protocol" in cmd:
                return subprocess.CompletedProcess(cmd, 0, recover.PROTOCOL + "\n", "")
            return real(cmd, *a, **kw)
        patches = {"ROOT": pathlib.Path(self.tmp.name), "ensure_interpreter": mock.Mock(return_value=("/x/python3", 1)),
                   "save_python_path": mock.Mock(), "take_lock": mock.Mock(side_effect=self.fake_lock),
                   "sync": mock.Mock(side_effect=self.fake_sync), "head": mock.Mock(side_effect=heads),
                   "code_files": mock.Mock(return_value=["scripts/recover.py", "scripts/procmgr.py"]),
                   "check_disk": mock.Mock(), "check_env": mock.Mock(), "check_git": mock.Mock(),
                   "check_registry": mock.Mock(), "supervise": mock.Mock(), "refresh": mock.Mock(),
                   "write_record": mock.Mock(return_value="results/x_recover.json"),
                   "commit_and_push": mock.Mock(side_effect=self.fake_push),
                   "code_after_push": mock.Mock(return_value=late), "panel_end": mock.Mock(return_value=today),
                   "push_record": mock.Mock(return_value=(True, "pushed"))}
        with contextlib.ExitStack() as stack:
            for name, value in patches.items():
                stack.enter_context(mock.patch.object(recover, name, value))
            stack.enter_context(mock.patch.object(recover.subprocess, "run", side_effect=smoke))
            stack.enter_context(mock.patch.object(recover.os, "chdir"))
            patches["execve"] = stack.enter_context(mock.patch.object(recover.os, "execve", side_effect=fake_execve))
            yield patches

    def test_two_processes_one_research_sync_one_dashboard_sync_one_relaunch(self):
        first = io.StringIO()
        with self.box([self.OLD, self.NEW, self.NEW]) as m, contextlib.redirect_stdout(first):
            with self.assertRaises(Exec) as caught:
                recover.main([])
            m["check_git"].assert_called_once_with(repair=True)
            m["check_registry"].assert_not_called()  # nothing after the git check ran on the old code
            m["supervise"].assert_not_called()
            m["refresh"].assert_not_called()
        self.assertEqual(self.synced, ["research", "dashboard"])
        env = caught.exception.env
        rng = f"{self.OLD[:7]}..{self.NEW[:7]}"
        self.assertEqual(env[recover.RESYNCED], rng)

        # the process the exec started: fresh module state, the environment the exec passed
        recover.STEPS.clear()
        second = io.StringIO()
        handed = {recover.RESYNCED: env[recover.RESYNCED], recover.CARRY: env[recover.CARRY]}
        with mock.patch.dict(os.environ, handed), \
                self.box([self.NEW, self.NEW, self.NEW]) as m, contextlib.redirect_stdout(second):
            code = recover.main([])
            self.assertNotIn(recover.RESYNCED, os.environ)  # the scripts and daemons this run starts never see it
            self.assertNotIn(recover.CARRY, os.environ)
            m["execve"].assert_not_called()  # at most one re-launch per run
            for done in ("check_disk", "check_env", "check_git"):  # carried, not done again
                m[done].assert_not_called()
            m["check_registry"].assert_called_once()
            m["supervise"].assert_called_once()
            m["refresh"].assert_called_once()
        self.assertEqual(code, 0)
        self.assertEqual(self.synced, ["research", "dashboard"])  # each repo synced once across both processes
        self.assertEqual(self.locks, [None, self.lockfile.fileno()])  # the second adopts the first's lock
        steps = [s["step"] for s in recover.STEPS]
        self.assertEqual(steps[:4], ["interpreter", "sync:research", "sync:dashboard", "relaunch"])
        self.assertEqual(steps.count("interpreter"), 1)
        row = next(s for s in recover.STEPS if s["step"] == "relaunch")
        self.assertTrue(row["ok"])
        self.assertEqual(row["detail"], f"merged {rng} with code changes to 2 files; relaunched on {self.NEW[:7]}")
        self.assertEqual(row["files"], ["scripts/recover.py", "scripts/procmgr.py"])
        text = second.getvalue()
        self.assertTrue(text.startswith(f"recover all relaunched "), text)
        self.assertTrue(text.splitlines()[0].endswith(f" on {self.NEW[:7]} (merged {rng})"), text)
        self.assertNotIn("OK   sync:research", text)  # printed by the first process, not again
        summary = text.strip().splitlines()[-1]
        self.assertIn(f"relaunched={rng} code_after_push=none failed=none", summary)

    def test_no_relaunch_when_the_merge_brought_no_code(self):
        out = io.StringIO()
        with self.box([self.OLD, self.NEW, self.NEW, self.NEW]) as m, contextlib.redirect_stdout(out), \
                mock.patch.object(recover, "code_files", return_value=[]):
            self.assertEqual(recover.main([]), 0)
            m["execve"].assert_not_called()
        self.assertEqual(self.synced, ["research", "dashboard"])
        self.assertNotIn("relaunch", [s["step"] for s in recover.STEPS])
        self.assertIn("relaunched=no code_after_push=none", out.getvalue().strip().splitlines()[-1])

    def test_the_guard_alone_stops_a_second_relaunch_even_if_head_moves(self):
        carry = json.dumps({"steps": [], "count": "1", "to": "ccccccc"})
        with mock.patch.dict(os.environ, {recover.RESYNCED: "bbbbbbb..ccccccc", recover.CARRY: carry}), \
                self.box(["c" * 40, "d" * 40, "e" * 40]) as m, contextlib.redirect_stdout(io.StringIO()):
            recover.main([])
            m["execve"].assert_not_called()
            m["check_git"].assert_not_called()
        self.assertEqual(self.synced, [])

    def test_code_after_push_is_on_the_summary_and_the_exit_code(self):
        out = io.StringIO()
        with self.box([self.OLD] * 4, late="3") as m, contextlib.redirect_stdout(out):
            self.assertEqual(recover.main([]), 1)  # fresh and pushed, but the daemons run older code
            m["code_after_push"].assert_called_once_with(self.OLD)  # the commit the daemons were restarted on
            # the second record write, the one pushed, comes after the check
            self.assertEqual(m["write_record"].call_count, 2)
        self.assertIn("code_after_push=3", out.getvalue().strip().splitlines()[-1])

    def test_the_refresh_mode_never_syncs_and_relaunches_only_when_the_git_check_moved_head(self):
        with self.box([self.OLD] * 3) as m, contextlib.redirect_stdout(io.StringIO()):
            recover.main(["--refresh"])
            m["execve"].assert_not_called()
            m["check_git"].assert_called_once_with(repair=True)
        self.assertEqual(self.synced, [])
        recover.STEPS.clear()
        with self.box([self.OLD, self.NEW]) as m, contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(Exec) as caught:
                recover.main(["--refresh", "--lock-wait", "30"])
            m["supervise"].assert_not_called()
        self.assertEqual(self.synced, [])
        self.assertEqual(caught.exception.argv[2:], ["--refresh", "--lock-wait", "30"])
        self.assertEqual(json.loads(caught.exception.env[recover.CARRY])["how"], "git repair moved")

    def test_a_git_repair_after_a_failed_sync_relaunches_on_the_code_it_brought(self):
        # the research sync moved nothing (its merge failed on a damaged object); the git check's repair pointed the
        # branch at GitHub's, which holds a new recover.py: the run must not go on with the step list it loaded
        first = io.StringIO()
        with self.box([self.OLD, self.OLD, self.NEW]) as m, contextlib.redirect_stdout(first):
            with self.assertRaises(Exec) as caught:
                recover.main([])
            m["supervise"].assert_not_called()
        rng = f"{self.OLD[:7]}..{self.NEW[:7]}"
        self.assertIn(f"relaunch: git repair moved {rng} with code changes to 2 files; re-launching recover.py on "
                      f"{self.NEW[:7]}", first.getvalue())
        env = caught.exception.env
        recover.STEPS.clear()
        second = io.StringIO()
        handed = {recover.RESYNCED: env[recover.RESYNCED], recover.CARRY: env[recover.CARRY]}
        with mock.patch.dict(os.environ, handed), self.box([self.NEW]) as m, contextlib.redirect_stdout(second):
            self.assertEqual(recover.main([]), 0)
            m["check_git"].assert_not_called()
            m["supervise"].assert_called_once()
            m["code_after_push"].assert_called_once_with(self.NEW)  # the daemons start on the repaired code
        self.assertTrue(second.getvalue().splitlines()[0].endswith(f" on {self.NEW[:7]} (git repair moved {rng})"))
        row = next(s for s in recover.STEPS if s["step"] == "relaunch")
        self.assertEqual(row["detail"], f"git repair moved {rng} with code changes to 2 files; relaunched on "
                                        f"{self.NEW[:7]}")
        self.assertEqual(self.synced, ["research", "dashboard"])


class TheTierRelaunchComposes(unittest.TestCase):
    def setUp(self):
        for k in (recover.RESYNCED, recover.CARRY, "HERMES_REEXEC"):
            os.environ.pop(k, None)

    def test_a_tier_relaunch_of_the_relaunched_run_keeps_the_guard_and_the_carry(self):
        guard = {recover.RESYNCED: "aaaaaaa..bbbbbbb", recover.CARRY: json.dumps({"lock_fd": 7})}
        with mock.patch.dict(os.environ, guard), mock.patch.object(recover, "REEXEC_FROM", ""), \
                mock.patch.object(recover, "pandas_here", return_value=False), \
                mock.patch.object(recover, "find_python", return_value=("/opt/py/bin/python3", 2)), \
                mock.patch.object(recover.os, "execve", side_effect=fake_execve):
            with self.assertRaises(Exec) as caught:  # not blocked: HERMES_REEXEC was never set by the resync exec
                recover.ensure_interpreter()
        env = caught.exception.env
        self.assertEqual(env[recover.RESYNCED], "aaaaaaa..bbbbbbb")
        self.assertEqual(json.loads(env[recover.CARRY])["lock_fd"], 7)
        self.assertEqual(caught.exception.path, "/opt/py/bin/python3")
        self.assertIn("HERMES_REEXEC", env)  # its own guard, as before

    def test_the_record_still_names_where_a_tier_relaunch_came_from(self):
        carry = json.dumps({"reexec_from": "/usr/bin/python3", "steps": []})
        with mock.patch.dict(os.environ, {recover.RESYNCED: "aaaaaaa..bbbbbbb", recover.CARRY: carry}), \
                mock.patch.object(recover, "REEXEC_FROM", ""):
            got = recover.relaunched()
            self.assertEqual(recover.REEXEC_FROM, "/usr/bin/python3")
            self.assertEqual(recover.launch_env()["relaunched_from"], "/usr/bin/python3")
        self.assertEqual(got["range"], "aaaaaaa..bbbbbbb")

    def test_no_guard_means_nothing_carried_and_a_bad_carry_is_ignored(self):
        with mock.patch.dict(os.environ, {recover.CARRY: "{}"}):
            self.assertEqual(recover.relaunched(), {})
            self.assertNotIn(recover.CARRY, os.environ)
        with mock.patch.dict(os.environ, {recover.RESYNCED: "a..b", recover.CARRY: "not json"}), \
                mock.patch.object(recover, "REEXEC_FROM", ""):
            self.assertEqual(recover.relaunched(), {"range": "a..b"})


class CodeAfterPush(Repo):
    def rows(self, *versions):
        """procmgr status rows as it prints them now: stale_code is set for a live daemon when code changed between
        its version file's commit and HEAD, never for one with no version file ('?')."""
        now = git(self.repo, "rev-parse", "--short", "HEAD")
        return [{"name": f"d{i}", "alive": True, "version": v, "stale_code": code_since.stale(self.repo, v, now)}
                for i, v in enumerate(versions)] + \
               [{"name": "sweep_xs", "alive": False, "disabled": True, "version": "0000000", "stale_code": False}]

    def test_results_alone_after_the_restart_are_not_reported(self):
        started = self.head()
        commit(self.repo, "results/2026-12-17_recover.json", "{\"pushed\": true}\n", "recover all: record")
        with mock.patch.object(recover, "daemon_rows", return_value=self.rows(started[:7])):
            self.assertEqual(recover.code_after_push(started), "")
            self.assertEqual(recover.code_after_push(self.head()), "")
        self.assertEqual(recover.STEPS, [])

    def test_a_merge_before_the_push_that_brings_daemon_code_is_a_fail(self):
        started = self.head()
        short = git(self.repo, "rev-parse", "--short", "HEAD")
        base = git(self.repo, "rev-parse", "--abbrev-ref", "HEAD")
        git(self.repo, "checkout", "-q", "-b", "pr19")
        commit(self.repo, "scripts/procmgr.py", "v = 19\n", "procmgr: name the dead")
        commit(self.repo, "scripts/daemon_base.py", "v = 19\n", "daemon_base: boot logging")
        git(self.repo, "checkout", "-q", base)
        commit(self.repo, "results/2026-12-17_recover.json", "{\"run\": 1}\n", "recover all: recovery record")
        git(self.repo, "merge", "-q", "--no-edit", "pr19")  # what sync() does when the push is rejected
        newer = self.head()
        with mock.patch.object(recover, "daemon_rows", return_value=self.rows(short, short, newer[:7], "?")):
            n = recover.code_after_push(started)
        self.assertEqual(n, "2")
        row = recover.STEPS[-1]
        self.assertEqual((row["step"], row["ok"]), ("code_after_push", False))
        self.assertEqual(row["detail"], "2 commits with code arrived during this run (scripts/daemon_base.py, "
                                        f"scripts/procmgr.py); daemons run {short}; run recover.py again")
        # not the one already on the new code, not the disabled one, and not d3 with no version file: supervise()
        # never restarts that one, so the line names only what the next run restarts
        self.assertEqual(row["stale_daemons"], ["d0", "d1"])
        self.assertEqual(row["files"], ["scripts/daemon_base.py", "scripts/procmgr.py"])

    def test_many_files_are_cut_and_counted(self):
        started = self.head()
        for i in range(9):
            commit(self.repo, f"regime_tester/m{i}.py", f"x = {i}\n")
        with mock.patch.object(recover, "daemon_rows", return_value=[]):
            self.assertEqual(recover.code_after_push(started), "9")
        self.assertIn("regime_tester/m5.py and 3 more); no running daemon is on the older code; run recover.py again",
                      recover.STEPS[-1]["detail"])

    def test_only_daemons_with_no_version_file_left_is_said_plainly(self):
        started = self.head()
        commit(self.repo, "scripts/write_daily_digest.py", "x = 1\n")
        with mock.patch.object(recover, "daemon_rows", return_value=self.rows("?")):
            self.assertEqual(recover.code_after_push(started), "1")
        self.assertEqual(recover.STEPS[-1]["detail"], "1 commits with code arrived during this run (scripts/"
                         "write_daily_digest.py); no running daemon is on the older code; run recover.py again")

    def test_supervise_still_restarts_by_the_same_rule(self):
        rows = [{"name": "live", "alive": True, "stale_code": True, "version": "a1"},
                {"name": "high_low", "alive": True, "stale_code": False, "version": "?"}]
        names = []
        with mock.patch.object(recover, "run", side_effect=lambda name, cmd, **kw: names.append(name)), \
                mock.patch.object(recover, "daemon_rows", return_value=rows), \
                mock.patch.object(recover, "record"):
            recover.supervise()
        self.assertEqual(names, ["supervise", "restart:live"])


class TheL10RecordIsCommitted(Repo):
    def test_research_files_and_box_owned_name_it(self):
        import repair_git
        files = recover.research_files("2026-12-18")
        self.assertIn("results/2026-12-18_l10_refresh.json", files)
        self.assertTrue(repair_git.owned("results/2026-12-18_l10_refresh.json", repair_git.box_owned("research")))

    def test_commit_research_commits_it_with_the_record(self):
        today = recover.datetime.now(recover.timezone.utc).date().isoformat()
        for name in ("recover", "l10_refresh"):
            (self.repo / "results" / f"{today}_{name}.json").write_text("{\"provenance\": {}}\n")
        (self.repo / "results" / f"{today}_laevitas_refresh.json").write_text("{}\n")  # the scheduler's, not ours
        recover.commit_research("recover all", "2026-12-17")
        self.assertEqual(sorted(git(self.repo, "show", "--name-only", "--format=", "HEAD").split()),
                         [f"results/{today}_l10_refresh.json", f"results/{today}_recover.json"])

    def test_an_earlier_days_record_left_behind_is_committed_too(self):
        # as the 2026-12-17 record the N10 notice cites: written by a recover.py that did not commit it, and the
        # first run of this one is a later day's (a day well before any run of this test stands in for it)
        today = recover.datetime.now(recover.timezone.utc).date().isoformat()
        commit(self.repo, "results/2026-11-30_l10_refresh.json", "{\"date\": \"2026-11-30\"}\n", "committed before")
        (self.repo / "results" / "2026-12-01_l10_refresh.json").write_text("{\"date\": \"2026-12-01\"}\n")
        (self.repo / "results" / f"{today}_recover.json").write_text("{}\n")
        self.assertIn("results/2026-12-01_l10_refresh.json", recover.l10_records())
        recover.commit_research("recover all", today)
        self.assertEqual(sorted(git(self.repo, "show", "--name-only", "--format=", "HEAD").split()),
                         ["results/2026-12-01_l10_refresh.json", f"results/{today}_recover.json"])
        self.assertEqual(git(self.repo, "status", "--porcelain", "--", "results"), "")
        import repair_git
        for path in recover.l10_records():
            self.assertTrue(repair_git.owned(path, repair_git.box_owned("research")), path)


class TheDigestRecordIsCommitted(Repo):
    """results/<date>_regime-daily-digest.json had not reached GitHub since 2026-10-29, so nothing outside the box could
    see whether the 07:30 digest ran."""

    def digest(self, day, script="scripts/write_daily_digest.py", **payload):
        path = self.repo / "results" / f"{day}_regime-daily-digest.json"
        payload = {"job": "regime-daily-digest", **payload}
        stamp = {"script": script, "payload_sha256": payload_sha256(payload)}
        path.write_text(json.dumps({**payload, **({"provenance": stamp} if script else {})}))
        return f"results/{path.name}"

    def committed(self):
        return sorted(git(self.repo, "show", "--name-only", "--format=", "HEAD").split())

    def test_research_files_and_box_owned_name_it(self):
        import repair_git
        path = "results/2026-12-18_regime-daily-digest.json"
        self.assertIn(path, recover.research_files("2026-12-18"))
        self.assertTrue(repair_git.owned(path, repair_git.box_owned("research")))

    def test_the_days_left_behind_go_with_the_days_own(self):
        # the digest runs at 07:30, after the 06:35 refresh: what a run finds is usually the day before's
        today = recover.datetime.now(recover.timezone.utc).date().isoformat()
        paths = [self.digest("2026-12-01"), self.digest("2026-12-08", "scripts/record_daily_digest.py"),
                 self.digest(today)]
        (self.repo / "results" / f"{today}_recover.json").write_text("{}\n")
        recover.commit_research("recover refresh", "2026-12-16")
        self.assertEqual(self.committed(), sorted(paths + [f"results/{today}_recover.json"]))
        head = self.head()
        recover.commit_research("recover refresh", "2026-12-16")
        self.assertEqual(self.head(), head)  # committed and unchanged: no second commit

    def test_one_no_script_wrote_stays_on_the_box(self):
        today = recover.datetime.now(recover.timezone.utc).date().isoformat()
        self.digest("2026-11-12", script=None, note="written by hand")
        self.digest("2026-11-13", script="scripts/other.py")
        self.digest(today, script=None)  # today's is in research_files, and is held to the same
        (self.repo / "results" / "2026-12-02_regime-daily-digest.json").write_text('{"job": "regi')  # cut short
        (self.repo / "results" / "2026-12-03_regime-daily-digest.json").write_text("[]")
        good = self.digest("2026-12-04")
        recover.commit_research("recover refresh", "2026-12-16")
        self.assertEqual(self.committed(), [good])
        self.assertEqual(recover.STEPS, [])

    def test_one_edited_after_the_script_wrote_it_stays_and_is_named(self):
        # a model runs the digest job: a note it adds to the file afterwards is not the script's, whatever the stamp says
        commit(self.repo, "scripts/write_daily_digest.py", "x = 1\n")
        payload = {"job": "regime-daily-digest", "heat": 0.1, "heat_raw": 0.1 + 0.2, "heat_prior": None, "zone": "middle",
                   "cycle_key_present": True, "legs": {"oi": -1e-07}, "tested_last_day": "2026-12-03 token unlocks: scored",
                   "runs": {"by_job": {"desk-" + "morning-brief-for-everyone": 2}, "other": {}}}
        paths = []
        for day in ("2026-12-03", "2026-12-04", "2026-12-05", "2026-12-06"):
            paths.append(write_result("regime-daily-digest", payload, inputs=["scripts/procmgr.py"], date=day,
                                      root=str(self.repo), argv0=str(self.repo / "scripts" / "write_daily_digest.py")))
        for path, change in zip(paths[1:3], ({"note": "added by hand"}, {"heat": float("nan")})):
            with open(path) as fh:
                body = json.load(fh)
            with open(path, "w") as fh:
                json.dump({**body, **change}, fh)
        head = self.head()
        recover.commit_research("recover refresh", "2026-12-16")
        self.assertNotEqual(self.head(), head)
        self.assertEqual(self.committed(), ["results/2026-12-03_regime-daily-digest.json",
                                            "results/2026-12-06_regime-daily-digest.json"])
        self.assertEqual([(s["step"], s["ok"], s["detail"]) for s in recover.STEPS],
                         [("digest_record", True, "2 left on the box, changed after the script wrote it: "
                           "2026-12-05_regime-daily-digest.json, 2026-12-04_regime-daily-digest.json")])

    def test_one_that_holds_a_key_is_a_fail_and_is_not_committed(self):
        # the scripts read cron job names and headings of research/log.md, which a model writes: an intact file too
        head = self.head()
        shaped = {"telegram": "123456789:" + "AAnotarealtoken" * 3, "github": "ghp_" + "notarealtoken0" * 3,
                  "url": "https://api.telegram.org/bot123456789:" + "AAnotarealtoken" * 3 + "/getMe",
                  "model": "sk-ant-" + "notarealkey0" * 3, "fly": "FlyV1 fm2_" + "notarealtoken0" * 3}
        with mock.patch.object(recover, "ENV", self.repo / "env"), mock.patch.dict(os.environ):
            for name in recover.REDACTED:
                os.environ.pop(name, None)
            (self.repo / "env").write_text("".join(f"{name}=plain-{i}-notarealvalue\n"
                                                   for i, name in enumerate(recover.REDACTED)))
            cases = {**{name: f"plain-{i}-notarealvalue" for i, name in enumerate(recover.REDACTED)}, **shaped}
            for what, secret in cases.items():
                with self.subTest(what):
                    recover.STEPS.clear()
                    self.digest("2026-12-04", tested_last_day=f"pull with {secret}")
                    recover.commit_research("recover refresh", "2026-12-16")
                    self.assertEqual(self.head(), head)
                    self.assertEqual([(s["step"], s["ok"]) for s in recover.STEPS], [("digest_record", False)])
                    self.assertIn("results/2026-12-04_regime-daily-digest.json holds a key or token",
                                  recover.STEPS[0]["detail"])
                    self.assertNotIn("notareal", json.dumps(recover.STEPS))
        self.assertIn("TELEGRAM_BOT_TOKEN", recover.REDACTED)
        self.assertNotIn("TELEGRAM_BOT_TOKEN", recover.env_presence())  # the keys line lists what recover needs


class ARelaunchedRunIsOneRunInTheLog(unittest.TestCase):
    def test_box_report_counts_one_run(self):
        spec = importlib.util.spec_from_file_location("box_report_for_relaunch", os.path.join(SCRIPTS, "box_report.py"))
        box_report = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(box_report)
        with tempfile.TemporaryDirectory() as tmp:
            log = pathlib.Path(tmp) / "recover.log"
            log.write_text("\n".join([
                "recover all 2026-12-18T06:35:00Z with /x/python3",
                "OK   sync:research   was 4 behind and 0 ahead of origin; merged",
                "relaunch: merged aaaaaaa..bbbbbbb with code changes to 6 files; re-launching recover.py on bbbbbbb",
                "recover all relaunched 2026-12-18T06:35:03Z with /x/python3 on bbbbbbb (merged aaaaaaa..bbbbbbb)",
                "OK   relaunch         merged aaaaaaa..bbbbbbb with code changes to 6 files; relaunched on bbbbbbb",
                "SUMMARY recover all: panel_end=2026-12-17 fresh=True pushed=True record_pushed=True "
                "relaunched=aaaaaaa..bbbbbbb code_after_push=none failed=none"]) + "\n")
            runs, _, _ = box_report.recover_runs(log)
        self.assertEqual(len(runs), 1)
        self.assertIn("relaunched=aaaaaaa..bbbbbbb", runs[0]["summary"])


if __name__ == "__main__":
    unittest.main()
