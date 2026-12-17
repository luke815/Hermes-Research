"""Each boot says why the box restarted (2026-12-17).

The box restarts as a whole every so often (2026-12-16 19:00-19:40 UTC, 2026-12-17 08:26:20 UTC and earlier) and
nobody knew why. It runs as a Fly.io Machine, so an image or config update, a host move, a gateway exit or OOM kill,
and a stop and start all restart the whole VM, and a boot resets dmesg, /proc/vmstat and the cgroup counters. So every
supervise pass now keeps Fly's variables (by exact name), a hash of the private address (net6pn), the image's version,
PID 1 and a memory snapshot in ops/boot.json; the BOOT line compares them across the restart and names a cause_hint; a
rise in the kernel's oom_kill count within one boot is a MEM line; and a daemon that gets SIGTERM, SIGINT or SIGHUP
logs a SIGNAL line at once.

The rule tested throughout: FLY_API_TOKEN, which a Fly Machine can carry, is never read, so it can appear nowhere,
and FLY_PRIVATE_IP is kept only as the first 8 hex characters of its sha256.

macOS has no /proc: every reader takes its /proc and /etc paths, and these tests build fake trees in temp dirs.
"""

import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
SCRIPTS = REPO / "scripts"
sys.path.insert(0, str(SCRIPTS))
import boxfacts  # noqa: E402
import procmgr  # noqa: E402

TOKEN = "FlyV1 fm2_FAKEflyTOKENabcdef0123456789"
PRIVATE_IP = "fdaa:0:1:a7b:1::2"
NET6PN = hashlib.sha256(PRIVATE_IP.encode()).hexdigest()[:8]
FLY = {"FLY_APP_NAME": "hermes-luke", "FLY_MACHINE_ID": "83d1e6df706928", "FLY_REGION": "fra",
       "PRIMARY_REGION": "fra", "FLY_IMAGE_REF": "registry-1.docker.io/nousresearch/hermes-agent:v1.0.5",
       "FLY_MACHINE_VERSION": "01JFAKEVERSION000000000001", "FLY_VM_MEMORY_MB": "2048", "FLY_PROCESS_GROUP": "app"}
# procmgr's main() with /proc and /etc replaced: argv is scripts dir, fake /proc, fake /etc, then procmgr's arguments
RUN = ("import sys; sys.path.insert(0, sys.argv[1]); import procmgr; procmgr.PROC = sys.argv[2]; "
       "procmgr.ETC = sys.argv[3]; sys.exit(procmgr.main(['procmgr.py'] + sys.argv[4:]))")


def write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        path.write_text(text)


def environ(pairs):
    return b"".join(f"{k}={v}".encode() + b"\0" for k, v in pairs.items())


def fake_process(proc, pid, ppid=1, uid=None, env=None, comm="python3", argv=(b"python3",), rss_pages=100):
    d = Path(proc) / str(pid)
    write(d / "stat", f"{pid} ({comm}) S {ppid} " + " ".join(["0"] * 17) + " 100 0 0\n")
    write(d / "status", f"Name:\t{comm}\nUid:\t{os.getuid() if uid is None else uid}\t0\t0\t0\n")
    write(d / "comm", comm + "\n")
    write(d / "cmdline", b"\0".join(argv) + b"\0")
    write(d / "statm", f"9000 {rss_pages} 0 0 0 0 0\n")
    if env is not None:
        write(d / "environ", environ(env))


def fake_box(proc, oom_kill=0, mem_kb=217088):
    """A VM's /proc: memory, the OOM counter, pressure, load, PID 1 (Fly's init) and one big daemon."""
    write(proc / "stat", "cpu 1 2 3\nbtime 1796000000\n")
    write(proc / "sys" / "kernel" / "random" / "boot_id", "boot-A\n")
    write(proc / "meminfo", f"MemTotal: 2030436 kB\nMemFree: 1 kB\nMemAvailable: {mem_kb} kB\nSwapTotal: 0 kB\n"
                            "SwapFree: 0 kB\n")
    write(proc / "vmstat", f"nr_free_pages 100\noom_kill {oom_kill}\npgfault 7\n")
    write(proc / "pressure" / "memory", "some avg10=3.00 avg60=2.50 avg300=1.00 total=9\n"
                                        "full avg10=2.00 avg60=1.50 avg300=0.50 total=5\n")
    write(proc / "loadavg", "0.52 0.40 0.31 1/150 999\n")
    write(proc / "1" / "cmdline", b"/.fly/init\0--flag\0")
    fake_process(proc, 777, comm="python3", argv=(b"/opt/hermes/.venv/bin/python3", b"scripts/sweep_xs.py",
                                                  b"--api-key", b"SHOULDNOTSHOW123"), rss_pages=200000)
    fake_process(proc, 2, comm="kthreadd", rss_pages=0)  # a kernel thread: no RSS


# ---------------------------------------------------------------- the readers
class Platform(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.proc = Path(self.tmp.name) / "proc"

    def tearDown(self):
        self.tmp.cleanup()

    def test_from_this_process_by_name_only(self):
        env = dict(FLY, FLY_API_TOKEN=TOKEN, FLY_PRIVATE_IP=PRIVATE_IP, FLY_SECRET_THING="x" * 30, HOME="/opt/data")
        plat, net, source = boxfacts.platform(str(self.proc), environ=env)
        self.assertEqual(plat, FLY)
        self.assertEqual((net, source), (NET6PN, "env"))
        self.assertNotIn(TOKEN, repr((plat, net, source)))
        self.assertNotIn(PRIVATE_IP, repr((plat, net, source)))

    def test_from_the_nearest_ancestor_of_the_same_user(self):
        # cron runs this with a filtered environment (none set); its parent shell has none either, the gateway above it
        # does, and so does a process of another user further up, which is never read
        fake_process(self.proc, 500, ppid=400, env={"HOME": "/opt/data"})
        fake_process(self.proc, 400, ppid=300, env=dict(FLY, FLY_API_TOKEN=TOKEN, FLY_PRIVATE_IP=PRIVATE_IP,
                                                        FLY_REGION="ams"))
        fake_process(self.proc, 300, ppid=1, uid=os.getuid() + 1, env=dict(FLY, FLY_REGION="other-user"))
        plat, net, source = boxfacts.platform(str(self.proc), environ={"HOME": "/x"}, pid=500)
        self.assertEqual(source, "pid 400")
        self.assertEqual(plat["FLY_REGION"], "ams")
        self.assertEqual(net, NET6PN)
        self.assertNotIn(TOKEN, repr(plat))
        os.remove(self.proc / "400" / "environ")  # unreadable: the walk goes on, and stops at another user's process
        self.assertEqual(boxfacts.platform(str(self.proc), environ={}, pid=500), ({}, None, None))

    def test_a_loop_or_a_missing_tree_ends_the_walk(self):
        fake_process(self.proc, 600, ppid=601)
        fake_process(self.proc, 601, ppid=600)
        self.assertEqual(boxfacts.platform(str(self.proc), environ={}, pid=600), ({}, None, None))
        self.assertEqual(boxfacts.platform(str(Path(self.tmp.name) / "no_proc"), environ={}, pid=600), ({}, None, None))

    def test_env_value_is_an_exact_name(self):
        raw = b"XFLY_REGION=bad\0FLY_REGIONS=bad\0FLY_REGION=fra\0"
        self.assertEqual(boxfacts.env_value(raw, "FLY_REGION"), "fra")
        self.assertIsNone(boxfacts.env_value(raw, "FLY_APP_NAME"))
        self.assertEqual(boxfacts.env_value(b"FLY_REGION=ams\0", "FLY_REGION"), "ams")  # the first entry

    def test_net6pn_is_a_hash_prefix(self):
        self.assertEqual(boxfacts.net6pn(PRIVATE_IP), NET6PN)
        self.assertEqual(len(NET6PN), 8)
        self.assertIsNone(boxfacts.net6pn(""))
        self.assertIsNone(boxfacts.net6pn(None))

    def test_a_value_is_kept_short_and_plain(self):
        plat, _, _ = boxfacts.platform(str(self.proc), environ={"FLY_APP_NAME": "a b;c" + "x" * 300})
        self.assertEqual(plat["FLY_APP_NAME"], "a?b?c" + "x" * 155)


class Image(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "etc" / "hermes" / "image-provenance.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_the_whitelisted_short_fields_and_every_key_name(self):
        # what the hermes-agent Dockerfile writes, plus fields that must not be kept
        write(self.path, json.dumps({"deployment_kind": "image", "image": "nousresearch/hermes-agent", "manager": "docker",
                                     "revision": None, "schema": 1, "version": "1.0.6", "build_time": True,
                                     "digest": "sha256:" + "a" * 200, "env": {"FLY_API_TOKEN": TOKEN},
                                     "token": TOKEN, "bad key!": 1}))
        img, keys = boxfacts.image(str(self.path))
        self.assertEqual(img, {"version": "1.0.6", "image": "nousresearch/hermes-agent", "schema": "1",
                               "deployment_kind": "image", "manager": "docker"})
        self.assertEqual(keys, ["build_time", "deployment_kind", "digest", "env", "image", "manager", "revision",
                                "schema", "token", "version"])
        self.assertNotIn(TOKEN, repr((img, keys)))

    def test_missing_or_unreadable(self):
        self.assertEqual(boxfacts.image(str(self.path)), ({}, None))
        for text in ("{not json", "[1, 2]", ""):
            write(self.path, text)
            self.assertEqual(boxfacts.image(str(self.path)), ({}, None))


class Memory(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.proc = Path(self.tmp.name) / "proc"

    def tearDown(self):
        self.tmp.cleanup()

    def test_the_snapshot(self):
        fake_box(self.proc, oom_kill=3)
        snap = boxfacts.memory(str(self.proc), now=1796000060)
        page = os.sysconf("SC_PAGE_SIZE")
        self.assertEqual(snap, {"ts": "2026-11-30T00:54:20Z", "mem_total_mb": 1982, "mem_available_mb": 212,
                                "swap_free_mb": 0, "oom_kill": 3, "psi_full_avg60": 1.5, "loadavg": "0.52 0.40 0.31",
                                "procs": 2, "rss_total_mb": (200000 * page) >> 20, "top": "sweep_xs.py",
                                "top_mb": (200000 * page) >> 20})
        self.assertNotIn("SHOULDNOTSHOW", repr(snap))  # only the script's name is taken from a command line
        self.assertEqual(boxfacts.pid1(str(self.proc)), "/.fly/init")

    def test_missing_files_leave_none_and_never_raise(self):
        snap = boxfacts.memory(str(Path(self.tmp.name) / "no_proc"))
        self.assertEqual({k for k, v in snap.items() if v is not None}, {"ts"})
        self.assertIsNone(boxfacts.pid1(str(Path(self.tmp.name) / "no_proc")))
        write(self.proc / "meminfo", "MemAvailable: lots\n")
        write(self.proc / "vmstat", "oom_kill\n")
        write(self.proc / "9" / "statm", "garbage\n")
        snap = boxfacts.memory(str(self.proc))
        self.assertIsNone(snap["mem_available_mb"])
        self.assertIsNone(snap["oom_kill"])
        self.assertIsNone(snap["top"])


# ---------------------------------------------------------------- cause_hint
def record(boot_id="boot-A", version="1.0.5", mv="V1", net=NET6PN, region="fra", last_seen="2026-12-17T08:25:31Z",
           ref=None, last=True):
    rec = {"boot_id": boot_id, "last_seen": last_seen, "pid1": "/.fly/init"}
    if version:
        rec["image"] = {"version": version, "revision": None}
    plat = {k: v for k, v in (("FLY_MACHINE_VERSION", mv), ("FLY_REGION", region), ("FLY_IMAGE_REF", ref)) if v}
    if plat:
        rec["platform"] = plat
    if net:
        rec["net6pn"] = net
    if last:
        rec["last"] = {"ts": last_seen, "mem_available_mb": 212, "swap_free_mb": 0, "oom_kill": 0,
                       "psi_full_avg60": 0.4, "procs": 143, "top": "hermes", "top_mb": 812}
    return rec


UP = procmgr._epoch("2026-12-17T08:26:20Z")


class Cause(unittest.TestCase):
    def cause(self, prev, cur, up=UP):
        return procmgr.boot_cause(prev, cur, up)

    def test_an_image_update(self):
        c = self.cause(record(), record("boot-B", version="1.0.6", mv="V2"))
        self.assertEqual(c["cause_hint"], "image_update")
        self.assertEqual(c["why"], "image 1.0.5 -> 1.0.6")
        self.assertEqual(c["gap_s"], 49)
        self.assertEqual(c["fields"], "machine_version=V1->V2 image=1.0.5->1.0.6 region=fra net6pn=same pid1=/.fly/init "
                                      "prev_mem_avail_mb=212 prev_swap_free_mb=0 prev_oom_kill=0 prev_psi_full_avg60=0.4 "
                                      "prev_top=hermes:812 prev_procs=143 prev_last_seen=2026-12-17T08:25:31Z gap_s=49 "
                                      "cause_hint=image_update")

    def test_an_image_update_seen_only_in_the_image_ref(self):
        prev = record(version=None, ref="registry-1.docker.io/nousresearch/hermes-agent@sha256:" + "a" * 64)
        cur = record("boot-B", version=None, mv="V2", ref="registry-1.docker.io/nousresearch/hermes-agent@sha256:" + "b" * 64)
        c = self.cause(prev, cur)
        self.assertEqual(c["cause_hint"], "image_update")
        self.assertIn(f"image=sha256:{'a' * 12}->sha256:{'b' * 12} ", c["fields"])

    def test_a_config_update(self):
        c = self.cause(record(), record("boot-B", mv="V2"))
        self.assertEqual(c["cause_hint"], "config_update")
        self.assertEqual(c["why"], "machine config changed, version V1 -> V2, same image")
        self.assertIn("image=1.0.5->1.0.5 ", c["fields"])

    def test_a_host_move(self):
        c = self.cause(record(), record("boot-B", net="0badbeef"))
        self.assertEqual(c["cause_hint"], "host_move")
        self.assertIn(" net6pn=changed ", c["fields"])
        self.assertEqual(c["why"], "another host, same image and machine version, prev mem avail 212 MB")
        c = self.cause(record(), record("boot-B", region="ams"))
        self.assertEqual(c["cause_hint"], "host_move")
        self.assertIn(" region=fra->ams ", c["fields"])
        self.assertTrue(c["why"].startswith("another host, region fra -> ams, "))

    def test_the_same_config(self):
        prev = record()
        prev["last"]["oom_kill"] = 2
        c = self.cause(prev, record("boot-B"))
        self.assertEqual(c["cause_hint"], "same_config")
        # the kernel's count over the whole previous boot, which may be days: not said to be a kill at its end
        self.assertEqual(c["why"], "same image and machine version, prev mem avail 212 MB, prev oom_kill 2 over that boot")
        self.assertNotIn("no_pass_for", c["fields"])

    def test_the_same_image_when_the_machine_or_host_was_not_compared(self):
        # no Fly variable readable in either boot (the gateway's environment unreadable, say), the same image: a config
        # update or a host move cannot be ruled out, so this must not read as same_config ('went down on its own')
        c = self.cause(record(mv=None, net=None, region=None), record("boot-B", mv=None, net=None, region=None))
        self.assertEqual((c["cause_hint"], c["why"]),
                         ("same_image", "same image, machine version and host not compared, prev mem avail 212 MB"))
        self.assertIn("machine_version=unknown->unknown image=1.0.5->1.0.5 ", c["fields"])
        # the same machine version, but net6pn unreadable in one boot: the host was not compared
        c = self.cause(record(), record("boot-B", net=None))
        self.assertEqual((c["cause_hint"], c["why"]),
                         ("same_image", "same image, host not compared, prev mem avail 212 MB"))
        self.assertIn(" net6pn=unknown ", c["fields"])
        # Fly variables in only one of the two boots, and no image file in either: nothing compared
        c = self.cause(record(version=None, mv=None, net=None, region=None), record("boot-B", version=None))
        self.assertEqual(c["cause_hint"], "unknown")

    def test_a_long_gap_is_no_pass_for_not_a_stop(self):
        # the time since the last pass: a stopped box and one that hung before it died look the same
        c = self.cause(record(last_seen="2026-12-17T07:00:00Z"), record("boot-B"))
        self.assertEqual(c["gap_s"], 5180)
        self.assertTrue(c["fields"].endswith("gap_s=5180 cause_hint=same_config no_pass_for=5180"), c["fields"])
        self.assertNotIn("stopped", c["fields"] + c["why"])
        self.assertTrue(c["why"].endswith(", no pass for 5180s before it came up"), c["why"])

    def test_a_record_from_before_these_facts_is_unknown(self):
        old = {"boot_id": "boot-A", "btime": 1, "last_seen": "2026-12-17T08:25:31Z"}  # what PR 19 wrote
        c = self.cause(old, record("boot-B"))
        self.assertEqual(c["cause_hint"], "unknown")
        self.assertEqual(c["why"], "cause unknown, prev mem avail unknown")
        self.assertEqual(c["fields"], "machine_version=unknown->V1 image=unknown->1.0.5 region=fra net6pn=unknown "
                                      "pid1=/.fly/init prev_mem_avail_mb=unknown prev_swap_free_mb=unknown "
                                      "prev_oom_kill=unknown prev_psi_full_avg60=unknown prev_top=unknown "
                                      "prev_procs=unknown prev_last_seen=unknown gap_s=49 cause_hint=unknown")

    def test_the_first_record(self):
        c = self.cause({}, record("boot-B"))
        self.assertEqual(c["cause_hint"], "unknown")
        self.assertEqual(c["fields"], "machine_version=none->V1 image=none->1.0.5 region=fra net6pn=unknown "
                                      "pid1=/.fly/init prev_mem_avail_mb=none prev_swap_free_mb=none prev_oom_kill=none "
                                      "prev_psi_full_avg60=none prev_top=none prev_procs=none prev_last_seen=none "
                                      "gap_s=none cause_hint=unknown")
        self.assertIsNone(c["gap_s"])

    def test_a_damaged_previous_record_is_unknown_not_an_error(self):
        c = self.cause({"boot_id": "boot-A", "platform": [1], "last": "x", "image": 5, "net6pn": None}, record("boot-B"))
        self.assertEqual(c["cause_hint"], "unknown")
        self.assertIn(" prev_mem_avail_mb=unknown ", c["fields"])

    def test_the_reason_has_no_brackets(self):
        # regime_supervise.sh and hourly_health.py read 'dead [...]' and ', blocked [...]' off the supervise line
        for prev, cur in ((record(), record("boot-B", version="1.0[6]")), (record(), record("boot-B"))):
            self.assertNotRegex(self.cause(prev, cur)["why"], r"[\[\]]")


# ---------------------------------------------------------------- procmgr's passes over a fake box
class Passes(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.proc, self.etc = self.dir / "proc", self.dir / "etc"
        fake_box(self.proc)
        self.image("1.0.5")
        self.outputs = []  # every pass's stdout and stderr, which must not hold a secret either

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def image(self, version):
        write(self.etc / "hermes" / "image-provenance.json",
              json.dumps({"deployment_kind": "image", "image": "nousresearch/hermes-agent", "manager": "docker",
                          "revision": None, "schema": 1, "version": version}))

    def supervise(self, env_extra=None):
        env = {k: v for k, v in os.environ.items() if k not in FLY}
        env.update(PROCMGR_BY="test", FLY_API_TOKEN=TOKEN, FLY_PRIVATE_IP=PRIVATE_IP, **(env_extra or {}))
        p = subprocess.run([sys.executable, "-B", "-c", RUN, str(SCRIPTS), str(self.proc), str(self.etc), "supervise"],
                           cwd=self.dir, capture_output=True, text=True, env=env, timeout=120)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.outputs.append(p.stdout + p.stderr)
        return p.stdout.strip().splitlines()[-1]

    def lines(self, kind):
        try:
            text = (self.dir / "ops" / "daemons.log").read_text()
        except OSError:
            return []
        return [ln.split("Z ", 1)[1] for ln in text.splitlines() if re.search(rf"Z {kind} ", ln)]

    def boot_json(self):
        return json.loads((self.dir / "ops" / "boot.json").read_text())

    def assert_no_secret(self):
        for path in [self.dir / "ops" / "boot.json", self.dir / "ops" / "daemons.log",
                     self.dir / "ops" / "supervise_last.json"]:
            text = path.read_text() if path.exists() else ""
            self.assertNotIn("FlyV1", text, path)
            self.assertNotIn("FLY_API_TOKEN", text, path)
            self.assertNotIn(PRIVATE_IP, text, path)
            self.assertNotIn("SHOULDNOTSHOW", text, path)
        for out in self.outputs:
            self.assertNotIn("FlyV1", out)
            self.assertNotIn(PRIVATE_IP, out)

    def test_first_record_mem_line_and_an_image_update(self):
        page = os.sysconf("SC_PAGE_SIZE")
        top_mb = (200000 * page) >> 20
        v1 = dict(FLY)
        self.assertEqual(self.supervise(v1), "supervise: checked 0, dead [], started [], skipped disabled []")
        first = self.lines("BOOT")
        self.assertEqual(len(first), 1)
        self.assertIn(" previous=none previous_last_seen=none by=test machine_version=none->01JFAKEVERSION000000000001 "
                      "image=none->1.0.5 region=fra net6pn=unknown pid1=/.fly/init prev_mem_avail_mb=none ", first[0])
        self.assertTrue(first[0].endswith(" gap_s=none cause_hint=unknown"), first[0])
        rec = self.boot_json()
        self.assertEqual(rec["platform"], FLY)
        self.assertEqual((rec["platform_source"], rec["net6pn"], rec["pid1"]), ("env", NET6PN, "/.fly/init"))
        self.assertEqual(rec["image"]["version"], "1.0.5")
        self.assertEqual((rec["last"]["mem_available_mb"], rec["last"]["oom_kill"], rec["last"]["top"]),
                         (212, 0, "sweep_xs.py"))
        self.assertEqual(rec["restart"]["previous"], None)

        # the same boot: no BOOT line; a pass whose environment has no Fly variable (the supervisor daemon, whose
        # parent is init) keeps what the earlier pass found
        self.supervise()
        self.assertEqual(len(self.lines("BOOT")), 1)
        self.assertEqual(self.boot_json()["platform"], FLY)
        self.assertEqual(self.lines("MEM"), [])

        # the kernel OOM-killed something since the last pass: one MEM line, from the pass that saw it first
        fake_box(self.proc, oom_kill=2, mem_kb=40960)
        self.supervise(v1)
        self.supervise(v1)
        self.assertEqual(self.lines("MEM"), [f"MEM oom_kill 0->2 top=sweep_xs.py:{top_mb} mem_avail_mb=40"])

        # a new image and machine version pushed: the box restarts
        write(self.proc / "sys" / "kernel" / "random" / "boot_id", "boot-B\n")
        self.image("1.0.6")
        v2 = dict(FLY, FLY_MACHINE_VERSION="01JFAKEVERSION000000000002",
                  FLY_IMAGE_REF="registry-1.docker.io/nousresearch/hermes-agent:v1.0.6")
        line = self.supervise(v2)
        self.assertRegex(line, r"^supervise: checked 0, dead \[\], started \[\], skipped disabled \[\]; box restarted "
                               r"at 2026-11-30T00:53:20Z \(previous boot last seen \S+Z; image 1\.0\.5 -> 1\.0\.6\)$")
        boot = self.lines("BOOT")[-1]
        self.assertIn(" previous=boot-A ", boot)
        self.assertIn(" machine_version=01JFAKEVERSION000000000001->01JFAKEVERSION000000000002 image=1.0.5->1.0.6 "
                      f"region=fra net6pn=same pid1=/.fly/init prev_mem_avail_mb=40 prev_swap_free_mb=0 "
                      f"prev_oom_kill=2 prev_psi_full_avg60=1.5 prev_top=sweep_xs.py:{top_mb} prev_procs=2 "
                      f"prev_last_seen=", boot)
        self.assertRegex(boot, r" gap_s=-?\d+ cause_hint=image_update$")
        self.assertEqual(self.boot_json()["restart"]["cause_hint"], "image_update")
        self.assertIn("image 1.0.5 -> 1.0.6", self.lines("SUPERVISE")[-1])
        last = json.loads((self.dir / "ops" / "supervise_last.json").read_text())
        self.assertEqual(last["boot"]["cause_hint"], "image_update")
        self.supervise(v2)  # the restart is reported once
        self.assertEqual(len(self.lines("BOOT")), 2)
        self.assertEqual(self.boot_json()["restart"]["cause_hint"], "image_update")  # kept for the rest of the boot
        self.assert_no_secret()

    def test_the_platform_read_from_the_parent_process(self):
        # the cron environment has no Fly variable; the process that ran procmgr (this test) has them in its environ
        fake_process(self.proc, os.getpid(), ppid=1, env=dict(FLY, FLY_API_TOKEN=TOKEN, FLY_PRIVATE_IP=PRIVATE_IP))
        env = {k: v for k, v in os.environ.items() if k not in FLY and k not in ("FLY_API_TOKEN", "FLY_PRIVATE_IP")}
        env.update(PROCMGR_BY="test")
        p = subprocess.run([sys.executable, "-B", "-c", RUN, str(SCRIPTS), str(self.proc), str(self.etc), "supervise"],
                           cwd=self.dir, capture_output=True, text=True, env=env, timeout=120)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.outputs.append(p.stdout + p.stderr)
        rec = self.boot_json()
        self.assertEqual((rec["platform"], rec["platform_source"], rec["net6pn"]), (FLY, f"pid {os.getpid()}", NET6PN))
        self.assert_no_secret()

    def test_missing_facts_never_stop_a_pass(self):
        shutil.rmtree(self.etc)
        for name in ("meminfo", "vmstat", "pressure", "loadavg", "1", "777"):
            target = self.proc / name
            shutil.rmtree(target) if target.is_dir() else target.unlink()
        self.assertEqual(self.supervise(), "supervise: checked 0, dead [], started [], skipped disabled []")
        rec = self.boot_json()
        self.assertEqual(rec["boot_id"], "boot-A")
        self.assertNotIn("image", rec)
        self.assertNotIn("pid1", rec)
        self.assertIn(" machine_version=none->unknown image=none->unknown region=unknown net6pn=unknown pid1=unknown "
                      "prev_mem_avail_mb=none ", self.lines("BOOT")[0])

    def test_a_damaged_record_still_gets_its_boot_line(self):
        write(self.dir / "ops" / "boot.json", json.dumps({"boot_id": "boot-Z", "platform": "x", "last": [1],
                                                          "restart": 7, "last_seen": "garbage"}))
        line = self.supervise(dict(FLY))
        self.assertIn("; box restarted at 2026-11-30T00:53:20Z (previous boot last seen garbage; cause unknown, prev mem "
                      "avail unknown)", line)
        self.assertIn(" previous=boot-Z ", self.lines("BOOT")[0])
        self.assertIn(" gap_s=unknown cause_hint=unknown", self.lines("BOOT")[0])
        self.supervise(dict(FLY))  # and the next pass of the same boot reads what this one wrote
        self.assertEqual(len(self.lines("BOOT")), 1)

    def test_without_boxfacts_the_boot_check_works_as_before(self):
        code = RUN.replace("import procmgr;", "sys.modules['boxfacts'] = None; import procmgr;")
        env = dict(os.environ, PROCMGR_BY="test")
        p = subprocess.run([sys.executable, "-B", "-c", code, str(SCRIPTS), str(self.proc), str(self.etc), "supervise"],
                           cwd=self.dir, capture_output=True, text=True, env=env, timeout=120)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(len(self.lines("BOOT")), 1)
        self.assertIn("cause_hint=unknown", self.lines("BOOT")[0])
        self.assertNotIn("platform", self.boot_json())


# ---------------------------------------------------------------- SIGNAL
class SignalLine(unittest.TestCase):
    def test_a_daemon_logs_the_signal_that_ends_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            write(Path(tmp) / "d.py", "\n".join([
                "import os, signal, sys",
                f"sys.path.insert(0, {str(SCRIPTS)!r})",
                "from daemon_base import run_loop",
                "def cycle(ctx):",
                "    os.kill(os.getpid(), signal.SIGTERM)",
                "    os.kill(os.getpid(), signal.SIGTERM)  # a second one while it finishes: logged once",
                "    return {}",
                "run_loop('t', interval_sec=1, cycle=cycle, align=False)",
                ""]))
            p = subprocess.Popen([sys.executable, "-B", "d.py"], cwd=tmp, stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, text=True)
            out = p.communicate(timeout=60)[0]
            self.assertEqual(p.returncode, 0, out)
            log = (Path(tmp) / "ops" / "daemons.log").read_text().splitlines()
            self.assertEqual(len(log), 1, log)
            self.assertRegex(log[0], rf"^\d{{4}}-\d\d-\d\dT\d\d:\d\d:\d\dZ SIGNAL t sig=SIGTERM pid={p.pid}$")
            self.assertTrue(out.strip().endswith("t: exiting (signal 15) after 1 cycles"), out)


# ---------------------------------------------------------------- box_report's box section
def load_report():
    spec = importlib.util.spec_from_file_location("box_report_boot_test", SCRIPTS / "box_report.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class ReportBox(unittest.TestCase):
    def setUp(self):
        self.mod = load_report()
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.root, self.proc, self.logs = base / "repo", base / "proc", base / "data" / "logs"
        fake_box(self.proc, oom_kill=4)
        write(self.proc / "uptime", "300.5 100.0\n")
        write(self.proc / "1" / "stat", "1 (init) S 0 " + " ".join(["0"] * 17) + " 0 0 0\n")  # up at btime
        # the agent's shell has no Fly variable; its parent (the gateway) does, with the token beside them
        fake_process(self.proc, os.getppid(), ppid=1, env=dict(FLY, FLY_API_TOKEN=TOKEN, FLY_PRIVATE_IP=PRIVATE_IP))
        write(base / "etc" / "image-provenance.json", json.dumps({"version": "1.0.6", "schema": 1, "extra": "x"}))
        boot = ("2026-11-30T00:54:00Z BOOT boot_id=boot-A btime=2026-11-30T00:53:20Z up_since=2026-11-30T00:53:20Z "
                "uptime=40s previous=boot-Z previous_last_seen=2026-11-30T00:52:31Z by=supervisor "
                "machine_version=01JFAKEVERSION000000000001->01JFAKEVERSION000000000002 image=1.0.5->1.0.6 region=fra "
                "net6pn=same pid1=/.fly/init prev_mem_avail_mb=212 prev_swap_free_mb=0 prev_oom_kill=0 "
                "prev_psi_full_avg60=0.4 prev_top=hermes:812 prev_procs=143 prev_last_seen=2026-11-30T00:52:31Z "
                "gap_s=49 cause_hint=image_update")
        write(self.root / "ops" / "daemons.log", "\n".join([
            "2026-11-30T00:52:40Z SIGNAL live sig=SIGTERM pid=612", boot,
            "2026-11-30T01:10:00Z MEM oom_kill 0->4 top=sweep_xs.py:812 mem_avail_mb=40",
            "2026-11-30T01:10:01Z DISABLE x: not a lifecycle line"]) + "\n")
        write(self.root / "ops" / "boot.json", json.dumps({
            "boot_id": "boot-A", "up_since": "2026-11-30T00:53:20Z", "platform": FLY, "net6pn": NET6PN,
            "image": {"version": "1.0.6"}, "pid1": "/.fly/init",
            "restart": {"previous": "boot-Z", "cause_hint": "image_update", "why": "image 1.0.5 -> 1.0.6", "gap_s": 49},
            "last": {"ts": "2026-11-30T01:10:00Z", "mem_available_mb": 40, "oom_kill": 4}}))
        write(self.logs / "agent.log", "".join(f"2026-11-30 00:{m:02d}:00,000 INFO tick {m}\n" for m in range(40, 53))
              + f"2026-11-30 00:53:00,000 WARNING gateway: Main child exited, token={TOKEN}\n"
              + "".join(f"2026-11-30 00:{m:02d}:00,000 INFO tick {m}\n" for m in range(54, 60)))
        # the token in two more shapes a log line can carry it: a header and a command line's flag
        write(self.logs / "errors.log", f"2026-11-30 00:52:10,000 ERROR fly: headers {{'Authorization': '{TOKEN},"
              f"fm2_SECONDmacaroon+/AbC=='}}\n2026-11-30 00:52:11,000 ERROR ran: fly deploy --access-token "
              f"fo1_FAKEaccessTOKEN0123456789 -a hermes-luke\n")
        write(self.logs / "default-plugins.log", "".join(f"plugin {i} ok\n" for i in range(9)))
        self.patches = [mock.patch.object(self.mod, "PROC", self.proc), mock.patch.object(self.mod, "ROOT", self.root),
                        mock.patch.object(self.mod, "DATA_ROOT", base / "data"),
                        mock.patch.object(self.mod, "CGROUP", base / "no_cgroup"),
                        mock.patch.object(self.mod, "IMAGE_PROVENANCE", base / "etc" / "image-provenance.json")]
        for p in self.patches:
            p.start()
        # the agent's shell has no Fly variable, so load_secrets cannot know the token's value: it is found by its shape
        self.mod._SECRETS = []

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_the_box_section(self):
        lines = []
        env = {k: v for k, v in os.environ.items() if k not in FLY and k not in ("FLY_API_TOKEN", "FLY_PRIVATE_IP")}
        with mock.patch.dict(os.environ, env, clear=True):
            self.mod.sec_box(lines.append)
        shown = [self.mod.clean(ln) for ln in lines]
        text = "\n".join(shown)
        self.assertIn(f"platform (pid {os.getppid()}): FLY_APP_NAME=hermes-luke FLY_MACHINE_ID=83d1e6df706928 "
                      f"FLY_REGION=fra PRIMARY_REGION=fra", text)
        self.assertIn(f"FLY_PROCESS_GROUP=app; net6pn {NET6PN}", text)
        self.assertIn("image-provenance.json: version=1.0.6 schema=1\n", text)
        self.assertIn("image keys not kept (not in boxfacts.IMAGE_KEYS, or not a short value): extra", text)
        self.assertIn("pid 1: started 2026-11-30T00:53Z; cmdline /.fly/init --flag", text)
        self.assertIn("meminfo: MemTotal 2030436 kB MemAvailable 217088 kB SwapTotal 0 kB SwapFree 0 kB; "
                      "psi memory full avg60 1.5; loadavg 0.52 0.40 0.31; processes", text)
        # no cgroup files in a VM's root cgroup: the VM kernel's own count
        self.assertIn("memory.events unavailable; /proc/vmstat oom_kill 4 (since boot)", text)
        self.assertIn('ops/boot.json restart: {"cause_hint":"image_update","gap_s":49,"previous":"boot-Z",'
                      '"why":"image 1.0.5 -> 1.0.6"}', text)
        self.assertIn('ops/boot.json last: {"mem_available_mb":40,"oom_kill":4,"ts":"2026-11-30T01:10:00Z"}', text)
        self.assertIn("lifecycle lines (START STOP DEAD BOOT SUPERVISE PIDFILE MEM SIGNAL): 3, last 3:", text)
        self.assertIn("SIGNAL live sig=SIGTERM pid=612", text)
        self.assertIn("MEM oom_kill 0->4 top=sweep_xs.py:812", text)
        self.assertNotIn("DISABLE", text)
        boot = [ln for ln in shown if "BOOT boot_id=boot-A" in ln][0]
        rest = shown[shown.index(boot) + 1]
        self.assertTrue(rest.startswith("    "), rest)  # the long BOOT line continues on the next line
        self.assertTrue(boot.endswith(" image=1.0.5->1.0.6"), boot)  # cut at a space, not inside a field
        whole = boot + "".join(" " + ln[4:] for ln in shown[shown.index(boot) + 1:shown.index(boot) + 3])
        self.assertIn(" prev_mem_avail_mb=212 prev_swap_free_mb=0 prev_oom_kill=0 ", whole)
        self.assertIn(" gap_s=49 cause_hint=image_update", whole)
        self.assertIn("default-plugins.log last 5:\n  plugin 4 ok\n", text)
        self.assertIn("container-boot.log: unavailable (missing)", text)
        self.assertIn("agent.log lines stamped 2026-11-30T00:43Z to 2026-11-30T00:53Z (the 10 minutes before up_since, "
                      "read as UTC): 10, last 6:", text)
        self.assertNotIn("tick 43", text)
        self.assertIn("tick 48", text)
        self.assertNotIn("tick 54", text)
        self.assertIn("WARNING gateway: Main child exited, token=*** ***\n", text)
        self.assertIn("errors.log lines stamped 2026-11-30T00:43Z to 2026-11-30T00:53Z (the 10 minutes before up_since, "
                      "read as UTC): 2, last 2:", text)
        self.assertIn("ERROR fly: headers {'Authorization': ***}\n", text)
        self.assertIn("ERROR ran: fly deploy --access-token *** -a hermes-luke", text)
        self.assertNotIn(" in the last 256 KB of them", text)
        self.assertIn("top 3 of 3 processes by RSS:", text)
        for secret in ("FlyV1", "fm2_", "fo1_", "macaroon", TOKEN, TOKEN.split()[1], PRIVATE_IP, "FLY_API_TOKEN",
                       "SHOULDNOTSHOW"):
            self.assertNotIn(secret, text)
        self.assertTrue(all(len(ln) <= 300 for ln in shown))
        self.assertLessEqual(len(shown), dict((s[0], s[2]) for s in self.mod.SECTIONS)["box"])

    def test_a_huge_log_is_bisected(self):
        # a 20 MB agent.log: the minutes before up_since are found without reading it all
        big = self.logs / "agent.log"
        with open(big, "w") as f:
            for h in range(24):
                for m in range(60):
                    for s in range(0, 60, 4):
                        f.write(f"2026-11-29 {h:02d}:{m:02d}:{s:02d},000 INFO filler line {'x' * 40}\n")
            f.write("2026-11-30 00:50:00,000 ERROR the one before the restart\n")
            for s in range(200000):
                f.write(f"2026-11-30 01:{s % 60:02d}:00,000 INFO after\n")
        n, last, skipped = self.mod.stamped_between(big, self.mod.stamp_epoch("2026-11-30 00:43:20") or 0,
                                                    self.mod.stamp_epoch("2026-11-30 00:53:20"), 6)
        self.assertEqual((n, last, skipped), (1, ["2026-11-30 00:50:00,000 ERROR the one before the restart"], 0))

    def test_a_busy_window_is_read_back_from_up_since(self):
        # 3 lines a second of 200 bytes for 20 minutes: the 10 minutes before up_since hold about 360 KB, more than the
        # 256 KB read. The last lines before the box came up are the ones that matter: they are read, and the line says
        # how much of the window's start was not.
        log, up = self.logs / "agent.log", self.mod.stamp_epoch("2026-11-30 00:53:20")
        with open(log, "w") as f:
            for t in range(int(up) - 1200, int(up)):
                for k in range(3):
                    head = datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d %H:%M:%S") + f",{k:03d} INFO busy "
                    f.write(head + "x" * (199 - len(head)) + "\n")
            f.write("2026-11-30 00:53:19,999 CRITICAL gateway: Main child exited code=137\n")
            f.write("".join("2026-11-30 00:54:00,000 INFO after\n" for _ in range(100)))
        n, last, skipped = self.mod.stamped_between(log, up - 600, up, 6)
        self.assertEqual(last[-1], "2026-11-30 00:53:19,999 CRITICAL gateway: Main child exited code=137")
        self.assertTrue(last[0].startswith("2026-11-30 00:53:18,"), last)
        # the window holds 1801 lines (1800 of 200 bytes, then the CRITICAL one); the count is of the 256 KB read back
        # from its end, which the bisection finds to within 4 KB, and skipped is the bytes of the lines before them
        self.assertLess(abs(n - (1 << 18) // 200), 4096 // 200 + 2, n)
        self.assertEqual((skipped % 200, n + skipped // 200), (0, 1801))
        lines = []
        with mock.patch.dict(os.environ, {"HERMES_LOGS_DIR": str(self.logs)}):
            self.mod.sec_hermes_logs(lines.append, {})
        head = (f"agent.log lines stamped 2026-11-30T00:43Z to 2026-11-30T00:53Z (the 10 minutes before up_since, "
                f"read as UTC): {n} in the last 256 KB of them (the {-(-skipped // 1024)} KB before not read), last 6:")
        self.assertIn(head, lines)
        self.assertEqual(lines[lines.index(head) + 6], "  2026-11-30 00:53:19,999 CRITICAL gateway: Main child exited code=137")
        # a window that only just fits is read whole: no line says otherwise
        with open(log, "w") as f:
            f.write("".join(f"2026-11-30 00:4{m}:00,000 INFO before {'y' * 150}\n" for m in range(3)))
            f.write("".join(f"2026-11-30 00:{m:02d}:00,000 INFO inside {'z' * 2000}\n" for m in range(44, 54)))
            f.write("2026-11-30 00:53:19,999 CRITICAL gateway: Main child exited code=137\n")
        n, last, skipped = self.mod.stamped_between(log, up - 600, up, 6, window=20500)
        self.assertEqual((n, skipped), (11, 0))
        n, last, skipped = self.mod.stamped_between(log, up - 600, up, 6, window=10000)
        self.assertEqual(last[-1], "2026-11-30 00:53:19,999 CRITICAL gateway: Main child exited code=137")
        # every line of the window is either counted or among the bytes skipped (whole lines of 2037 bytes each)
        self.assertLess(n, 11)
        self.assertEqual((skipped % 2037, n + skipped // 2037), (0, 11))


if __name__ == "__main__":
    unittest.main()
