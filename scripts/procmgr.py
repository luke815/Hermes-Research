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
  - status reports the git hash the process started from (ops/pids/NAME.version) next to HEAD, so a
    daemon running stale code is visible.
  - A pid is checked against ops/pids/NAME.id (the boot it started in, PID 1's start, and its own start time). After
    a box restart pids start again from low numbers, so an old pidfile can name an unrelated process: that one is
    not running, and stop never signals it. A pidfile without an identity file is checked as before.
  - One start at a time per name: ops/locks/NAME.start is held from the is_running check to the new pidfile, so the
    hourly pass, the 5-minute pass and the supervisor daemon never start the same daemon twice.
  - ops/daemons.log records START, STOP, DEAD (found not running by a supervise pass), BOOT (the box restarted
    since the last pass; ops/boot.json holds the boot last seen) and SUPERVISE (a pass that found something).
    supervise writes its own record to ops/supervise_last.json; ops/supervisor_heartbeat is the supervisor
    daemon's alone.
"""
import fcntl, json, os, select, signal, subprocess, sys, time

ROOT = os.getcwd()
OPS = os.path.join(ROOT, "ops")
REG = os.path.join(OPS, "daemons.json")
DLOG = os.path.join(OPS, "daemons.log")
PROC = "/proc"  # Linux only; without it (macOS) the boot and identity checks are skipped. Tests point it elsewhere.
STARTING = 4  # start's exit code when another process holds NAME's start lock


def _dirs():
    for sub in ("pids", "locks", "logs", "disabled"):
        os.makedirs(os.path.join(OPS, sub), exist_ok=True)


def _dlog(line):
    _dirs()
    with open(DLOG, "a") as f:
        f.write(time.strftime("%Y-%m-%dT%H:%M:%SZ ", time.gmtime()) + line + "\n")


def _event(line):
    """A lifecycle line (START, STOP, DEAD, BOOT, SUPERVISE) in ops/daemons.log. Best effort: a full disk must not end
    a supervise pass half way, with the daemons after this one still dead."""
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


def _same_cmd(a, b):
    """Two commands are the same daemon if they run the same script file."""
    def key(cmd):
        for part in cmd or []:
            if str(part).endswith(".py"):
                return os.path.realpath(os.path.join(ROOT, part))
        return tuple(cmd or [])
    return bool(a) and bool(b) and key(a) == key(b)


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
    if _alive(_pid(n)):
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
def _write_pid(n, pid):
    """The pidfile and identity file of a process start() made. The old identity goes first, so a crash in between
    leaves a pidfile with no identity (checked as before) rather than one with another process's."""
    try:
        os.remove(_idfile(n))
    except OSError:
        pass
    with open(_pidfile(n), "w") as f:
        f.write(str(pid))
    # pid1_start: a container restarted on the same kernel keeps the boot_id but starts PID 1 again
    ident = {"pid": pid, "boot_id": _boot_id(), "start": _start_ticks(pid), "pid1_start": _start_ticks(1)}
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


def is_running(n):
    return _alive_as(n, _pid(n)) or _lock_held(n)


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
    process meanwhile), busy (another process holds the start lock), disabled or nocmd. dead=True (a supervise pass)
    logs the DEAD line first, only when this call is the one that starts it."""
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
        if is_running(n):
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


def stop(n, timeout=20, by=None):
    pid = _pid(n)
    if not _alive(pid):
        print(f"{n}: not running"); return 0
    if not _same_process(n, pid):
        print(f"{n}: not running; pid {pid} in its pidfile now belongs to another process (another boot, or the pid "
              f"was reused), not signalled"); return 0
    _event(f"STOP {n} pid={pid} by={by or _by()}")
    try:
        os.killpg(os.getpgid(pid), signal.SIGTERM)
    except Exception:
        os.kill(pid, signal.SIGTERM)
    t0 = time.time()
    while _alive(pid) and time.time() - t0 < timeout:
        time.sleep(0.5)
    if _alive(pid):
        try:
            os.killpg(os.getpgid(pid), signal.SIGKILL)
        except Exception:
            os.kill(pid, signal.SIGKILL)
        time.sleep(0.5)
    print(f"{n}: stopped (pid {pid}, {'killed' if time.time() - t0 >= timeout else 'terminated'})")
    return 0


def status(names=None):
    r = _reg()
    names = names or sorted(r.keys())
    head = _head()
    out = []
    for n in names:
        pid = _pid(n); alive = _alive_as(n, pid)
        up = None
        if alive:
            try:
                up = int(time.time() - os.stat(os.path.join(PROC, str(pid))).st_ctime)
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
               "version": ver, "head": head, "stale_code": alive and ver not in ("?", head),
               "disabled": is_disabled(n)}
        out.append(row)
        print(json.dumps(row))
    return out


# ---------------------------------------------------------------- box restarts and the supervise pass
def check_boot(by=None):
    """Has the box restarted since the last pass? Compares this boot (boot_id, and PID 1's start, which changes when
    only a container restarts) with ops/boot.json, writes the current one there with last_seen, and logs one BOOT
    line per new boot, whichever pass sees it first. Returns None when nothing changed or there is no /proc (macOS),
    else {at: when the box came up, boot_id, previous: the earlier boot_id (None at the first record, first=True),
    previous_last_seen: the last pass that saw the earlier boot}.

    A restart counts as seen only once ops/boot.json says so. When it cannot be written (a full disk) this raises
    OSError and logs nothing, so the first pass that can write it reports the restart, once; before, every pass
    until then found the same restart again and the 5-minute job posted it each time."""
    boot = _boot_id()
    if not boot:
        return None
    btime, pid1 = _btime(), _start_ticks(1)
    up = _since_boot(pid1) or btime  # when the box came up: PID 1's start, else the kernel's boot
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
        _write_atomic(path, rec)
    finally:
        os.close(fd)
    if same:
        return None
    note = " (same kernel boot; PID 1 started again)" if prev.get("boot_id") == boot else ""
    _event(f"BOOT boot_id={boot} btime={_iso(btime)} up_since={_iso(up)} "
           f"uptime={int(now - up) if up else 'unknown'}s previous={prev.get('boot_id') or 'none'} "
           f"previous_last_seen={prev.get('last_seen') or 'none'} by={by or _by()}{note}")
    return {"at": _iso(up), "boot_id": boot, "previous": prev.get("boot_id"),
            "previous_last_seen": prev.get("last_seen"), "first": not prev.get("boot_id")}


def supervise_line(res):
    """The one line a pass prints; hourly_health.py, regime_supervise.sh and box_report.py read it."""
    line = (f"supervise: checked {len(res['checked'])}, dead {res['dead']}, started {res['started']}, "
            f"skipped disabled {res['disabled']}")
    if res["elsewhere"]:
        line += f", started by another process {res['elsewhere']}"
    if res["failed"]:
        line += f", still not running {res['failed']}"
    boot = res.get("boot")
    if boot and not boot.get("first"):
        line += f"; box restarted at {boot['at']} (previous boot last seen {boot.get('previous_last_seen') or 'unknown'})"
    if res.get("boot_error"):
        line += f"; boot check failed: {res['boot_error']}"
    return line


def supervise_pass(by=None, skip=()):
    """One pass, shared by `procmgr supervise` (hourly, every 5 minutes, recover) and the supervisor daemon: check for
    a box restart, list the enabled daemons that are not running before starting any, then start them.

    The dead list is the news: the supervisor daemon a pass starts runs its own first pass at once, and the two take
    turns down the registry, so the names one pass started were half of what was dead (2026-12-16 19:40: 'started'
    named 7 of 13). Each start holds the name's start lock, and only the pass that starts a daemon logs its DEAD line,
    so a death is recorded once. A pass that found something logs a SUPERVISE line; a routine one logs nothing."""
    by = by or _by()
    boot, boot_error = None, None
    try:
        boot = check_boot(by)
    except OSError as exc:  # a full disk: the record waits for a pass that can write it, the daemons do not
        boot_error = str(exc)[:200]
    r = _reg()
    names = [n for n in r if n not in skip]
    disabled = [n for n in names if is_disabled(n)]
    dead = [n for n in names if n not in disabled and not is_running(n)]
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
        else:
            failed.append(n)
    res = {"by": by, "checked": names, "dead": dead, "started": started, "elsewhere": elsewhere, "failed": failed,
           "disabled": disabled, "boot": boot, "boot_error": boot_error}
    res["line"] = supervise_line(res)
    if dead or (boot and not boot.get("first")):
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
