#!/usr/bin/env python3
"""procmgr: the only way daemons are started, stopped and checked on this box.

Usage (run from the workspace root, e.g. /opt/data/workspace/regime-tester):
  python3 scripts/procmgr.py start NAME -- <command...>   start NAME detached (no-op if alive)
  python3 scripts/procmgr.py stop NAME                    SIGTERM, wait 20s, SIGKILL
  python3 scripts/procmgr.py restart NAME                 stop, then start with the registered command
  python3 scripts/procmgr.py status [NAME]                pid, alive, uptime, heartbeat age, version
  python3 scripts/procmgr.py supervise                    start every registered daemon that is not alive
  python3 scripts/procmgr.py register NAME -- <command...> register without starting
  python3 scripts/procmgr.py disable NAME REASON          stop NAME and keep it off: start, restart and supervise refuse it,
                                                          and so does the same command under another name
  python3 scripts/procmgr.py enable NAME REASON           remove the disabled flag (does not start it)
  Both are appended to ops/daemons.log, which the health check reads.

Rules this enforces:
  - Identity is a pidfile (ops/pids/NAME.pid) plus a lock (ops/locks/NAME.lock), never a process name.
  - start double-forks and setsids, so the child's parent is init and it outlives the tool call. It does not outlive a
    restart of the whole box, which kills every process at once; that is why supervise runs every 5 minutes.
  - stdout/stderr go to ops/logs/NAME.log, unbuffered.
  - The registry (ops/daemons.json) remembers each NAME's command, so supervise and restart need no arguments.
  - status reports the git hash the process started from (ops/pids/NAME.version) next to HEAD, and stale_code: true
    when code (scripts/*.py, regime_tester/*.py) changed between the two (code_since.stale). The box commits its own
    results several times a day, so a version that is not HEAD alone says nothing: until 2026-12-17 it was the rule,
    and every daemon read stale minutes after a restart.
  - A pid is checked against ops/pids/NAME.id (the boot it started in, PID 1's start, and its own start time). After
    a box restart pids start again from low numbers, so an old pidfile can name an unrelated process: that one is
    not running, and stop never signals it. A pidfile without an identity file is checked as before.
  - One start at a time per name: ops/locks/NAME.start is held from the is_running check to the new pidfile, so the
    hourly pass, the 5-minute pass and the supervisor daemon never start the same daemon twice.
  - ops/daemons.log records START, STOP, DEAD (found not running by a supervise pass), BOOT (the box restarted
    since the last pass; ops/boot.json holds the boot last seen, and the line says what changed: see check_boot and
    boot_cause), MEM (the kernel's oom_kill count rose between two passes of one boot), SUPERVISE (a pass that found
    something), and from daemon_base SIGNAL (a daemon got SIGTERM, SIGINT or SIGHUP). supervise writes its own record
    to ops/supervise_last.json; ops/supervisor_heartbeat is the supervisor daemon's alone.
  - The pidfile and the lock can disagree (2026-12-17: liq_history and liq_daily_sum read dead by pidfile all day while
    supervise found their locks held and started nothing). On Linux /proc/locks names the process that holds NAME's
    lock, and status reports it as lock: own (the pidfile's process runs), pidfile_stale (the pidfile's process is gone
    and a process running NAME's registered command holds the lock: it is the daemon, alive, and supervise points the
    pidfile at it, logging PIDFILE), orphan (the lock is held by something else, such as a child that kept a copy of
    the lock's fd: NAME's daemon is not running and cannot start, and supervise reports it as blocked; nothing is
    killed automatically), free (nothing runs it), or held (held by a process this system cannot name: no /proc/locks,
    as on macOS, or on Linux no /proc/locks line and no readable process with the file open, as for a holder in
    another pid namespace sharing ops/ or another user's process; counted as running, as before, and the status row
    carries a holder_note that says so).
  - stop signals the process group of a daemon start() made: the group holds that daemon and its children only. A
    holder supervise adopted was started by someone else (a hand start shares its shell's group), so its group is
    signalled only when every process in it is the holder or the holder's descendant; else the pid alone.
  - What procmgr prints of another process's command line goes to Telegram and the recover record, so values that look
    like keys are masked first.
"""
import calendar, fcntl, json, os, re, select, signal, subprocess, sys, time

try:
    import boxfacts  # scripts/boxfacts.py: the platform, image and memory facts check_boot keeps in ops/boot.json
except Exception:  # noqa: BLE001 - those facts are extra; the boot check and the supervise pass work without them
    boxfacts = None
try:
    import code_since  # scripts/code_since.py: whether code changed since a daemon started, recover.py's rule too
except Exception:  # noqa: BLE001 - status must print without it; _stale_code then falls back to version != HEAD
    code_since = None

ROOT = os.getcwd()
OPS = os.path.join(ROOT, "ops")
REG = os.path.join(OPS, "daemons.json")
DLOG = os.path.join(OPS, "daemons.log")
PROC = "/proc"  # Linux only; without it (macOS) the boot and identity checks are skipped. Tests point it elsewhere.
ETC = "/etc"  # for /etc/hermes/image-provenance.json, the image's version; tests point it elsewhere too
# seconds from the previous boot's last pass to this boot's start beyond which the BOOT line says no_pass_for: the box
# was stopped, or hung, that long
LONG_GAP = 900
STARTING = 4  # start's exit code when another process holds NAME's start lock
BLOCKED = 5  # start's exit code when NAME's lock is held by a process that is not NAME's daemon


def _dirs():
    for sub in ("pids", "locks", "logs", "disabled"):
        os.makedirs(os.path.join(OPS, sub), exist_ok=True)


def _dlog(line):
    _dirs()
    with open(DLOG, "a") as f:
        f.write(time.strftime("%Y-%m-%dT%H:%M:%SZ ", time.gmtime()) + line + "\n")


def _event(line):
    """A lifecycle line (START, STOP, DEAD, BOOT, SUPERVISE, PIDFILE) in ops/daemons.log. Best effort: a full disk must
    not end a supervise pass half way, with the daemons after this one still dead."""
    try:
        _dlog(line)
    except OSError:
        pass


def _iso(ts):
    if ts is None:
        return "unknown"
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _by():
    """Who asked, for the log lines: PROCMGR_BY when the caller set it (hourly, cron-supervise), else the script or
    program of the parent process (recover.py, bash), else its pid."""
    by = os.environ.get("PROCMGR_BY", "").strip()
    if by:
        return by.replace(" ", "_")
    ppid = os.getppid()
    parts = [p for p in (_read(os.path.join(PROC, str(ppid), "cmdline")) or "").split("\0") if p]
    for p in parts:
        if p.endswith((".py", ".sh")):
            return os.path.basename(p)
    return os.path.basename(parts[0]) if parts else f"ppid:{ppid}"


DEFAULT_REG = os.path.join(OPS, "daemons.default.json")


def _read_reg(path):
    try:
        with open(path) as f:
            r = json.load(f)
        return r if isinstance(r, dict) else None
    except Exception:
        return None


def _reg():
    """The registry; when it is empty or unreadable, the copy in ops/daemons.default.json.

    On 2026-11-29 a full disk truncated ops/daemons.json to zero bytes, this returned {}, and the supervisor had
    nothing to restart for nine days. The default copy is written beside every good save and is committed.
    """
    r = _read_reg(REG)
    if r:
        return r
    d = _read_reg(DEFAULT_REG)
    if d:
        try:
            _dlog(f"registry {'empty' if r == {} else 'unreadable or missing'}; restored {len(d)} daemons from daemons.default.json")
            _save_reg(d)
        except Exception as exc:  # noqa: BLE001 - restoring is best effort, the default is still returned
            try:
                _dlog(f"registry restore failed: {exc}")
            except OSError:
                pass
        return d
    return r or {}


def _write_atomic(path, obj):
    """tmp file, flushed and synced, checked non-empty, then renamed. A failed write raises and leaves the old
    file in place; the old code let the error vanish when the unclosed file was collected, then renamed an empty
    file over the registry."""
    tmp = f"{path}.{os.getpid()}.tmp"  # one tmp per writer: a shared name lets two writers truncate and rename each other's file
    try:
        with open(tmp, "w") as f:
            json.dump(obj, f, indent=1)
            f.flush()
            os.fsync(f.fileno())
        if os.path.getsize(tmp) < 2:
            raise OSError(f"{os.path.basename(path)} write came out empty; kept the old file")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _save_reg(r):
    _dirs()
    _write_atomic(REG, r)
    if r:
        try:
            _write_atomic(DEFAULT_REG, r)
        except Exception as exc:  # noqa: BLE001
            _dlog(f"default registry copy not written: {exc}")


class _RegLock:
    """flock around read-modify-write of the registry; held only by start/register, never inside _reg/_save_reg."""
    def __enter__(self):
        _dirs()
        self.fd = os.open(os.path.join(OPS, "locks", "registry.lock"), os.O_RDWR | os.O_CREAT)
        fcntl.flock(self.fd, fcntl.LOCK_EX)
    def __exit__(self, *a):
        os.close(self.fd)


def _pidfile(n): return os.path.join(OPS, "pids", f"{n}.pid")
def _idfile(n): return os.path.join(OPS, "pids", f"{n}.id")
def _lockfile(n): return os.path.join(OPS, "locks", f"{n}.lock")
def _startlockfile(n): return os.path.join(OPS, "locks", f"{n}.start")
def _verfile(n): return os.path.join(OPS, "pids", f"{n}.version")
def _logfile(n): return os.path.join(OPS, "logs", f"{n}.log")
def _hbfile(n): return os.path.join(OPS, f"{n}_heartbeat")
def _disabledfile(n): return os.path.join(OPS, "disabled", f"{n}")


def _disabled():
    """{name: flag} for every disabled daemon."""
    out = {}
    folder = os.path.join(OPS, "disabled")
    if not os.path.isdir(folder):
        return out
    for name in os.listdir(folder):
        try:
            out[name] = json.load(open(os.path.join(folder, name)))
        except Exception:
            out[name] = {"name": name, "reason": "unreadable flag"}
    return out


def _script(cmd, base=None):
    """What names a daemon's command: the real path of the first .py it runs (relative to base, the repo root unless
    given), else the whole command."""
    for part in cmd or []:
        if str(part).endswith(".py"):
            return os.path.realpath(os.path.join(base or ROOT, part))
    return tuple(cmd or [])


def _same_cmd(a, b):
    """Two commands are the same daemon if they run the same script file."""
    return bool(a) and bool(b) and _script(a) == _script(b)


def is_disabled(n, cmd=None):
    """A disabled daemon stays off until enable: stop alone is undone by the supervisor within 60s.

    The flag covers the name and the command, so the same script under a new name is refused too.
    """
    flags = _disabled()
    if n in flags:
        return True
    return any(_same_cmd(cmd or _reg().get(n, {}).get("cmd"), flag.get("cmd")) for flag in flags.values())


def _disabled_reason(n):
    for name, flag in _disabled().items():
        if name == n or _same_cmd(_reg().get(n, {}).get("cmd"), flag.get("cmd")):
            return f"{flag.get('reason', '')} (flag {name})"
    return ""


def disable(n, reason=""):
    if len(reason.strip()) < 10:
        print("disable needs a reason, e.g. 'review: off until A2 two-cell test passes'"); return 2
    _dirs()
    with open(_disabledfile(n), "w") as f:
        json.dump({"name": n, "cmd": _reg().get(n, {}).get("cmd"), "reason": reason,
                   "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}, f)
    # pidfile_stale: the pidfile names an exited process while NAME's daemon runs under another pid; stop adopts it.
    # supervise skips a disabled name, so nothing else would ever stop or repoint it.
    if _alive(_pid(n)) or _lock_state(n)[0] == "pidfile_stale":
        stop(n)
    _dlog(f"DISABLE {n}: {reason}")
    print(f"{n}: disabled ({reason}); start, restart and supervise will refuse it until enable")
    return 0


def enable(n, reason=""):
    if len(reason.strip()) < 10:
        print("enable needs a reason, e.g. 'A2 two-cell test passed in 1a2b3c4'"); return 2
    try:
        os.remove(_disabledfile(n))
        _dlog(f"ENABLE {n}: {reason}")
        print(f"{n}: enabled (not started; use start or wait for supervise)")
    except FileNotFoundError:
        print(f"{n}: was not disabled")
    return 0


def _head():
    try:
        return subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, text=True,
                                       stderr=subprocess.DEVNULL).strip()
    except Exception:
        return "unknown"


def _pid(n):
    try:
        return int(open(_pidfile(n)).read().strip())
    except Exception:
        return None


# ---------------------------------------------------------------- /proc readers: each returns None without /proc
def _read(path):
    try:
        with open(path) as f:
            return f.read()
    except (OSError, UnicodeDecodeError):
        return None


def _boot_id():
    """This boot's id, /proc/sys/kernel/random/boot_id: the kernel makes a new one at every boot."""
    return (_read(os.path.join(PROC, "sys", "kernel", "random", "boot_id")) or "").strip() or None


def _btime():
    """Epoch seconds the kernel booted, the btime line of /proc/stat."""
    for line in (_read(os.path.join(PROC, "stat")) or "").splitlines():
        if line.startswith("btime "):
            try:
                return int(line.split()[1])
            except (IndexError, ValueError):
                return None
    return None


def _stat(pid):
    """The fields of /proc/PID/stat after the command name: state is [0], ppid [1], start time [19]."""
    text = _read(os.path.join(PROC, str(pid), "stat"))
    if not text or ")" not in text:
        return None
    return text.rsplit(")", 1)[1].split()


def _start_ticks(pid):
    """When PID started, in clock ticks after boot (field 22 of /proc/PID/stat). A pid given to a later process has a
    later start, so the pid and its start name one process within a boot."""
    try:
        return int(_stat(pid)[19])
    except (TypeError, IndexError, ValueError):
        return None


def _since_boot(ticks):
    """Epoch seconds of a start in ticks after boot; None when either part is unknown."""
    btime = _btime()
    if btime is None or ticks is None:
        return None
    return btime + ticks / os.sysconf("SC_CLK_TCK")


def _alive(pid):
    if not isinstance(pid, int) or pid <= 1:  # -1 or 0 would signal whole groups; pid 1 is init, never a daemon
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    st = _stat(pid)  # zombie check
    return not (st and st[0] == "Z")


# ---------------------------------------------------------------- pid identity: which process a pidfile meant
def _write_pid(n, pid, adopted=False):
    """The pidfile and identity file of a process start() made, or of the lock holder supervise adopted (adopted: True
    in the identity, so stop knows procmgr did not make its process group). The old identity goes first, so a crash in
    between leaves a pidfile with no identity (checked as before) rather than one with another process's."""
    try:
        os.remove(_idfile(n))
    except OSError:
        pass
    with open(_pidfile(n), "w") as f:
        f.write(str(pid))
    # pid1_start: a container restarted on the same kernel keeps the boot_id but starts PID 1 again
    ident = {"pid": pid, "boot_id": _boot_id(), "start": _start_ticks(pid), "pid1_start": _start_ticks(1)}
    if adopted:
        ident["adopted"] = True
    if ident["boot_id"] or ident["start"] is not None:
        try:
            _write_atomic(_idfile(n), ident)
        except OSError:
            pass


def _ident(n):
    try:
        with open(_idfile(n)) as f:
            ident = json.load(f)
    except (OSError, ValueError):
        return {}
    return ident if isinstance(ident, dict) else {}


def _other_boot(ident):
    """True when the identity was written in an earlier boot: another boot_id, or the same one with PID 1 started
    again since (a container restarted on the same kernel, which check_boot counts as a restart too). False when it
    matches or there is nothing to compare."""
    boot = _boot_id()
    if ident.get("boot_id") and boot and ident["boot_id"] != boot:
        return True
    then, now = ident.get("pid1_start"), _start_ticks(1)
    return then is not None and now is not None and then != now


def _same_process(n, pid):
    """False when ops/pids/NAME.id shows pid is not the process start() made: one of another boot (the box restarted
    and pids began again from low numbers), or a later process given the same pid. True when it matches, and when
    there is nothing to compare (no identity file, one for another pid, or no /proc): kill -0 decides, as before."""
    ident = _ident(n)
    if ident.get("pid") != pid:
        return True
    if _other_boot(ident):
        return False
    start = _start_ticks(pid)
    return ident.get("start") is None or start is None or ident["start"] == start


def _alive_as(n, pid):
    """pid is alive and is the process start() made for NAME."""
    return _alive(pid) and _same_process(n, pid)


def _lock_held(n):
    """True if some process holds NAME's lock (the daemon acquires it in daemon_base.run_loop)."""
    _dirs()
    fd = os.open(_lockfile(n), os.O_RDWR | os.O_CREAT)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    except OSError:
        return True
    finally:
        os.close(fd)


# ---------------------------------------------------------------- who holds NAME's lock (Linux /proc only)
def _flocks():
    """(pid, major, minor, inode) of every FLOCK lock held in /proc/locks; None when there is no /proc/locks (macOS).

    A line reads '1: FLOCK  ADVISORY  WRITE 4321 fd:01:1311 0 EOF': the pid that took the lock, then the device
    (major:minor, hex) and inode of the file. A process waiting for a lock is listed as '1: -> FLOCK ...': not a holder.
    For flock the pid stays the taker's after it exits while a copy of its fd keeps the lock; in a pid namespace (a
    container) such a lock is left out."""
    text = _read(os.path.join(PROC, "locks"))
    if text is None:
        return None
    out = []
    for line in text.splitlines():
        tok = line.split()
        if len(tok) < 6 or tok[1] != "FLOCK":
            continue
        try:
            major, minor, ino = tok[5].split(":")
            out.append((int(tok[4]), int(major, 16), int(minor, 16), int(ino)))
        except ValueError:
            continue
    return out


def _argv(pid):
    """/proc/PID/cmdline as a list; None when it cannot be read (no such process, a zombie, or no /proc)."""
    if not isinstance(pid, int) or pid <= 0:
        return None
    parts = [p for p in (_read(os.path.join(PROC, str(pid), "cmdline")) or "").split("\0") if p]
    return parts or None


def _has_open(pid, st):
    """True when PID has the file st (an os.stat result) open, False when not, None when its fds cannot be read."""
    folder = os.path.join(PROC, str(pid), "fd")
    try:
        fds = os.listdir(folder)
    except FileNotFoundError:
        return False
    except OSError:
        return None
    for fd in fds:
        try:
            s = os.stat(os.path.join(folder, fd))
        except OSError:
            continue
        if (s.st_dev, s.st_ino) == (st.st_dev, st.st_ino):
            return True
    return False


def _fd_holders(st):
    """Live processes with the file open: who keeps a lock whose taker has exited, through a copy of its fd."""
    try:
        pids = sorted(int(p) for p in os.listdir(PROC) if p.isdigit())
    except OSError:
        return []
    return [p for p in pids if p != os.getpid() and _has_open(p, st)]


def lock_holder(n, scan=True):
    """Who holds ops/locks/NAME.lock, read from /proc without taking the lock. None when this system has no
    /proc/locks (macOS): nothing is known, and callers keep the old rule. {} when no holder is found. Else
    {pid, argv, inherited, taker}: inherited is True when the process that took the lock (taker) is gone and the lock
    lives on in a copy of its fd, made by a fork without exec; pid is then a live process found with the file open, or
    None when none is found (its fds cannot be read): the holder is unknown, and the taker's pid, gone or given to
    another process, is not it.

    The taker's line is the first place to look. When it names no live process with the file open, or there is no line
    (in a pid namespace, a container, the kernel leaves out a lock whose taker has exited; a filesystem can also report
    another device than stat), scan=True looks through /proc/PID/fd for processes with the file open. run_loop writes
    its pid into the lock file once it holds the lock, so a process whose pid is the one written there took it itself."""
    locks = _flocks()
    if locks is None:
        return None
    try:
        st = os.stat(_lockfile(n))
    except OSError:
        return {}
    dev = (os.major(st.st_dev), os.minor(st.st_dev), st.st_ino)
    takers = [pid for pid, major, minor, ino in locks if (major, minor, ino) == dev]
    taker = takers[0] if takers else None
    argv = _argv(taker)
    if argv and _has_open(taker, st) is not False:  # a pid freed and given to a later process lacks the file
        return {"pid": taker, "argv": argv, "inherited": False, "taker": taker}
    held = _fd_holders(st) if scan else []
    if not held:
        if not takers:
            return {}
        return {"pid": None, "argv": None, "inherited": True, "taker": taker}
    written = (_read(_lockfile(n)) or "").strip()
    pid = int(written) if written.isdigit() and int(written) in held else held[0]
    return {"pid": pid, "argv": _argv(pid), "inherited": str(pid) != written, "taker": taker}


def _runs_cmd(n, pid, argv):
    """argv (a process's command line) runs NAME's registered script, read from the process's own directory."""
    try:
        cwd = os.readlink(os.path.join(PROC, str(pid), "cwd"))
    except OSError:
        cwd = ROOT
    cmd = _reg().get(n, {}).get("cmd")
    return bool(cmd) and bool(argv) and _script(cmd) == _script(argv, cwd)


def _lock_state(n):
    """(state, holder) for NAME, state one of own, pidfile_stale, orphan, free, held (see the module notes); holder
    is lock_holder's dict for pidfile_stale and orphan, else None.

    An orphan is looked at twice, 0.2s apart: a lock probe by another procmgr pass (_lock_held) holds the lock for an
    instant, and that pass is not a process to report."""
    for attempt in (1, 2):
        if _alive_as(n, _pid(n)):
            return "own", None
        if not _lock_held(n):
            return "free", None
        h = lock_holder(n)
        if not h:  # no /proc/locks, or no line for the file (let go between the two reads): as before
            return "held", None
        if not h["inherited"] and _runs_cmd(n, h["pid"], h["argv"]):
            return "pidfile_stale", h
        if attempt == 1:
            time.sleep(0.2)
    return "orphan", h


_SECRET_WORD = re.compile(r"(?i)(key|token|secret|passw|auth|bearer|credential)")


def _masked(argv):
    """argv with what looks like a key masked: values of this process's key-named environment variables, the value of
    NAME=VALUE or of the argument after --NAME when NAME names a secret, and long letter-and-digit words (a key or
    token pasted on a command line). A script path has a '/' or '.', so it stays readable."""
    keys = [v for k, v in os.environ.items() if _SECRET_WORD.search(k) and len(v) >= 6]
    out, hide = [], False
    for arg in argv or []:
        a = str(arg)
        for v in keys:
            a = a.replace(v, "***")
        name, eq, _ = a.partition("=")
        if hide:
            a, hide = "***", False
        elif eq and _SECRET_WORD.search(name):
            a = name + "=***"
        elif a.startswith("-") and _SECRET_WORD.search(a):
            hide = True
        elif re.fullmatch(r"[A-Za-z0-9_+=-]{20,}", a) and re.search(r"\d", a) and re.search(r"[A-Za-z]", a):
            a = "***"
        out.append(a)
    return out


def _holder_note(n, h):
    """'NAME lock held by pid P 'command', not its daemon': the clause supervise, start, stop and recover print. With
    no live holder found (pid None) it says the holder is unknown rather than name the taker's pid, which is gone or
    now another process's."""
    h = h or {}
    if not h.get("pid"):
        taker = f"pid {h['taker']}, which took it," if h.get("taker") else "the process that took it"
        return (f"{n} lock held by an unknown process ({taker} has exited; no process this user can read has the lock "
                f"file open), not its daemon")
    cmd = " ".join(_masked(h.get("argv"))) or "?"
    if len(cmd) > 120:  # the end names the script; a long interpreter path is the part to lose
        cmd = "..." + cmd[-117:]
    note = f"{n} lock held by pid {h['pid']} '{cmd}'"
    if h.get("inherited"):
        taker = f"pid {h['taker']}" if h.get("taker") else "a process"
        note += f" (a copy of the fd of {taker}, which took it and exited)"
    return note + ", not its daemon"


def _held_note(n):
    """The status note of a 'held' row: the lock is held, nobody can be named, and supervise counts NAME as running."""
    why = ("no /proc/locks line and no process this user can read has the lock file open (a holder in another pid "
           "namespace, or another user's process)" if _flocks() is not None else "this system has no /proc/locks")
    return f"{n} lock held by a process procmgr cannot name ({why}); supervise counts it as running and starts nothing"


def _repoint(n, h, by):
    """Point NAME's pidfile and identity at h's process, the copy of NAME's daemon that holds its lock. Its version is
    taken from its heartbeat when the heartbeat is its own (run_loop writes pid and version), so stale_code is right.
    The caller holds NAME's start lock, so two passes do not both repair it."""
    old, new = _pid(n), h["pid"]
    _write_pid(n, new, adopted=True)
    try:
        with open(_hbfile(n)) as f:
            hb = json.load(f)
        if isinstance(hb, dict) and hb.get("pid") == new and hb.get("version") not in (None, "", "unknown"):
            with open(_verfile(n), "w") as f:
                f.write(str(hb["version"]))
    except (OSError, ValueError):
        pass
    _event(f"PIDFILE {n} {old or 'none'} -> {new} by={by}")
    return old, new


def _adopt(n, by, wait=0.0):
    """When NAME is pidfile_stale, repoint its pidfile at the lock holder; (old, new) pids, or None when it was not
    (or another process holds the start lock after wait seconds)."""
    lock = _start_lock(n, wait)
    if lock is None:
        return None
    try:
        state, h = _lock_state(n)
        return _repoint(n, h, by) if state == "pidfile_stale" else None
    finally:
        os.close(lock)


def is_running(n):
    """NAME's daemon is running: its pidfile's process, a copy holding its lock under another pid, or a lock holder this
    system cannot name (as before). An orphan holder is not NAME's daemon: False, and start still refuses (BLOCKED)."""
    return _lock_state(n)[0] in ("own", "pidfile_stale", "held")


def _start_lock(n, wait=0.0):
    """The fd holding ops/locks/NAME.start, or None when another process still holds it after wait seconds."""
    _dirs()
    fd = os.open(_startlockfile(n), os.O_RDWR | os.O_CREAT)
    end = time.time() + wait
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except OSError:
            if time.time() >= end:
                os.close(fd)
                return None
            time.sleep(0.2)


def _wait_closed(fd, timeout):
    """Read the pipe until every writer has closed it (EOF), or for timeout seconds."""
    end = time.time() + timeout
    while True:
        left = end - time.time()
        if left <= 0 or not select.select([fd], [], [], left)[0] or not os.read(fd, 64):
            return


def _dead_line(n):
    """DEAD NAME and what its last run left: the pid, the last heartbeat and its phase, whether it started in this
    boot or an earlier one (boot=previous: the box restarted, the kernel or only the container, as check_boot
    counts it), and the exit reason run_loop wrote, if any."""
    pid = _pid(n)
    try:
        with open(_hbfile(n)) as f:
            hb = json.load(f)
        hb = hb if isinstance(hb, dict) else {}
    except (OSError, ValueError):
        hb = {}
    ident = _ident(n)
    when = "unknown"
    if ident.get("pid") == pid and ident.get("boot_id") and _boot_id():
        when = "previous" if _other_boot(ident) else "same"
    line = (f"DEAD {n} pid={pid or 'none'} last_heartbeat={hb.get('ts') or 'none'} phase={hb.get('phase') or 'none'} "
            f"boot={when}")
    if hb.get("exit_reason"):
        line += f" exit={hb['exit_reason']}"
    return line[:400]


def _start(n, cmd, by=None, wait=0.0, dead=False):
    """start() with what happened: (exit code, what), what being started, running (already, or started by another
    process meanwhile), busy (another process holds the start lock), blocked (NAME's lock is held by a process that is
    not its daemon: a new daemon would exit at once on it), disabled or nocmd. dead=True (a supervise pass) logs the
    DEAD line first, only when this call is the one that starts it."""
    if not cmd:
        cmd = _reg().get(n, {}).get("cmd")
    if not cmd:
        print(f"{n}: no command given and none registered"); return 2, "nocmd"
    if is_disabled(n, cmd):
        print(f"{n}: disabled, not started ({_disabled_reason(n) or 'same command as a disabled daemon'}); "
              f"run procmgr.py enable <name> <reason> first"); return 3, "disabled"
    _dirs()
    with _RegLock():
        r = _reg()
        if r.get(n, {}).get("cmd") != cmd:  # supervise passes the registered command: nothing to write
            r[n] = {"cmd": cmd}; _save_reg(r)
    lock = _start_lock(n, wait)
    if lock is None:
        print(f"{n}: another process is starting it; left to that one"); return STARTING, "busy"
    try:
        state, holder = _lock_state(n)
        if state == "orphan":
            print(f"{n}: not started: {_holder_note(n, holder)}; not killed, see ops/RUNBOOK.md"); return BLOCKED, "blocked"
        if state == "pidfile_stale":  # the daemon runs under another pid: point the pidfile at it
            try:
                _repoint(n, holder, by or _by())
            except OSError as exc:  # a full disk: it still runs, and the next pass repairs the pidfile
                print(f"{n}: pidfile not repaired: {exc}")
        if state != "free":
            print(f"{n}: already running (pid {_pid(n)})"); return 0, "running"
        by = by or _by()
        if dead:
            _event(_dead_line(n))
        rd, wr = os.pipe()  # close-on-exec: the parent reads EOF once the grandchild has exec'd (or died)
        try:
            pid = os.fork()
        except OSError:  # EAGAIN or ENOMEM under load: the supervisor daemon must not leak two fds per try
            os.close(rd)
            os.close(wr)
            raise
        if pid == 0:  # child: nothing here may return, or a second copy of the caller would run on
            code = 127
            try:
                os.close(rd)
                os.close(lock)
                os.setsid()
                if os.fork() != 0:
                    code = 0  # first child exits; grandchild is orphaned to init
                else:
                    os.chdir(ROOT)
                    os.umask(0o022)
                    # Opened here, not before the fork. A log opened in the parent is
                    # shared with the child, and a seek in one moves the other's offset,
                    # so the next write lands past the end and the kernel pads the gap
                    # with NUL bytes. Those NULs have crashed readers of this log.
                    log = open(_logfile(n), "ab", buffering=0)
                    devnull = os.open(os.devnull, os.O_RDONLY)
                    os.dup2(devnull, 0); os.dup2(log.fileno(), 1); os.dup2(log.fileno(), 2)
                    _write_pid(n, os.getpid())
                    with open(_verfile(n), "w") as f:
                        f.write(_head())
                    env = dict(os.environ, PYTHONUNBUFFERED="1", DAEMON_NAME=n)
                    env.pop("PROCMGR_BY", None)  # the daemon's own starts (the supervisor's) are its, not this caller's
                    os.execvpe(cmd[0], cmd, env)
            except BaseException as e:  # pragma: no cover
                try:
                    os.write(2, f"exec failed: {e}\n".encode())
                except OSError:
                    pass
            os._exit(code)
        os.close(wr)
        os.waitpid(pid, 0)  # reap the first child
        _wait_closed(rd, 10)  # the pidfile and identity are written before the lock is let go
        os.close(rd)
        time.sleep(0.5)
        p = _pid(n)
        alive = _alive(p)
        ver = _head()
        print(f"{n}: started pid {p} (parent {_ppid(p)}), log {_logfile(n)}, version {ver}")
        _event(f"START {n} pid={p} version={ver} by={by}" + ("" if alive else " (not running 0.5s later)"))
        return (0 if alive else 1), "started"
    finally:
        os.close(lock)


def start(n, cmd, by=None, wait=15.0):
    """Start NAME detached; a no-op when it is running. When another process is starting the same name it waits up to
    wait seconds for that start and then finds it running (exit 0), or gives up with exit 4 (STARTING)."""
    return _start(n, cmd, by=by, wait=wait)[0]


def _ppid(pid):
    try:
        return int(_stat(pid)[1])
    except (TypeError, IndexError, ValueError):
        return None


def _own_group(pid):
    """True when every process in pid's process group is pid or one of its descendants (read from /proc), so a signal
    to the group reaches nothing else; False when anything else is in it, or /proc cannot say."""
    try:
        pgid = os.getpgid(pid)
        pids = [int(p) for p in os.listdir(PROC) if p.isdigit()]
    except OSError:
        return False
    parent, members = {}, []
    for p in pids:
        try:
            st = _stat(p)
            parent[p] = int(st[1])
            if int(st[2]) == pgid:
                members.append(p)
        except (TypeError, IndexError, ValueError):  # exited meanwhile, or unreadable
            continue
    if pid not in members:
        return False
    for m in members:
        seen = set()
        while m != pid and m in parent and m not in seen:
            seen.add(m)
            m = parent[m]
        if m != pid:
            return False
    return True


def _signal(pid, sig, group):
    if group:
        try:
            os.killpg(os.getpgid(pid), sig)
            return
        except Exception:
            pass
    try:
        os.kill(pid, sig)
    except ProcessLookupError:
        pass


def stop(n, timeout=20, by=None):
    pid = _pid(n)
    adopted = None
    if not _alive_as(n, pid):
        # the daemon may run under another pid than its pidfile's (a second start overwrote it): adopt it, then stop it
        try:
            adopted = _adopt(n, by or _by(), wait=15)
        except OSError as exc:
            print(f"{n}: pidfile not repaired: {exc}")
            adopted = None
        if adopted is None:
            if _alive(pid):
                print(f"{n}: not running; pid {pid} in its pidfile now belongs to another process (another boot, or the "
                      f"pid was reused), not signalled"); return 0
            state, holder = _lock_state(n)
            if state == "orphan":
                print(f"{n}: not running; {_holder_note(n, holder)}, not signalled"); return 0
            print(f"{n}: not running"); return 0
        pid = adopted[1]
    # A process start() made has a group of its own (setsid): it and its children. An adopted holder's group is whoever
    # started it, and a copy started by hand shares its shell's group with everything else that shell ran (2026-12-17
    # review: stopping one killed an unrelated sleep and the shell). That group is signalled only when it is the
    # holder's alone; else the pid only.
    ident = _ident(n)
    group = not (adopted or (ident.get("adopted") and ident.get("pid") == pid)) or _own_group(pid)
    _event(f"STOP {n} pid={pid} by={by or _by()}" + ("" if group else " pid_only"))
    _signal(pid, signal.SIGTERM, group)
    t0 = time.time()
    while _alive(pid) and time.time() - t0 < timeout:
        time.sleep(0.5)
    if _alive(pid):
        _signal(pid, signal.SIGKILL, group)
        time.sleep(0.5)
    how = "killed" if time.time() - t0 >= timeout else "terminated"
    print(f"{n}: stopped (pid {pid}, {how}"
          + (")" if group else "; pid only, its process group holds other processes)"))
    return 0


def _stale_code(ver, head):
    """Code changed between a daemon's version and HEAD (code_since.stale). Without that module any other commit
    counts, as it did until 2026-12-17: a restart too many, never a daemon left on old code."""
    return ver not in ("?", head) if code_since is None else code_since.stale(ROOT, ver, head)


def status(names=None):
    r = _reg()
    names = names or sorted(r.keys())
    head = _head()
    out = []
    for n in names:
        pid = _pid(n)
        lock, holder = _lock_state(n)
        if lock == "own":
            holder = lock_holder(n, scan=False) or None
        # pidfile_stale: the pidfile's process is gone, but NAME's daemon runs and holds its lock under another pid
        alive = lock in ("own", "pidfile_stale")
        holder_pid = holder.get("pid") if holder else None
        up = None
        if alive:
            try:
                up = int(time.time() - os.stat(os.path.join(PROC, str(pid if lock == "own" else holder_pid))).st_ctime)
            except Exception:
                pass
        hb_age, hb = None, {}
        try:
            hb = json.load(open(_hbfile(n)))
            hb_age = int(time.time() - hb.get("ts_epoch", 0))
        except Exception:
            pass
        try:
            ver = open(_verfile(n)).read().strip()
        except Exception:
            ver = "?"
        row = {"name": n, "pid": pid, "alive": alive, "uptime_s": up, "heartbeat_age_s": hb_age,
               "phase": hb.get("phase"), "cycles": hb.get("cycles"), "last_error": hb.get("last_error"),
               "version": ver, "head": head, "stale_code": alive and _stale_code(ver, head),
               "disabled": is_disabled(n), "lock": lock, "holder_pid": holder_pid}
        if lock == "orphan":
            row["holder_cmd"] = " ".join(_masked(holder.get("argv")))[:200] or None
            row["holder_note"] = _holder_note(n, holder)
        elif lock == "held":  # not alive, yet supervise counts it as running: the row says why the two differ
            row["holder_note"] = _held_note(n)
        out.append(row)
        print(json.dumps(row))
    return out


# ---------------------------------------------------------------- box restarts and the supervise pass
def _boot_facts():
    """What check_boot keeps beside the boot itself, read by scripts/boxfacts.py: platform (Fly's variables, by exact
    name), platform_source (env, or the ancestor process they were read from), net6pn (a hash of FLY_PRIVATE_IP, never
    the address), image (from /etc/hermes/image-provenance.json), pid1 (the first token of PID 1's command line) and
    last (the memory snapshot). {} when boxfacts cannot be loaded. Never raises: a fact that cannot be read is absent."""
    if boxfacts is None:
        return {}
    try:
        plat, net, source = boxfacts.platform(PROC)
        img, _ = boxfacts.image(os.path.join(ETC, "hermes", "image-provenance.json"))
        return {"platform": plat, "platform_source": source, "net6pn": net, "image": img,
                "pid1": boxfacts.pid1(PROC), "last": boxfacts.memory(PROC)}
    except Exception:  # noqa: BLE001
        return {}


def _d(x):
    """x when it is a dict, else {}: ops/boot.json is read back, and a hand-edited or older record must not break a pass."""
    return x if isinstance(x, dict) else {}


def _epoch(stamp):
    try:
        return calendar.timegm(time.strptime(str(stamp), "%Y-%m-%dT%H:%M:%SZ"))
    except (TypeError, ValueError):
        return None


def _ref_label(ref):
    """FLY_IMAGE_REF shortened: its digest (sha256: and 12 characters) when it has one, else its tag."""
    if "@" in ref:
        return ref.split("@", 1)[1][:19]
    tail = ref.rsplit("/", 1)[-1]
    return tail.split(":", 1)[1] if ":" in tail else tail


def _image_ids(rec):
    """What names the image a record ran: (field, label) for version and revision from the provenance file and
    FLY_IMAGE_REF, each None when unknown."""
    img, plat = _d(rec.get("image")), _d(rec.get("platform"))
    ref, rev = plat.get("FLY_IMAGE_REF"), img.get("revision")
    return {"version": img.get("version"), "ref": _ref_label(str(ref)) if ref else None,
            "revision": str(rev)[:12] if rev else None}


def boot_cause(prev, cur, up=None):
    """Why the box restarted, as far as two records can tell. prev is the previous boot's ops/boot.json, cur this boot's
    new one, up the epoch this boot came up (its up_since). Returns {fields: the text the BOOT line adds, cause_hint,
    why: the short reason the supervise line carries, gap_s}.

    cause_hint is computed from these comparisons only, the first that matches:
      image_update   the image differs: its version or revision (/etc/hermes/image-provenance.json) or FLY_IMAGE_REF.
                     A new image was pushed to the Machine, which restarts it. The stable image was pushed 2026-12-16
                     13:29Z (v1.0.5) and 23:04Z (v1.0.6), and one restart followed each.
      config_update  the same image, but FLY_MACHINE_VERSION differs: the Machine's config was changed (fly machine
                     update, a deploy, a memory or restart-policy change), which restarts it too.
      host_move      the same image and machine version, but net6pn (FLY_PRIVATE_IP's hash) or FLY_REGION differs: the
                     Machine came up on another host (a migration, or its host was drained).
      same_config    the machine version and net6pn were both compared and are the same: nothing about the Machine
                     changed. It went down on its own (the gateway, its main process, exited or was OOM-killed, the VM
                     ran out of memory, the host rebooted) or was stopped and started again (autostop and autostart, or
                     by hand). The prev_ memory fields speak to the first; a long time without a pass (no_pass_for)
                     to a stop, or to a hang before the end.
      same_image     the image is the same, but the machine version or net6pn could not be compared (no Fly variable
                     readable in one boot): a config update or a host move cannot be told from a crash here, so this
                     is not same_config.
      unknown        nothing to compare: the first record, a previous record written before these facts were kept, or
                     neither the image nor the machine version readable in both boots.
    gap_s is the seconds from the previous boot's last pass (last_seen) to this boot's up_since: how long no pass ran,
    not how long the box was down. Passes run every minute (the supervisor daemon) or every five (regime-supervise), so
    a few minutes is the restart itself; over LONG_GAP the line adds no_pass_for=<gap_s>. A stopped box and one that
    hung before it died (memory thrashing stalls the passes too) look the same, and the prev_ fields are that old.
    prev_oom_kill is the kernel's count over the whole previous boot, not its last minutes: a MEM line says when."""
    first = not prev.get("boot_id")
    gone = "none" if first else "unknown"  # a value the previous record lacks
    pp, cp, last = _d(prev.get("platform")), _d(cur.get("platform")), _d(prev.get("last"))

    def val(v, missing):
        return missing if v is None or v == "" else v

    def changed(a, b):
        return a is not None and b is not None and str(a) != str(b)

    def same(a, b):
        return a is not None and b is not None and str(a) == str(b)

    pi, ci = _image_ids(prev), _image_ids(cur)
    image_changed = any(changed(pi[k], ci[k]) for k in pi)
    image_same = not image_changed and any(same(pi[k], ci[k]) for k in pi)
    show = next((k for k in pi if changed(pi[k], ci[k])), None) or next((k for k in ci if ci[k]), "version")
    mv_prev, mv_cur = pp.get("FLY_MACHINE_VERSION"), cp.get("FLY_MACHINE_VERSION")
    rg_prev, rg_cur = pp.get("FLY_REGION"), cp.get("FLY_REGION")
    net = ("unknown" if not (prev.get("net6pn") and cur.get("net6pn"))
           else "same" if prev["net6pn"] == cur["net6pn"] else "changed")
    moved = net == "changed" or changed(rg_prev, rg_cur)
    if image_changed:
        hint = "image_update"
    elif changed(mv_prev, mv_cur):
        hint = "config_update"
    elif moved:
        hint = "host_move"
    elif same(mv_prev, mv_cur) and net == "same":
        hint = "same_config"
    elif same(mv_prev, mv_cur) or image_same:  # a machine version names its image: the same one, the same image
        hint = "same_image"
    else:
        hint = "unknown"
    seen = _epoch(prev.get("last_seen"))
    gap = int(up - seen) if up is not None and seen is not None else None
    region = val(rg_cur, "unknown") if not changed(rg_prev, rg_cur) else f"{rg_prev}->{rg_cur}"
    p1 = cur.get("pid1") if not changed(prev.get("pid1"), cur.get("pid1")) else f"{prev['pid1']}->{cur['pid1']}"
    top = f"{last['top']}:{val(last.get('top_mb'), '?')}" if last.get("top") else gone
    fields = (f"machine_version={val(mv_prev, gone)}->{val(mv_cur, 'unknown')} "
              f"image={val(pi[show], gone)}->{val(ci[show], 'unknown')} region={region} net6pn={net} "
              f"pid1={val(p1, 'unknown')} prev_mem_avail_mb={val(last.get('mem_available_mb'), gone)} "
              f"prev_swap_free_mb={val(last.get('swap_free_mb'), gone)} prev_oom_kill={val(last.get('oom_kill'), gone)} "
              f"prev_psi_full_avg60={val(last.get('psi_full_avg60'), gone)} prev_top={top} "
              f"prev_procs={val(last.get('procs'), gone)} prev_last_seen={val(last.get('ts'), gone)} "
              f"gap_s={val(gap, gone)} cause_hint={hint}")
    quiet = gap is not None and gap > LONG_GAP
    if quiet:
        fields += f" no_pass_for={gap}"
    mem = last.get("mem_available_mb")
    memory = f"prev mem avail {mem} MB" if mem is not None else "prev mem avail unknown"
    if last.get("oom_kill"):  # the kernel's count since that boot began, maybe days before: not a kill at the end
        memory += f", prev oom_kill {last['oom_kill']} over that boot"
    kept = ("same image and machine version" if same(mv_prev, mv_cur) else "same image" if image_same
            else "image not compared")
    unseen = " and ".join(w for w, ok in (("machine version", same(mv_prev, mv_cur)), ("host", net != "unknown"))
                          if not ok)
    if hint == "image_update":
        why = f"image {val(pi[show], 'unknown')} -> {val(ci[show], 'unknown')}"
    elif hint == "config_update":
        why = f"machine config changed, version {mv_prev} -> {mv_cur}" + (", same image" if image_same else "")
    elif hint == "host_move":
        why = (f"another host{f', region {rg_prev} -> {rg_cur}' if changed(rg_prev, rg_cur) else ''}, "
               f"{kept}, {memory}")
    elif hint == "same_config":
        why = f"{kept}, {memory}"
    elif hint == "same_image":
        why = f"same image, {unseen} not compared, {memory}"
    else:
        why = f"cause unknown, {memory}"
    if quiet:
        why += f", no pass for {gap}s before it came up"
    # values come from files and the environment: no bracket may reach the supervise line, whose parsers read
    # 'dead [...]' and ', blocked [...]' off it
    return {"fields": re.sub(r"[\[\]\n\r\t]", "?", fields), "cause_hint": hint, "why": re.sub(r"[\[\]\n\r\t]", "?", why),
            "gap_s": gap}


def check_boot(by=None):
    """Has the box restarted since the last pass? Compares this boot (boot_id, and PID 1's start, which changes when
    only a container restarts) with ops/boot.json, writes the current one there with last_seen, and logs one BOOT
    line per new boot, whichever pass sees it first. Returns None when nothing changed or there is no /proc (macOS),
    else {at: when the box came up, boot_id, previous: the earlier boot_id (None at the first record, first=True),
    previous_last_seen: the last pass that saw the earlier boot, cause_hint, why, gap_s (see boot_cause)}.

    Each pass also records what the next boot compares against (scripts/boxfacts.py): Fly's variables, net6pn, the
    image, PID 1, and 'last', a memory snapshot overwritten every pass, since a boot resets dmesg, /proc/vmstat and the
    cgroup counters and this is all that survives of the minute before a death. A pass that cannot read a fact keeps
    what an earlier pass of the same boot found: the supervisor daemon's parent is init, so it may see no Fly variable.
    When the kernel's oom_kill count rose since the last pass of the same boot, one MEM line names it.

    A restart counts as seen only once ops/boot.json says so. When it cannot be written (a full disk) this raises
    OSError and logs nothing, so the first pass that can write it reports the restart, once; before, every pass
    until then found the same restart again and the 5-minute job posted it each time. Reading the facts never raises."""
    boot = _boot_id()
    if not boot:
        return None
    btime, pid1 = _btime(), _start_ticks(1)
    up = _since_boot(pid1) or btime  # when the box came up: PID 1's start, else the kernel's boot
    facts = _boot_facts()  # read before the lock, which every pass takes
    now = time.time()
    path = os.path.join(OPS, "boot.json")
    _dirs()
    fd = os.open(os.path.join(OPS, "locks", "boot.check"), os.O_RDWR | os.O_CREAT)  # one reader-writer at a time
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            with open(path) as f:
                prev = json.load(f)
        except (OSError, ValueError):
            prev = None
        prev = prev if isinstance(prev, dict) else {}
        same = prev.get("boot_id") == boot and (prev.get("pid1_start") is None or pid1 is None
                                                or prev.get("pid1_start") == pid1)
        rec = {"boot_id": boot, "btime": btime, "pid1_start": pid1, "up_since": _iso(up),
               "first_seen": prev.get("first_seen") if same else _iso(now), "last_seen": _iso(now),
               "last_seen_by": by or _by()}
        kept = prev if same else {}
        plat = {**_d(kept.get("platform")), **_d(facts.get("platform"))}
        for key, value in (("platform", plat), ("platform_source", facts.get("platform_source")),
                           ("net6pn", facts.get("net6pn")), ("image", facts.get("image")), ("pid1", facts.get("pid1"))):
            value = value or kept.get(key)
            if value:
                rec[key] = value
        snap = _d(facts.get("last"))
        rec["last"] = snap if any(v is not None for k, v in snap.items() if k != "ts") else _d(kept.get("last")) or snap
        cause = None
        if not same:
            try:
                cause = boot_cause(prev, rec, up)
            except Exception as exc:  # noqa: BLE001 - the restart is still recorded, without a cause
                cause = {"fields": f"cause_hint=unknown (cause check failed: {type(exc).__name__})",
                         "cause_hint": "unknown", "why": "cause check failed", "gap_s": None}
        if cause:
            rec["restart"] = {"previous": prev.get("boot_id"), "previous_last_seen": prev.get("last_seen"),
                              "cause_hint": cause["cause_hint"], "why": cause["why"], "gap_s": cause["gap_s"]}
        elif _d(kept.get("restart")):
            rec["restart"] = kept["restart"]
        _write_atomic(path, rec)
    finally:
        os.close(fd)
    if same:
        a, b = _d(prev.get("last")).get("oom_kill"), _d(rec.get("last")).get("oom_kill")
        if isinstance(a, int) and isinstance(b, int) and b > a:
            last = rec["last"]  # the largest process now: the one the kernel killed may be gone
            top_mb, avail = last.get("top_mb"), last.get("mem_available_mb")
            _event(f"MEM oom_kill {a}->{b} top={last.get('top') or 'unknown'}:{'?' if top_mb is None else top_mb} "
                   f"mem_avail_mb={'unknown' if avail is None else avail}")
        return None
    note = " (same kernel boot; PID 1 started again)" if prev.get("boot_id") == boot else ""
    _event(f"BOOT boot_id={boot} btime={_iso(btime)} up_since={_iso(up)} "
           f"uptime={int(now - up) if up else 'unknown'}s previous={prev.get('boot_id') or 'none'} "
           f"previous_last_seen={prev.get('last_seen') or 'none'} by={by or _by()} {cause['fields']}{note}")
    return {"at": _iso(up), "boot_id": boot, "previous": prev.get("boot_id"),
            "previous_last_seen": prev.get("last_seen"), "first": not prev.get("boot_id"),
            "cause_hint": cause["cause_hint"], "why": cause["why"], "gap_s": cause["gap_s"]}


def supervise_line(res):
    """The one line a pass prints; hourly_health.py, regime_supervise.sh and box_report.py read it."""
    line = (f"supervise: checked {len(res['checked'])}, dead {res['dead']}, started {res['started']}, "
            f"skipped disabled {res['disabled']}")
    if res["elsewhere"]:
        line += f", started by another process {res['elsewhere']}"
    if res["failed"]:
        line += f", still not running {res['failed']}"
    # both only when non-empty, after the old fields, so the parsers of the old line read this one the same way
    repaired, blocked = res.get("repaired") or {}, res.get("blocked") or {}
    if repaired:
        moves = "; ".join(f"{n} {old or 'none'} -> {new}" for n, (old, new) in repaired.items())
        line += f", pidfile repaired {list(repaired)} ({moves})"
    if blocked:
        line += f", blocked {list(blocked)} ({'; '.join(blocked.values())}; not started, not killed)"
    boot = res.get("boot")
    if boot and not boot.get("first"):
        # the reason in the same parentheses, so the post alone tells an update from a crash; no brackets in it, which
        # the dead-list parsers of regime_supervise.sh and hourly_health.py would read as a list
        why = f"; {boot['why']}" if boot.get("why") else ""
        line += (f"; box restarted at {boot['at']} (previous boot last seen {boot.get('previous_last_seen') or 'unknown'}"
                 f"{why})")
    if res.get("boot_error"):
        line += f"; boot check failed: {res['boot_error']}"
    return line


def supervise_pass(by=None, skip=()):
    """One pass, shared by `procmgr supervise` (hourly, every 5 minutes, recover) and the supervisor daemon: check for
    a box restart, list the enabled daemons that are not running before starting any, then start them.

    The dead list is the news: the supervisor daemon a pass starts runs its own first pass at once, and the two take
    turns down the registry, so the names one pass started were half of what was dead (2026-12-16 19:40: 'started'
    named 7 of 13). Each start holds the name's start lock, and only the pass that starts a daemon logs its DEAD line,
    so a death is recorded once. A pass that found something logs a SUPERVISE line; a routine one logs nothing.

    A daemon running under another pid than its pidfile's (pidfile_stale) gets its pidfile pointed at that process
    (repaired, a PIDFILE line). One whose lock is held by something else (orphan) is blocked: a start would exit at once
    on the held lock, so none is tried, and nothing is killed: the holder may be doing work (a child finishing a write)
    or be another program, and which to kill is the owner's call. The pass names it until the holder is gone."""
    by = by or _by()
    boot, boot_error = None, None
    try:
        boot = check_boot(by)
    except Exception as exc:  # noqa: BLE001 - a full disk: the record waits for a pass that can write it, the daemons do not
        boot_error = str(exc)[:200]
    r = _reg()
    names = [n for n in r if n not in skip]
    disabled = [n for n in names if is_disabled(n)]
    states = {n: _lock_state(n) for n in names if n not in disabled}
    dead = [n for n, (state, _) in states.items() if state == "free"]
    blocked = {n: _holder_note(n, h) for n, (state, h) in states.items() if state == "orphan"}
    repaired = {}
    for n, (state, _) in states.items():
        if state == "pidfile_stale":
            try:
                moved = _adopt(n, by)
            except OSError as exc:  # a full disk: the pidfile stays as it was, and the next pass tries again
                print(f"{n}: pidfile not repaired: {exc}")
                moved = None
            if moved:
                repaired[n] = moved
    started, elsewhere, failed = [], [], []
    for n in dead:
        try:
            code, what = _start(n, (r.get(n) or {}).get("cmd"), by=by, wait=0, dead=True)
        except Exception as exc:  # noqa: BLE001 - one daemon that cannot start must not keep the rest dead
            print(f"{n}: start failed: {type(exc).__name__}: {exc}")
            code, what = 1, "error"
        if what == "started":
            started.append(n)
            if code != 0:
                failed.append(n)
        elif what in ("running", "busy"):
            elsewhere.append(n)
        elif what == "blocked":  # its lock was taken by something else between the listing and the start
            blocked[n] = _holder_note(n, _lock_state(n)[1])
        else:
            failed.append(n)
    res = {"by": by, "checked": names, "dead": dead, "started": started, "elsewhere": elsewhere, "failed": failed,
           "disabled": disabled, "boot": boot, "boot_error": boot_error, "repaired": repaired, "blocked": blocked}
    res["line"] = supervise_line(res)
    if dead or repaired or (boot and not boot.get("first")):
        _event(f"SUPERVISE by={by} " + res["line"][len("supervise: "):])
    return res


def supervise():
    """`procmgr supervise`: one pass. Its record goes to ops/supervise_last.json. It used to go to
    ops/supervisor_heartbeat, the supervisor daemon's own, so every pass made a dead supervisor daemon look alive."""
    res = supervise_pass()
    line = res.pop("line")
    now = time.time()
    try:
        _write_atomic(os.path.join(OPS, "supervise_last.json"),
                      {"ts": _iso(now), "ts_epoch": int(now), "line": line, **res})
    except OSError as exc:
        line += f" (ops/supervise_last.json not written: {exc})"
    print(line)
    return 0


def main(argv):
    if len(argv) < 2:
        print(__doc__); return 2
    op = argv[1]
    if op in ("start", "register"):
        n = argv[2]; cmd = argv[argv.index("--") + 1:] if "--" in argv else None
        if op == "register":
            with _RegLock():
                r = _reg(); r[n] = {"cmd": cmd}; _save_reg(r)
            print(f"{n}: registered {cmd}"); return 0
        return start(n, cmd)
    if op == "stop":
        return stop(argv[2])
    if op == "restart":
        if is_disabled(argv[2]):
            print(f"{argv[2]}: disabled ({_disabled_reason(argv[2])}); not restarted"); return 3
        stop(argv[2]); return start(argv[2], None)
    if op == "status":
        status(argv[2:3] or None); return 0
    if op == "supervise":
        return supervise()
    if op == "disable" and len(argv) >= 3:
        return disable(argv[2], " ".join(argv[3:]))
    if op == "enable" and len(argv) >= 3:
        return enable(argv[2], " ".join(argv[3:]))
    print(__doc__); return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
