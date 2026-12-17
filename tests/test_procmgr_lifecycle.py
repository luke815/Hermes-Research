"""procmgr's lifecycle record and its guards against a box restart (2026-12-17).

The daemons died together when the whole box restarted: every process killed at once, pids starting again from low
numbers. Only the hourly job restarted them; its line named only what that pass started itself (the supervisor daemon
it had just started took the other half, so 'started [7]' hid 13 deaths); ops/daemons.log recorded no start, stop or
boot; and an old pidfile could name an unrelated process after the restart, which stop would then have signalled.

procmgr reads ROOT from its working directory, so it runs as a subprocess in a temp directory, with /proc pointed at
a fake tree (procmgr.PROC) and real short-lived sleeper processes as the daemons. Nothing outside the temp directory
is written, and every sleeper is killed at the end.
"""

import ast
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(REPO, "scripts")
# procmgr's own main(), with /proc replaced: argv is scripts dir, fake /proc, then procmgr's arguments
RUN = ("import sys; sys.path.insert(0, sys.argv[1]); import procmgr; procmgr.PROC = sys.argv[2]; "
       "sys.exit(procmgr.main(['procmgr.py'] + sys.argv[3:]))")
# the same, on a disk too full for ops/boot.json (and nothing else)
RUN_BOOT_UNWRITABLE = "\n".join([
    "import sys", "sys.path.insert(0, sys.argv[1])", "import procmgr", "procmgr.PROC = sys.argv[2]",
    "write = procmgr._write_atomic",
    "def full(path, obj):",
    "    if path.endswith('boot.json'):",
    "        raise OSError(28, 'No space left on device')",
    "    return write(path, obj)",
    "procmgr._write_atomic = full",
    "sys.exit(procmgr.main(['procmgr.py'] + sys.argv[3:]))"])
# supervise passes in one process while fork fails (EAGAIN under load): the open fds before and after, then the line
RUN_FORK_FAILS = "\n".join([
    "import os, sys", "sys.path.insert(0, sys.argv[1])", "import procmgr", "procmgr.PROC = sys.argv[2]",
    "def fork():",
    "    raise OSError(11, 'Resource temporarily unavailable')",
    "real, os.fork = os.fork, fork",
    "fds = lambda: len(os.listdir('/dev/fd'))",
    "procmgr.supervise_pass()",
    "before = fds()",
    "for _ in range(3):",
    "    line = procmgr.supervise_pass()['line']",
    "print('fds', before, fds())",
    "print(line)"])


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


def fake_stat(pid, start):
    """A /proc/PID/stat line: state S, ppid 1, start time (field 22) as given."""
    return f"{pid} (python3) S 1 " + " ".join(["0"] * 17) + f" {start} 0 0\n"


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.ops = os.path.join(self.dir, "ops")
        self.proc = os.path.join(self.dir, "proc")
        write(os.path.join(self.proc, "stat"), "cpu 1 2 3\nbtime 1796000000\n")
        self.boot("boot-A")
        self.own = []  # sleepers this test started itself, not through procmgr

    def tearDown(self):
        # every sleeper procmgr started runs a script in this temp dir, whose name is unique: those and no others
        listing = subprocess.run(["ps", "-A", "-o", "pid=,args="], capture_output=True, text=True).stdout
        for row in listing.splitlines():
            pid, _, cmd = row.strip().partition(" ")
            if self.dir + os.sep in cmd and pid.isdigit() and int(pid) != os.getpid():
                try:
                    os.kill(int(pid), signal.SIGKILL)
                except OSError:
                    pass
        for p in self.own:
            p.kill()
            p.wait()
        shutil.rmtree(self.dir, ignore_errors=True)

    def boot(self, boot_id):
        write(os.path.join(self.proc, "sys", "kernel", "random", "boot_id"), boot_id + "\n")

    def pm(self, *args, proc=None, code=RUN):
        env = dict(os.environ, PROCMGR_BY="test")
        return subprocess.run([sys.executable, "-B", "-c", code, SCRIPTS, proc or self.proc, *args], cwd=self.dir,
                              capture_output=True, text=True, env=env, timeout=120)

    def register(self, *names):
        for n in names:
            script = os.path.join(self.dir, f"{n}.py")
            write(script, "import time\ntime.sleep(60)\n")
            self.assertEqual(self.pm("register", n, "--", sys.executable, script).returncode, 0)

    def supervise(self, proc=None, code=RUN):
        p = self.pm("supervise", proc=proc, code=code)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p.stdout.strip().splitlines()[-1]

    def pid1(self, start):
        """PID 1's start in the fake /proc: a new value is a container restarted on the same kernel."""
        write(os.path.join(self.proc, "1", "stat"), fake_stat(1, start))

    def kill(self, pid):
        os.kill(pid, signal.SIGKILL)
        end = time.time() + 10
        while alive(pid) and time.time() < end:  # reaped by init (launchd on macOS)
            time.sleep(0.05)
        self.assertFalse(alive(pid))

    def log(self):
        try:
            with open(os.path.join(self.ops, "daemons.log")) as f:
                return f.read().splitlines()
        except OSError:
            return []

    def lines(self, kind, name=""):
        return [ln for ln in self.log() if re.search(rf"Z {kind} {re.escape(name)}", ln)]

    def pid(self, n):
        with open(os.path.join(self.ops, "pids", f"{n}.pid")) as f:
            return int(f.read())

    def status(self, n):
        return json.loads(self.pm("status", n).stdout.strip().splitlines()[-1])


class SuperviseNamesTheDead(Base):
    def test_the_dead_are_listed_before_any_start_and_logged_once(self):
        self.register("a", "b")
        gone = subprocess.Popen([sys.executable, "-c", "pass"])
        gone.wait()
        write(os.path.join(self.ops, "pids", "a.pid"), str(gone.pid))  # a died; b was never started
        line = self.supervise()
        self.assertEqual(line, "supervise: checked 2, dead ['a', 'b'], started ['a', 'b'], skipped disabled []")
        self.assertTrue(alive(self.pid("a")) and alive(self.pid("b")))
        self.assertEqual(len(self.lines("DEAD", "a ")), 1)
        self.assertIn(f"DEAD a pid={gone.pid} last_heartbeat=none phase=none", self.lines("DEAD", "a ")[0])
        self.assertRegex(self.lines("START", "a ")[0], rf"START a pid={self.pid('a')} version=\S+ by=test$")
        self.assertEqual([ln.split("Z ", 1)[1] for ln in self.lines("SUPERVISE")],
                         ["SUPERVISE by=test checked 2, dead ['a', 'b'], started ['a', 'b'], skipped disabled []"])
        with open(os.path.join(self.ops, "supervise_last.json")) as f:
            last = json.load(f)
        self.assertEqual((last["dead"], last["started"], last["by"]), (["a", "b"], ["a", "b"], "test"))
        # the pass's record is its own: the supervisor daemon's heartbeat is not touched
        self.assertFalse(os.path.exists(os.path.join(self.ops, "supervisor_heartbeat")))

        before = self.log()
        self.assertEqual(self.supervise(), "supervise: checked 2, dead [], started [], skipped disabled []")
        self.assertEqual(self.log(), before)  # a routine pass logs nothing

    def test_two_passes_at_once_start_each_daemon_once(self):
        names = ["a", "b", "c"]
        self.register(*names)
        env = dict(os.environ, PROCMGR_BY="test")
        passes = [subprocess.Popen([sys.executable, "-B", "-c", RUN, SCRIPTS, self.proc, "supervise"], cwd=self.dir,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
                  for _ in range(3)]
        outs = [p.communicate(timeout=120)[0] for p in passes]
        for n in names:
            self.assertEqual(len(self.lines("START", n + " ")), 1, "\n".join(outs + self.log()))
            self.assertEqual(len(self.lines("DEAD", n + " ")), 1)
            self.assertTrue(alive(self.pid(n)))
        started = []
        for out in outs:
            m = re.search(r"started (\[[^\]]*\])", out.strip().splitlines()[-1])
            started += ast.literal_eval(m.group(1))
        self.assertEqual(sorted(started), names)


class BootIsRecordedOnce(Base):
    def test_a_changed_boot_id_is_one_boot_line(self):
        self.register("a")
        self.assertNotIn("box restarted", self.supervise())  # the first record is not a restart
        self.assertEqual(len(self.lines("BOOT")), 1)
        self.assertIn("BOOT boot_id=boot-A btime=2026-11-30T00:53:20Z", self.lines("BOOT")[0])
        self.assertIn("previous=none", self.lines("BOOT")[0])
        self.supervise()
        self.assertEqual(len(self.lines("BOOT")), 1)

        old = self.pid("a")
        self.boot("boot-B")  # the box restarted; a's pid is from the old boot
        line = self.supervise()
        self.assertTrue(line.startswith("supervise: checked 1, dead ['a'], started ['a'], skipped disabled []; "
                                        "box restarted at 2026-11-30T00:53:20Z (previous boot last seen 20"), line)
        self.supervise()
        boots = self.lines("BOOT boot_id=boot-B")
        self.assertEqual(len(boots), 1)
        self.assertIn("previous=boot-A previous_last_seen=20", boots[0])
        self.assertEqual(len(self.lines("BOOT")), 2)
        self.assertIn(f"DEAD a pid={old} ", self.lines("DEAD", "a ")[-1])
        self.assertIn(" boot=previous", self.lines("DEAD", "a ")[-1])
        self.assertIn("box restarted at", self.lines("SUPERVISE")[-1])
        with open(os.path.join(self.ops, "boot.json")) as f:
            self.assertEqual(json.load(f)["boot_id"], "boot-B")

    def test_a_container_restart_is_a_boot_and_its_dead_died_with_it(self):
        # the same kernel (boot_id unchanged) but PID 1 started again: every process in the container was killed
        self.pid1(100)
        self.register("a")
        self.supervise()
        with open(os.path.join(self.ops, "pids", "a.id")) as f:
            self.assertEqual(json.load(f)["pid1_start"], 100)
        first = self.pid("a")
        self.kill(first)  # one daemon dies on its own: boot=same
        self.assertEqual(self.supervise(), "supervise: checked 1, dead ['a'], started ['a'], skipped disabled []")
        self.assertIn(f"DEAD a pid={first} ", self.lines("DEAD", "a ")[-1])
        self.assertTrue(self.lines("DEAD", "a ")[-1].endswith(" boot=same"), self.lines("DEAD", "a ")[-1])

        second = self.pid("a")
        self.kill(second)
        self.pid1(99999)  # then the container restarts
        line = self.supervise()
        self.assertIn("dead ['a'], started ['a'], skipped disabled []; box restarted at ", line)
        self.assertIn("(same kernel boot; PID 1 started again)", self.lines("BOOT")[-1])
        self.assertIn(f"DEAD a pid={second} ", self.lines("DEAD", "a ")[-1])
        self.assertTrue(self.lines("DEAD", "a ")[-1].endswith(" boot=previous"), self.lines("DEAD", "a ")[-1])
        self.assertEqual(len(self.lines("BOOT")), 2)

    def test_a_restart_that_cannot_be_recorded_is_reported_once_when_it_can(self):
        self.register("a")
        self.supervise()
        self.boot("boot-B")
        # a full disk right after the restart: no pass reports it, rather than every pass until the disk frees
        failed = "; boot check failed: [Errno 28] No space left on device"
        self.assertEqual(self.supervise(code=RUN_BOOT_UNWRITABLE),
                         "supervise: checked 1, dead ['a'], started ['a'], skipped disabled []" + failed)
        self.assertEqual(self.supervise(code=RUN_BOOT_UNWRITABLE),
                         "supervise: checked 1, dead [], started [], skipped disabled []" + failed)
        self.assertEqual(self.lines("BOOT boot_id=boot-B"), [])
        with open(os.path.join(self.ops, "supervise_last.json")) as f:
            self.assertEqual(json.load(f)["boot_error"], "[Errno 28] No space left on device")
        line = self.supervise()  # the disk has room again
        self.assertTrue(line.startswith("supervise: checked 1, dead [], started [], skipped disabled []; "
                                        "box restarted at 2026-11-30T00:53:20Z (previous boot last seen 20"), line)
        self.assertEqual(self.supervise(), "supervise: checked 1, dead [], started [], skipped disabled []")
        self.assertEqual(len(self.lines("BOOT boot_id=boot-B")), 1)
        self.assertIn("previous=boot-A", self.lines("BOOT boot_id=boot-B")[0])

    def test_without_proc_the_boot_check_is_skipped(self):
        self.register("a")
        line = self.supervise(proc=os.path.join(self.dir, "no_proc"))
        self.assertEqual(line, "supervise: checked 1, dead ['a'], started ['a'], skipped disabled []")
        self.assertEqual(self.lines("BOOT"), [])
        self.assertFalse(os.path.exists(os.path.join(self.ops, "boot.json")))
        self.assertFalse(os.path.exists(os.path.join(self.ops, "pids", "a.id")))  # nothing to tell processes apart


class ForeignPidIsNotOurs(Base):
    def test_a_pidfile_from_another_boot_is_not_running_and_is_not_signalled(self):
        self.register("a")
        self.assertEqual(self.pm("start", "a").returncode, 0)
        first = self.pid("a")
        with open(os.path.join(self.ops, "pids", "a.id")) as f:
            self.assertEqual(json.load(f), {"pid": first, "boot_id": "boot-A", "start": None, "pid1_start": None})
        self.assertTrue(self.status("a")["alive"])

        self.boot("boot-B")  # same pid, but the pidfile was written in another boot
        self.assertFalse(self.status("a")["alive"])
        out = self.pm("stop", "a").stdout
        self.assertIn(f"pid {first} in its pidfile now belongs to another process", out)
        self.assertIn("not signalled", out)
        time.sleep(0.3)
        self.assertTrue(alive(first))
        self.assertEqual(self.lines("STOP"), [])

        self.assertIn("dead ['a'], started ['a']", self.supervise())
        second = self.pid("a")
        self.assertNotEqual(second, first)
        out = self.pm("stop", "a").stdout  # its own process this time: signalled, and the stop is logged
        self.assertIn(f"a: stopped (pid {second}, terminated)", out)
        self.assertFalse(alive(second))
        self.assertTrue(alive(first))
        self.assertRegex(self.lines("STOP")[0], rf"STOP a pid={second} by=test$")

    def test_a_reused_pid_is_not_running_and_is_not_signalled(self):
        self.register("a")
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
        self.own.append(other)
        write(os.path.join(self.ops, "pids", "a.pid"), str(other.pid))
        write(os.path.join(self.proc, str(other.pid), "stat"), fake_stat(other.pid, 200))
        write(os.path.join(self.ops, "pids", "a.id"), json.dumps({"pid": other.pid, "boot_id": "boot-A", "start": 100}))
        self.assertFalse(self.status("a")["alive"])  # same boot, but a later process holds that pid
        self.assertIn("not signalled", self.pm("stop", "a").stdout)
        time.sleep(0.3)
        self.assertIsNone(other.poll())
        os.remove(os.path.join(self.ops, "pids", "a.id"))
        self.assertTrue(self.status("a")["alive"])  # no identity file: kill -0 decides, as before

    def test_a_pidfile_naming_a_group_or_init_is_not_running(self):
        # kill(-1, 0) succeeds, and stop's fallback kill(-1, SIGTERM) would signal every process the user owns;
        # only status is run here, which signals nothing either way
        self.register("a")
        for pid in ("-1", "0", "1"):
            write(os.path.join(self.ops, "pids", "a.pid"), pid)
            self.assertFalse(self.status("a")["alive"], pid)


class OneStartAtATime(Base):
    def test_the_start_lock_prevents_a_double_start(self):
        self.register("a")
        os.makedirs(os.path.join(self.ops, "locks"), exist_ok=True)
        fd = os.open(os.path.join(self.ops, "locks", "a.start"), os.O_RDWR | os.O_CREAT)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # another process is starting a
            line = self.supervise()
            self.assertEqual(line, "supervise: checked 1, dead ['a'], started [], skipped disabled [], "
                                   "started by another process ['a']")
            self.assertFalse(os.path.exists(os.path.join(self.ops, "pids", "a.pid")))
            self.assertEqual(self.lines("START"), [])
            self.assertEqual(self.lines("DEAD"), [])  # the starter logs the death, so it is logged once
            threading.Timer(1.0, lambda: fcntl.flock(fd, fcntl.LOCK_UN)).start()
            p = self.pm("start", "a")  # a start by hand waits for the other start to end
        finally:
            os.close(fd)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("a: started pid", p.stdout)
        self.assertEqual(self.pm("start", "a").stdout.strip(), f"a: already running (pid {self.pid('a')})")
        self.assertEqual(len(self.lines("START", "a ")), 1)


    def test_a_failed_fork_leaks_no_fds_and_leaves_no_lock(self):
        # the supervisor daemon tries every dead daemon each minute; two fds lost per try ran it out of fds in hours
        self.register("a", "b")
        p = self.pm(code=RUN_FORK_FAILS)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        out = p.stdout.strip().splitlines()
        self.assertIn("a: start failed: OSError: [Errno 11] Resource temporarily unavailable", out)
        fds = [ln for ln in out if ln.startswith("fds ")][0].split()
        self.assertEqual(fds[1], fds[2], p.stdout)
        self.assertEqual(out[-1], "supervise: checked 2, dead ['a', 'b'], started [], skipped disabled [], "
                                  "still not running ['a', 'b']")
        self.assertEqual(self.supervise(), "supervise: checked 2, dead ['a', 'b'], started ['a', 'b'], "
                                           "skipped disabled []")  # the start locks were let go


class DaemonSurvivesSystemExit(unittest.TestCase):
    def test_a_cycle_raising_systemexit_is_an_error_and_sighup_ends_the_loop(self):
        with tempfile.TemporaryDirectory() as tmp:
            write(os.path.join(tmp, "d.py"), "\n".join([
                "import os, signal, sys",
                f"sys.path.insert(0, {SCRIPTS!r})",
                "from daemon_base import run_loop",
                "n = [0]",
                "def cycle(ctx):",
                "    n[0] += 1",
                "    if n[0] == 1:",
                "        raise SystemExit('LAEVITAS_API_KEY missing')  # what key() does without the key",
                "    os.kill(os.getpid(), signal.SIGHUP)",
                "    return {'n': n[0]}",
                "run_loop('t', interval_sec=1, cycle=cycle, align=False)",
                ""]))
            p = subprocess.run([sys.executable, "-B", "d.py"], cwd=tmp, capture_output=True, text=True, timeout=60)
            out = p.stdout
            self.assertEqual(p.returncode, 0, out + p.stderr)
            self.assertIn("t: cycle error SystemExit: LAEVITAS_API_KEY missing", out)
            self.assertIn("t: cycle 1 ok", out)  # the loop went on after the SystemExit
            self.assertIn("t: signal 1, stopping after this cycle", out)
            self.assertTrue(out.strip().endswith("t: exiting (signal 1) after 1 cycles"), out)
            with open(os.path.join(tmp, "ops", "t_heartbeat")) as f:
                hb = json.load(f)
            self.assertEqual((hb["phase"], hb["exit_reason"]), ("stopped", "signal 1"))


class SupervisorCycleLine(unittest.TestCase):
    def test_the_cycle_carries_the_dead_and_the_restart(self):
        sys.path.insert(0, SCRIPTS)
        import supervisor
        res = {"checked": ["live", "scheduler"], "dead": ["live", "scheduler"], "started": ["live"],
               "elsewhere": ["scheduler"], "failed": [], "disabled": [],
               "boot": {"at": "2026-12-17T07:52:10Z", "first": False, "cause_hint": "image_update",
                        "why": "image 1.0.5 -> 1.0.6"}}
        with mock.patch.object(supervisor.procmgr, "supervise_pass", return_value=res) as sp:
            out = supervisor.cycle({})
        sp.assert_called_once_with(by="supervisor", skip=("supervisor",))
        self.assertEqual(out, {"checked": 2, "box_restarted_at": "2026-12-17T07:52:10Z", "cause_hint": "image_update",
                               "started": ["live"], "dead": ["live", "scheduler"],
                               "started_by_another_process": ["scheduler"]})
        old = dict(res, boot={"at": "2026-12-17T07:52:10Z", "first": False})  # a record from before the cause check
        with mock.patch.object(supervisor.procmgr, "supervise_pass", return_value=old):  # never a real pass here
            self.assertNotIn("cause_hint", supervisor.cycle({}))


if __name__ == "__main__":
    unittest.main()
