"""Who holds a daemon's lock, when its pidfile says it is dead (2026-12-17).

At 12:21 UTC recover's daemons step read liq_history and liq_daily_sum as dead (their pidfiles named exited
processes) while supervise found both locks held and started nothing; the 12:26 pass said dead [] too. Two passes
starting the same daemon at once, before the start lock of PR 19, leave exactly that: the second start overwrites the
pidfile and its process exits on the lock the first one holds. procmgr could then neither stop nor restart the daemon
that ran ('not running', then 'already running'), and status called it dead every day.

procmgr now reads /proc/locks for the process holding NAME's lock. One that runs NAME's registered command is the
daemon (lock 'pidfile_stale': alive, and supervise points the pidfile at it with a PIDFILE line); anything else is an
orphan ('blocked': not started, not killed). A child that kept a copy of the lock's fd after its daemon exited shows
in /proc/locks under the exited taker's pid (in a container the line is left out), and is found through /proc/PID/fd;
it is not the pid run_loop wrote into the lock file.

As in test_procmgr_lifecycle, procmgr runs as a subprocess in a temp directory with /proc pointed at a fake tree. The
locks are real flock locks held by real short-lived processes; the fake /proc/locks names them by the lock file's real
device and inode, and the fake /proc/PID/fd links point at the real lock file.
"""

import contextlib
import fcntl
import importlib
import io
import json
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

try:
    from tests.test_procmgr_lifecycle import SCRIPTS, Base, alive, write
except ImportError:  # discovered with -s tests: the tests folder itself is on sys.path
    from test_procmgr_lifecycle import SCRIPTS, Base, alive, write

sys.path.insert(0, SCRIPTS)
import procmgr  # noqa: E402

# a real run_loop daemon: it takes ops/locks/NAME.lock and writes its heartbeat (pid, version) as on the box
DAEMON = ("import sys\nsys.path.insert(0, {scripts!r})\nfrom daemon_base import run_loop\n"
          "run_loop({name!r}, interval_sec=60, cycle=lambda ctx: {{}}, align=False)\n")
# another program holding the same lock file: flock it, say so, sleep
HOLDER = ("import fcntl, os, sys, time\nfd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT)\n"
          "fcntl.flock(fd, fcntl.LOCK_EX)\nopen(sys.argv[2], 'w').close()\ntime.sleep(60)\n")


def wait_for(cond, what, timeout=15):
    end = time.time() + timeout
    while not cond():
        if time.time() > end:
            raise AssertionError(f"timed out waiting for {what}")
        time.sleep(0.05)


def dead_pid():
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


def read(path):
    with open(path) as f:
        return f.read()


def stat_line(pid, ppid, pgrp):
    """A /proc/PID/stat line: state S, ppid, process group, start time (field 22) 100."""
    return f"{pid} (python3) S {ppid} {pgrp} " + " ".join(["0"] * 16) + " 100 0 0\n"


class LockBase(Base):
    def lockfile(self, n):
        return os.path.join(self.ops, "locks", f"{n}.lock")

    def register_daemon(self, n):
        script = os.path.join(self.dir, f"{n}.py")
        write(script, DAEMON.format(scripts=SCRIPTS, name=n))
        self.assertEqual(self.pm("register", n, "--", sys.executable, script).returncode, 0)
        return [sys.executable, script]

    def start_daemon(self, n):
        p = self.pm("start", n)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        hb = os.path.join(self.ops, f"{n}_heartbeat")
        wait_for(lambda: os.path.exists(hb), f"{n}'s heartbeat")  # written after run_loop took the lock
        return self.pid(n)

    def hold(self, n):
        """Another program takes NAME's lock; returns its pid once it holds it. It is this test's child, so the test
        reaps it (release)."""
        os.makedirs(os.path.dirname(self.lockfile(n)), exist_ok=True)
        ready = os.path.join(self.dir, f"{n}.held")
        p = subprocess.Popen([sys.executable, "-c", HOLDER, self.lockfile(n), ready], cwd=self.dir,
                             start_new_session=True)
        self.own.append(p)
        wait_for(lambda: os.path.exists(ready), "the holder to take the lock")
        return p.pid

    def release(self, pid):
        for p in self.own:
            if p.pid == pid:
                p.kill()
                p.wait()

    def proc_lock(self, n, taker, holders=()):
        """The fake /proc: one FLOCK line naming taker for NAME's lock file (none when taker is None: a container's
        /proc/locks leaves out a lock whose taker has exited), and for each (pid, argv) in holders its cmdline and an
        fd link to the lock file."""
        st = os.stat(self.lockfile(n))
        dev = f"{os.major(st.st_dev):02x}:{os.minor(st.st_dev):02x}:{st.st_ino}"
        flock = "" if taker is None else f"2: FLOCK  ADVISORY  WRITE {taker} {dev} 0 EOF\n"
        write(os.path.join(self.proc, "locks"),
              f"1: POSIX  ADVISORY  WRITE 9 00:01:{st.st_ino} 0 EOF\n" + flock
              + f"3: -> FLOCK  ADVISORY  WRITE 31337 {dev} 0 EOF\n")
        for pid, argv in holders:
            write(os.path.join(self.proc, str(pid), "cmdline"), "\0".join(argv) + "\0")
            os.makedirs(os.path.join(self.proc, str(pid), "fd"), exist_ok=True)
            os.symlink(self.lockfile(n), os.path.join(self.proc, str(pid), "fd", "3"))

    def proc_stat(self, *rows):
        """Fake /proc/PID/stat for each (pid, ppid): the process group is the real one, as stop's group check reads it
        from /proc and signals through the kernel."""
        for pid, ppid in rows:
            write(os.path.join(self.proc, str(pid), "stat"), stat_line(pid, ppid, os.getpgid(pid)))

    def stale_pidfile(self, n):
        """What the losing start of a double start leaves: its own exited pid in the pidfile, no identity file (the
        procmgr of the morning of 2026-12-17 wrote none)."""
        gone = dead_pid()
        write(os.path.join(self.ops, "pids", f"{n}.pid"), str(gone))
        os.remove(os.path.join(self.ops, "pids", f"{n}.id"))
        return gone


class PidfileStale(LockBase):
    def test_the_daemon_under_another_pid_is_alive_and_the_pass_repoints_its_pidfile(self):
        cmd = self.register_daemon("a")
        running = self.start_daemon("a")
        gone = self.stale_pidfile("a")
        self.proc_lock("a", running, [(running, cmd)])

        row = self.status("a")
        self.assertEqual((row["pid"], row["alive"], row["lock"], row["holder_pid"]), (gone, True, "pidfile_stale", running))

        line = self.supervise()
        self.assertEqual(line, "supervise: checked 1, dead [], started [], skipped disabled [], "
                               f"pidfile repaired ['a'] (a {gone} -> {running})")
        self.assertEqual(self.pid("a"), running)
        with open(os.path.join(self.ops, "pids", "a.id")) as f:
            self.assertEqual(json.load(f)["pid"], running)
        self.assertRegex(self.lines("PIDFILE", "a ")[0], rf"Z PIDFILE a {gone} -> {running} by=test$")
        self.assertIn("pidfile repaired ['a']", self.lines("SUPERVISE")[-1])
        self.assertEqual(len(self.lines("START", "a ")), 1)  # the first start only: nothing was started again

        self.assertEqual(self.supervise(), "supervise: checked 1, dead [], started [], skipped disabled []")
        self.assertEqual(len(self.lines("PIDFILE")), 1)
        row = self.status("a")
        self.assertEqual((row["alive"], row["lock"], row["holder_pid"]), (True, "own", running))
        self.assertTrue(alive(running))

    def test_restart_adopts_then_stops_the_daemon_it_could_not_see(self):
        # before: stop said 'not running', start said 'already running', and the old copy ran on
        cmd = self.register_daemon("a")
        running = self.start_daemon("a")
        gone = self.stale_pidfile("a")
        self.proc_lock("a", running, [(running, cmd)])
        self.proc_stat((running, 1))  # start() made it: its group holds it alone, so the group is signalled
        p = self.pm("restart", "a")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn(f"a: stopped (pid {running}, terminated)\n", p.stdout)
        self.assertIn("a: started pid", p.stdout)
        wait_for(lambda: not alive(running), "the old copy to exit")
        self.assertNotIn(self.pid("a"), (running, gone))
        self.assertTrue(alive(self.pid("a")))
        self.assertRegex(self.lines("PIDFILE", "a ")[0], rf"PIDFILE a {gone} -> {running} by=test$")
        self.assertRegex(self.lines("STOP", "a ")[0], rf"STOP a pid={running} by=test$")


class AdoptedStop(LockBase):
    """A copy started by hand shares its shell's process group with whatever else that shell ran. Once adopted, stop
    used to signal that whole group (review of 2026-12-17: an unrelated sleep and the shell were killed too)."""

    def hand_start(self, n):
        """sh runs NAME's daemon and an unrelated sleeper in the background, all in sh's one process group (no job
        control), and the pidfile names an exited process. Returns (daemon pid, sleeper pid, sh)."""
        cmd = self.register_daemon(n)
        os.makedirs(os.path.join(self.ops, "pids"), exist_ok=True)
        write(os.path.join(self.ops, "pids", f"{n}.pid"), str(dead_pid()))
        other = os.path.join(self.dir, "other.pid")
        sleeper = f"import os, time; open({other!r}, 'w').write(str(os.getpid())); time.sleep(120)"
        sh = subprocess.Popen(["sh", "-c", '"$0" "$1" & "$0" -c "$2" & wait', sys.executable, cmd[1], sleeper],
                              cwd=self.dir, start_new_session=True, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL)
        self.own.append(sh)
        hb = os.path.join(self.ops, f"{n}_heartbeat")
        wait_for(lambda: os.path.exists(hb) and os.path.exists(other) and read(other), "the hand start")
        running, sleeping = json.loads(read(hb))["pid"], int(read(other))
        self.assertEqual(os.getpgid(running), os.getpgid(sleeping))
        self.proc_lock(n, running, [(running, cmd)])
        self.proc_stat((running, sh.pid), (sleeping, sh.pid), (sh.pid, os.getpid()))
        return running, sleeping, sh

    def test_stop_after_the_pass_adopted_it_signals_the_pid_not_the_shells_group(self):
        running, sleeping, sh = self.hand_start("a")
        self.assertIn("pidfile repaired ['a']", self.supervise())
        with open(os.path.join(self.ops, "pids", "a.id")) as f:
            self.assertEqual({k: v for k, v in json.load(f).items() if k in ("pid", "adopted")},
                             {"pid": running, "adopted": True})
        p = self.pm("stop", "a")
        self.assertEqual(p.stdout.strip().splitlines()[-1],
                         f"a: stopped (pid {running}, terminated; pid only, its process group holds other processes)")
        self.assertRegex(self.lines("STOP", "a ")[0], rf"STOP a pid={running} by=test pid_only$")
        wait_for(lambda: not alive(running), "the adopted daemon to exit")
        time.sleep(0.3)
        self.assertTrue(alive(sleeping))
        self.assertIsNone(sh.poll())

    def test_restart_adopts_and_stops_the_pid_only_then_starts_its_own(self):
        running, sleeping, sh = self.hand_start("a")
        p = self.pm("restart", "a")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn(f"a: stopped (pid {running}, terminated; pid only, its process group holds other processes)",
                      p.stdout)
        self.assertIn("a: started pid", p.stdout)
        time.sleep(0.3)
        self.assertTrue(alive(sleeping))
        self.assertIsNone(sh.poll())
        new = self.pid("a")
        self.assertNotIn(new, (running, None))
        with open(os.path.join(self.ops, "pids", "a.id")) as f:
            self.assertNotIn("adopted", json.load(f))  # procmgr's own start: its group is its own again

    def test_disable_stops_a_copy_running_under_another_pid(self):
        # disable used to stop only when the pidfile's pid was alive, and supervise skips a disabled name: the copy ran
        # on
        cmd = self.register_daemon("a")
        running = self.start_daemon("a")
        self.stale_pidfile("a")
        self.proc_lock("a", running, [(running, cmd)])
        self.proc_stat((running, 1))
        p = self.pm("disable", "a", "review: off until the copy is understood")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn(f"a: stopped (pid {running}, terminated)\n", p.stdout)
        self.assertIn("a: disabled (review: off until the copy is understood)", p.stdout)
        wait_for(lambda: not alive(running), "the copy to exit")
        os.remove(os.path.join(self.proc, "locks"))
        row = self.status("a")
        self.assertEqual((row["alive"], row["disabled"], row["lock"]), (False, True, "free"))


class Orphan(LockBase):
    def test_a_lock_held_by_another_program_is_blocked_not_started_and_not_killed(self):
        self.register_daemon("a")
        os.makedirs(os.path.join(self.ops, "pids"), exist_ok=True)
        gone = dead_pid()
        write(os.path.join(self.ops, "pids", "a.pid"), str(gone))
        holder = self.hold("a")
        self.proc_lock("a", holder, [(holder, ["python3", "-c", "hold the lock"])])

        row = self.status("a")
        self.assertEqual((row["alive"], row["lock"], row["holder_pid"], row["holder_cmd"]),
                         (False, "orphan", holder, "python3 -c hold the lock"))
        note = f"a lock held by pid {holder} 'python3 -c hold the lock', not its daemon"
        self.assertEqual(row["holder_note"], note)

        line = self.supervise()
        self.assertEqual(line, "supervise: checked 1, dead [], started [], skipped disabled [], "
                               f"blocked ['a'] ({note}; not started, not killed)")
        self.assertEqual(self.lines("START"), [])
        self.assertEqual(self.lines("PIDFILE"), [])
        self.assertEqual(self.pid("a"), gone)
        with open(os.path.join(self.ops, "supervise_last.json")) as f:
            self.assertEqual(json.load(f)["blocked"], {"a": note})

        p = self.pm("start", "a")
        self.assertEqual(p.returncode, procmgr.BLOCKED)
        self.assertEqual(p.stdout.strip(), f"a: not started: {note}; not killed, see ops/RUNBOOK.md")
        self.assertEqual(self.pm("stop", "a").stdout.strip(), f"a: not running; {note}, not signalled")
        time.sleep(0.3)
        self.assertTrue(alive(holder))
        self.assertEqual(self.lines("STOP"), [])

        self.release(holder)  # the owner stops it: the next pass starts the daemon
        os.remove(os.path.join(self.proc, "locks"))
        self.assertEqual(self.supervise(), "supervise: checked 1, dead ['a'], started ['a'], skipped disabled []")

    def test_a_key_on_the_holders_command_line_is_masked(self):
        self.register_daemon("a")
        holder = self.hold("a")
        token = "ghp_" + "0123456789abcdefABCDEF" * 2
        self.proc_lock("a", holder, [(holder, ["python3", "/opt/x/pull.py", "--api-key", "k3y-v4lue-0123",
                                               f"TOKEN={token}", token, "--days", "30"])])
        masked = "python3 /opt/x/pull.py --api-key *** TOKEN=*** *** --days 30"
        p = self.pm("status", "a")
        row = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertEqual(row["holder_cmd"], masked)
        line = self.supervise()
        self.assertIn(f"lock held by pid {holder} '{masked}', not its daemon", line)
        for out in (p.stdout, line, read(os.path.join(self.ops, "supervise_last.json"))):
            self.assertNotIn("k3y-v4lue", out)
            self.assertNotIn("0123456789abcdef", out)

    def test_a_child_that_kept_the_lock_after_its_daemon_exited_is_found_by_its_fd(self):
        # a fork without exec copies the fd. /proc/locks keeps the exited taker's pid in the root pid namespace and
        # leaves the line out in a container (0 is checked too). The child runs the same command line as the daemon,
        # so what makes it an orphan is that it is not the pid the daemon wrote into the lock file.
        cmd = self.register_daemon("a")
        os.makedirs(os.path.join(self.ops, "pids"), exist_ok=True)
        taker = dead_pid()
        write(os.path.join(self.ops, "pids", "a.pid"), str(taker))
        child = self.hold("a")
        write(self.lockfile("a"), str(taker))  # what run_loop wrote when the taker took the lock
        for shown, who in ((taker, f"pid {taker}"), (0, "a process"), (None, "a process")):
            with self.subTest(taker=shown):
                shutil.rmtree(os.path.join(self.proc, str(child)), ignore_errors=True)
                self.proc_lock("a", shown, [(child, cmd)])
                row = self.status("a")
                self.assertEqual((row["alive"], row["lock"], row["holder_pid"]), (False, "orphan", child))
                self.assertIn(f"(a copy of the fd of {who}, which took it and exited)", row["holder_note"])
                line = self.supervise()
                self.assertIn(f"blocked ['a'] (a lock held by pid {child} '", line)
                # a long command keeps its end, which names the script
                self.assertTrue(line.endswith(f"a.py' (a copy of the fd of {who}, which took it and exited), "
                                              "not its daemon; not started, not killed)"), line)
        self.assertTrue(alive(child))
        self.assertEqual(self.lines("START"), [])


class FreeAndUnknown(LockBase):
    def test_free_is_dead_and_started(self):
        self.register_daemon("a")
        write(os.path.join(self.proc, "locks"), "")
        self.assertEqual(self.status("a")["lock"], "free")
        self.assertEqual(self.supervise(), "supervise: checked 1, dead ['a'], started ['a'], skipped disabled []")
        self.start_daemon("a")  # already running: waits only for its heartbeat
        self.assertEqual(self.status("a")["lock"], "own")

    def test_without_proc_locks_a_held_lock_counts_as_running_as_before(self):
        self.register_daemon("a")
        os.makedirs(os.path.join(self.ops, "pids"), exist_ok=True)
        write(os.path.join(self.ops, "pids", "a.pid"), str(dead_pid()))
        self.hold("a")
        no_proc = os.path.join(self.dir, "no_proc")
        row = json.loads(self.pm("status", "a", proc=no_proc).stdout.strip().splitlines()[-1])
        self.assertEqual((row["alive"], row["lock"], row["holder_pid"]), (False, "held", None))
        self.assertEqual(row["holder_note"], "a lock held by a process procmgr cannot name (this system has no "
                                             "/proc/locks); supervise counts it as running and starts nothing")
        self.assertEqual(self.supervise(proc=no_proc), "supervise: checked 1, dead [], started [], skipped disabled []")
        self.assertEqual(self.lines("START"), [])

    def test_on_linux_a_holder_nobody_can_see_is_held_and_the_row_says_so(self):
        # /proc/locks exists but has no line for the file, and no process in this /proc has it open: a holder in
        # another pid namespace sharing ops/, or another user's process. Status cannot call it alive, supervise counts
        # it as running: the row's note says why the two differ, and recover names it apart from the dead.
        self.register_daemon("a")
        os.makedirs(os.path.join(self.ops, "pids"), exist_ok=True)
        write(os.path.join(self.ops, "pids", "a.pid"), str(dead_pid()))
        self.hold("a")
        write(os.path.join(self.proc, "locks"), "")
        row = self.status("a")
        self.assertEqual((row["alive"], row["lock"], row["holder_pid"]), (False, "held", None))
        self.assertEqual(row["holder_note"], "a lock held by a process procmgr cannot name (no /proc/locks line and "
                                             "no process this user can read has the lock file open (a holder in "
                                             "another pid namespace, or another user's process)); supervise counts "
                                             "it as running and starts nothing")
        self.assertEqual(self.supervise(), "supervise: checked 1, dead [], started [], skipped disabled []")


class ProcLocksParsing(unittest.TestCase):
    """lock_holder in this process, against a fake /proc and a real lock file nobody holds: it reads, never locks."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = self.tmp.name
        self.proc = os.path.join(root, "proc")
        ops = os.path.join(root, "ops")
        os.makedirs(os.path.join(ops, "locks"))
        self.lock = os.path.join(ops, "locks", "a.lock")
        open(self.lock, "w").close()
        st = os.stat(self.lock)
        self.dev = f"{os.major(st.st_dev):02x}:{os.minor(st.st_dev):02x}:{st.st_ino}"
        self.ino = st.st_ino
        self.patches = [mock.patch.object(procmgr, "PROC", self.proc), mock.patch.object(procmgr, "ROOT", root),
                        mock.patch.object(procmgr, "OPS", ops)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def process(self, pid, argv, has_lock=True):
        write(os.path.join(self.proc, str(pid), "cmdline"), "\0".join(argv) + "\0")
        os.makedirs(os.path.join(self.proc, str(pid), "fd"), exist_ok=True)
        os.symlink(self.lock if has_lock else os.devnull, os.path.join(self.proc, str(pid), "fd", "3"))

    def test_only_a_held_flock_on_this_file_counts(self):
        self.assertIsNone(procmgr.lock_holder("a"))  # no /proc/locks: nothing known
        write(os.path.join(self.proc, "locks"), "")
        self.assertEqual(procmgr.lock_holder("a"), {})
        self.process(4242, ["python3", "scripts/a.py"])
        write(os.path.join(self.proc, "locks"), "\n".join([
            f"1: POSIX  ADVISORY  WRITE 999 {self.dev} 0 EOF",  # fcntl/lockf, not flock
            f"2: FLOCK  ADVISORY  WRITE 7777 00:2a:{self.ino} 0 EOF",  # same inode on another device
            f"3: FLOCK  ADVISORY  WRITE 4242 {self.dev} 0 EOF",
            f"3: -> FLOCK  ADVISORY  WRITE 5151 {self.dev} 0 EOF",  # waiting for it, not holding it
            "4: OFDLCK ADVISORY  READ  -1 00:05:1234 0 EOF",
            "garbage line", ""]))
        self.assertEqual(procmgr.lock_holder("a"),
                         {"pid": 4242, "argv": ["python3", "scripts/a.py"], "inherited": False, "taker": 4242})

    def test_a_reused_taker_pid_without_the_file_open_is_not_the_holder(self):
        # the taker exited and its pid went to an unrelated process; the lock lives on in a child's copy of the fd
        self.process(4242, ["bash"], has_lock=False)
        self.process(4343, ["python3", "scripts/a.py"])
        write(os.path.join(self.proc, "locks"), f"1: FLOCK  ADVISORY  WRITE 4242 {self.dev} 0 EOF\n")
        self.assertEqual(procmgr.lock_holder("a"),
                         {"pid": 4343, "argv": ["python3", "scripts/a.py"], "inherited": True, "taker": 4242})

    def test_without_a_line_the_fd_scan_tells_the_taker_by_the_pid_in_the_lock_file(self):
        # no FLOCK line for the file: a container leaving out an exited taker's lock, or a filesystem reporting
        # another device than stat. run_loop wrote its pid into the lock file when it took the lock.
        write(os.path.join(self.proc, "locks"), "")
        self.process(4343, ["python3", "scripts/a.py"])
        write(self.lock, "4343")
        self.assertEqual(procmgr.lock_holder("a"),
                         {"pid": 4343, "argv": ["python3", "scripts/a.py"], "inherited": False, "taker": None})
        write(self.lock, "4242")  # the daemon that wrote it is gone; 4343 has a copy of its fd
        self.assertEqual(procmgr.lock_holder("a"),
                         {"pid": 4343, "argv": ["python3", "scripts/a.py"], "inherited": True, "taker": None})
        self.assertEqual(procmgr.lock_holder("a", scan=False), {})  # status of a running daemon does not scan

    def test_a_holder_nobody_can_find_is_unknown_not_the_taker(self):
        # the taker is gone (or its pid now names a process without the file) and no readable process has the file
        # open: the note must not send anyone to the taker's pid
        write(os.path.join(self.proc, "locks"), f"1: FLOCK  ADVISORY  WRITE 4242 {self.dev} 0 EOF\n")
        self.assertEqual(procmgr.lock_holder("a"), {"pid": None, "argv": None, "inherited": True, "taker": 4242})
        self.assertEqual(procmgr._holder_note("a", procmgr.lock_holder("a")),
                         "a lock held by an unknown process (pid 4242, which took it, has exited; no process this "
                         "user can read has the lock file open), not its daemon")
        self.process(4242, ["bash"], has_lock=False)  # the pid given to another process
        self.assertIsNone(procmgr.lock_holder("a")["pid"])


class Masked(unittest.TestCase):
    def test_values_that_look_like_keys_are_masked_and_paths_stay(self):
        argv = ["python3", "/opt/data/workspace/regime-tester/scripts/liq_history_pull.py", "--token", "abc",
                "api_key=zzz", "--x=envsecret99", "123e4567-e89b-12d3-a456-426614174000", "--days", "30",
                "-c", "print('hold the lock')"]
        with mock.patch.dict(os.environ, {"LAEVITAS_API_KEY": "envsecret99"}):
            self.assertEqual(procmgr._masked(argv), [
                "python3", "/opt/data/workspace/regime-tester/scripts/liq_history_pull.py", "--token", "***",
                "api_key=***", "--x=***", "***", "--days", "30", "-c", "print('hold the lock')"])
        self.assertEqual(procmgr._masked(None), [])


class SuperviseLine(unittest.TestCase):
    def test_the_new_clauses_come_last_and_only_when_non_empty(self):
        res = {"checked": ["a", "b", "c"], "dead": [], "started": [], "disabled": ["c"], "elsewhere": [], "failed": [],
               "repaired": {}, "blocked": {}}
        routine = "supervise: checked 3, dead [], started [], skipped disabled ['c']"
        self.assertEqual(procmgr.supervise_line(res), routine)
        res.update(repaired={"a": (612, 604)}, blocked={"b": "b lock held by pid 9 'sleep 600', not its daemon"},
                   boot={"at": "2026-12-17T08:26:20Z", "previous_last_seen": "2026-12-17T07:40:00Z"})
        self.assertEqual(procmgr.supervise_line(res),
                         routine + ", pidfile repaired ['a'] (a 612 -> 604), blocked ['b'] (b lock held by pid 9 "
                         "'sleep 600', not its daemon; not started, not killed); box restarted at 2026-12-17T08:26:20Z "
                         "(previous boot last seen 2026-12-17T07:40:00Z)")

    def test_the_supervisor_cycle_names_them(self):
        import supervisor
        res = {"checked": ["a", "b"], "dead": [], "started": [], "elsewhere": [], "failed": [], "disabled": [],
               "boot": None, "repaired": {"a": (612, 604)}, "blocked": {"b": "b lock held by pid 9 'x', not its daemon"}}
        with mock.patch.object(supervisor.procmgr, "supervise_pass", return_value=res):
            out = supervisor.cycle({})
        self.assertEqual(out, {"checked": 2, "started": [], "dead": [], "pidfile_repaired": ["a"], "blocked": ["b"]})


class RecoverAndHourly(unittest.TestCase):
    def test_recover_names_the_blocked_daemon_apart_from_the_dead(self):
        sys.path.insert(0, os.path.dirname(SCRIPTS))
        import recover
        rows = [{"name": "live", "alive": True, "lock": "own", "stale_code": False},
                {"name": "liq_daily_sum", "alive": True, "lock": "pidfile_stale", "holder_pid": 604,
                 "stale_code": True, "version": "cc2dbfd"},
                {"name": "liq_history", "alive": False, "lock": "orphan", "holder_pid": 4242,
                 "holder_cmd": "python3 -c x", "holder_note": "liq_history lock held by pid 4242 'python3 -c x', "
                                                              "not its daemon", "stale_code": False},
                {"name": "panel_append", "alive": False, "lock": "free"},
                {"name": "sweep_xs", "alive": False, "lock": "free", "disabled": True}]
        status = mock.Mock(stdout="\n".join(json.dumps(r) for r in rows), returncode=0)
        ran, recorded = [], []
        with mock.patch.object(recover, "run", side_effect=lambda name, cmd, **kw: ran.append(name)), \
                mock.patch.object(recover.subprocess, "run", return_value=status), \
                mock.patch.object(recover, "code_changed", return_value=True), \
                mock.patch.object(recover, "record", side_effect=lambda *a, **kw: recorded.append((a, kw))):
            recover.supervise()
        (name, ok, detail), extra = recorded[0]
        self.assertEqual((name, ok), ("daemons", False))
        self.assertEqual(detail, "2 alive; dead: ['panel_append']; blocked: liq_history lock held by pid 4242 "
                                 "'python3 -c x', not its daemon (not started, not killed)")
        self.assertEqual(extra["blocked"], {"liq_history": {"pid": 4242, "cmd": "python3 -c x"}})
        self.assertEqual((extra["dead"], extra["held"]), (["panel_append"], []))
        # the daemon found under another pid is alive, so a code change restarts it like any other
        self.assertEqual(ran, ["supervise", "restart:liq_daily_sum"])

    def test_recover_names_a_held_lock_and_redacts_the_holders_command(self):
        sys.path.insert(0, os.path.dirname(SCRIPTS))
        import recover
        rows = [{"name": "live", "alive": True, "lock": "own"},
                {"name": "liq_history", "alive": False, "lock": "held", "holder_pid": None,
                 "holder_note": "liq_history lock held by a process procmgr cannot name (...)"},
                {"name": "x", "alive": False, "lock": "orphan", "holder_pid": 9,
                 "holder_cmd": "pull.py s3cr3t-value-77",
                 "holder_note": "x lock held by pid 9 'pull.py s3cr3t-value-77', not its daemon"}]
        with mock.patch.dict(os.environ, {"COINALYZE_API_KEY": "s3cr3t-value-77"}):
            ok, detail, extra = recover.daemons_step(rows)
        self.assertFalse(ok)
        self.assertEqual(detail, "1 alive; dead: none; blocked: x lock held by pid 9 'pull.py s3cr3t-value-77', not "
                                 "its daemon (not started, not killed); lock held by a process procmgr cannot name: "
                                 "['liq_history'] (supervise counts them as running; see holder_note in procmgr "
                                 "status)")  # record() redacts the detail
        self.assertEqual(extra["held"], ["liq_history"])
        self.assertEqual(extra["blocked"], {"x": {"pid": 9, "cmd": "pull.py ***"}})
        self.assertEqual(recover.daemons_step(rows[:1]), (True, "1 alive; dead: none",
                                                          {"alive": ["live"], "dead": [], "held": [], "blocked": {}}))

    def test_hourly_posts_a_blocked_daemon_once_and_a_repair_once(self):
        try:
            hh = importlib.import_module("hourly_health")
        except Exception as exc:  # noqa: BLE001 - needs pandas and regime_tester; run on the box
            self.skipTest(f"hourly_health not importable here: {exc}")
        ok = {"status": "PASS", "panel_end": "2026-12-16", "age": 1}
        routine = "supervise: checked 14, dead [], started [], skipped disabled ['sweep_xs']"
        blocked = (routine + ", blocked ['liq_history'] (liq_history lock held by pid 4242 'python3 -c x', not its "
                   "daemon; not started, not killed)")
        repaired = routine + ", pidfile repaired ['liq_history'] (liq_history 612 -> 604)"
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "ops"))

            def line(sup):
                out = io.StringIO()
                with mock.patch.object(hh, "ROOT", pathlib.Path(tmp)), contextlib.redirect_stdout(out):
                    hh.post_line(ok, sup, None)
                return out.getvalue().strip()
            line(routine)
            self.assertTrue(line(routine).startswith("QUIET "))
            posted = line(blocked)
            self.assertTrue(posted.startswith("POST "), posted)
            self.assertIn("liq_history lock held by pid 4242 'python3 -c x', not its daemon", posted)
            self.assertTrue(line(blocked).startswith("QUIET "))  # still blocked an hour later: not news
            self.assertTrue(line(routine).startswith("POST "))  # cleared
            self.assertTrue(line(repaired).startswith("POST "))
            self.assertTrue(line(routine).startswith("QUIET "))


class ForkedChildDropsTheLock(unittest.TestCase):
    def test_a_child_forked_without_exec_does_not_keep_the_lock_after_the_daemon_exits(self):
        with tempfile.TemporaryDirectory() as tmp:
            write(os.path.join(tmp, "d.py"), "\n".join([
                "import os, signal, sys, time",
                f"sys.path.insert(0, {SCRIPTS!r})",
                "from daemon_base import run_loop",
                "def cycle(ctx):",
                "    pid = os.fork()",
                "    if pid == 0:  # a child that outlives the daemon (a worker, a forked writer)",
                "        null = os.open(os.devnull, os.O_WRONLY)",
                "        os.dup2(null, 1); os.dup2(null, 2)  # so the test's pipes close when the daemon exits",
                "        time.sleep(30)",
                "        os._exit(0)",
                "    open('child.pid', 'w').write(str(pid))",
                "    os.kill(os.getpid(), signal.SIGTERM)",
                "    return {}",
                "run_loop('t', interval_sec=1, cycle=cycle, align=False)",
                ""]))
            p = subprocess.run([sys.executable, "-B", "d.py"], cwd=tmp, capture_output=True, text=True, timeout=60)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            with open(os.path.join(tmp, "child.pid")) as f:
                child = int(f.read())
            try:
                self.assertTrue(alive(child))
                fd = os.open(os.path.join(tmp, "ops", "locks", "t.lock"), os.O_RDWR)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # raises BlockingIOError if the child kept it
                finally:
                    os.close(fd)
            finally:
                os.kill(child, signal.SIGKILL)


if __name__ == "__main__":
    unittest.main()
