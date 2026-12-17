"""daemon_base.run_loop: every daemon on this box runs through this.

    from daemon_base import run_loop
    def cycle(ctx):            # do one unit of work and return a dict for the heartbeat
        ...
        return {"calls": 5, "pushed": True, "as_of": "..."}
    if __name__ == "__main__":
        run_loop("live", interval_sec=300, cycle=cycle, align=True, offset_sec=20)

Guarantees:
  - Single instance: an exclusive flock on ops/locks/NAME.lock; a second copy exits at once with a message. A child
    the daemon forks without exec closes its copy of the lock's fd, so the lock never outlives the daemon.
  - Heartbeat ops/NAME_heartbeat is JSON with ts, ts_epoch, phase (starting|working|idle|error),
    cycles, last_error, version (git short hash at start), and whatever the cycle returned.
  - The first cycle runs immediately. Sleep comes after work, never before.
  - With align=True the loop wakes at the next multiple of interval_sec after the epoch, plus offset_sec,
    so a 5-minute daemon fires at :00:20, :05:20, ... regardless of how long the last cycle took.
    Sleep is capped at interval_sec, so a clock jump or a long cycle cannot stall the loop.
  - An exception inside a cycle is logged with a traceback, written to the heartbeat as last_error,
    and the loop continues. SystemExit counts as one: key() in six daemons raises it when /opt/data/.env lacks the
    key, and it used to end the daemon. Nothing inside a cycle can kill the daemon except a signal.
  - Per-cycle budget: if a cycle runs longer than max_cycle_sec it is reported in the heartbeat
    (phase stays "working" with a started_at), so a hung pull is visible from the outside.
  - SIGTERM, SIGINT and SIGHUP end the loop after the current cycle; the heartbeat records phase "stopped". Each
    signal is also logged at once to ops/daemons.log as "SIGNAL NAME sig=SIGTERM pid=P", flushed to disk: the DEAD line
    a later supervise pass writes says exit=signal N only if the loop got to its end, and when the whole box goes down
    the daemon is killed before that. A STOP line from procmgr comes with one. SIGNAL lines just before a BOOT, with no
    STOP, say something asked the daemons to stop as the box went down; none says they were killed outright. That is a
    clue, not a verdict: an orderly stop that signals only the platform's main process leaves none either.
  - The way out is always logged, as "NAME: exiting (<reason>) after N cycles", with the reason in the heartbeat
    (exit_reason); a fatal error in the interpreter itself dumps its traceback to the log (faulthandler). A daemon
    whose log just stops, with no such line, was killed by SIGKILL: stop's last resort, or the whole box going down.
"""
import faulthandler, fcntl, json, os, signal, subprocess, sys, time, traceback

_STOP = False


def _head():
    try:
        return subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], text=True).strip()
    except Exception:
        return "unknown"


def _write_hb(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f)
    os.replace(tmp, path)


def _log(msg):
    sys.stdout.write(time.strftime("%Y-%m-%dT%H:%M:%SZ ", time.gmtime()) + msg + "\n")
    sys.stdout.flush()


def _close_lock_copy(fd, ident):
    """In a child made by fork() without exec: close its copy of the lock's fd, if fd still names the lock file."""
    try:
        st = os.fstat(fd)
        if (st.st_dev, st.st_ino) == ident:
            os.close(fd)
    except OSError:
        pass


def _signal_line(name, signum):
    """'SIGNAL NAME sig=SIGTERM pid=P' in ops/daemons.log (procmgr's lifecycle log, same stamp), synced, so it
    survives a box that powers off a moment later. Best effort: a full disk must not stop the daemon stopping."""
    try:
        sig = signal.Signals(signum).name
    except ValueError:
        sig = str(signum)
    try:
        os.makedirs("ops", exist_ok=True)
        with open("ops/daemons.log", "a") as f:
            f.write(time.strftime("%Y-%m-%dT%H:%M:%SZ ", time.gmtime()) + f"SIGNAL {name} sig={sig} pid={os.getpid()}\n")
            f.flush()
            os.fsync(f.fileno())
    except OSError:
        pass


def run_loop(name, interval_sec, cycle, align=True, offset_sec=0, max_cycle_sec=None):
    global _STOP
    try:
        faulthandler.enable(sys.stderr)  # stderr is ops/logs/NAME.log under procmgr
    except (AttributeError, OSError, ValueError, RuntimeError):  # a stderr with no file behind it: nothing to dump to
        pass
    os.makedirs("ops/locks", exist_ok=True)
    if os.path.exists(f"ops/disabled/{name}"):
        _log(f"{name}: disabled by procmgr (ops/disabled/{name}), exiting")
        sys.exit(3)
    lock_fd = os.open(f"ops/locks/{name}.lock", os.O_RDWR | os.O_CREAT)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        _log(f"{name}: another instance holds the lock, exiting")
        sys.exit(0)
    # the lock file carries the pid, so procmgr can see a copy it did not start
    os.ftruncate(lock_fd, 0)
    os.write(lock_fd, str(os.getpid()).encode())
    # The fd is not inherited across exec, but fork() without exec copies it, and an flock belongs to the open file,
    # not to a process: a child that outlived this daemon would keep NAME's lock, and supervise would take NAME as
    # running while nothing runs it (procmgr reports that as lock 'orphan'). Each forked child drops its copy at once.
    # It closes the copy, never LOCK_UN, which would unlock this process too.
    st = os.fstat(lock_fd)
    os.register_at_fork(after_in_child=lambda: _close_lock_copy(lock_fd, (st.st_dev, st.st_ino)))
    hb_path = f"ops/{name}_heartbeat"
    version = _head()
    max_cycle_sec = max_cycle_sec or interval_sec

    stop_signal = []

    def on_sig(signum, frame):
        global _STOP
        _STOP = True
        if signum not in stop_signal:  # once per kind: a second SIGTERM while finishing the cycle is not news
            _signal_line(name, signum)
        stop_signal.append(signum)
        _log(f"{name}: signal {signum}, stopping after this cycle")
    signal.signal(signal.SIGTERM, on_sig)
    signal.signal(signal.SIGINT, on_sig)
    signal.signal(signal.SIGHUP, on_sig)  # its default is a silent death

    state = {"name": name, "phase": "starting", "cycles": 0, "last_error": None, "version": version,
             "interval_sec": interval_sec, "pid": os.getpid(), "status_line": None}

    def hb(**extra):
        now = time.time()
        state.update(extra)
        state["ts"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
        state["ts_epoch"] = int(now)
        _write_hb(hb_path, state)

    hb()
    _log(f"{name}: started pid {os.getpid()} version {version} interval {interval_sec}s")
    ctx = {"name": name, "version": version}
    reason = "unknown"
    try:
        while not _STOP:
            started = time.time()
            hb(phase="working", started_at=int(started))
            try:
                result = cycle(ctx) or {}
                state["cycles"] += 1
                state["last_error"] = None
                # status_line is already a state key, so the old filter dropped it and
                # a working daemon looked stuck. The cycle's value is the one to keep.
                keep = {k: v for k, v in result.items()
                        if k not in state or k in ("as_of", "calls", "pushed", "status_line")}
                hb(phase="idle", cycle_sec=round(time.time() - started, 1), **keep)
                _log(f"{name}: cycle {state['cycles']} ok in {time.time() - started:.1f}s {json.dumps(result)[:300]}")
            except (Exception, SystemExit) as e:  # a SystemExit from key() is a failed cycle, not the end
                err = f"{type(e).__name__}: {e}"
                _log(f"{name}: cycle error {err}\n" + traceback.format_exc())
                hb(phase="error", last_error=err[:300], cycle_sec=round(time.time() - started, 1))
            if time.time() - started > max_cycle_sec:
                _log(f"{name}: cycle took {time.time() - started:.0f}s, over the {max_cycle_sec}s budget")
            if _STOP:
                break
            now = time.time()
            if align:
                nxt = (int(now) // interval_sec + 1) * interval_sec + offset_sec
                sleep_for = max(1, min(interval_sec, nxt - now))
            else:
                sleep_for = max(1, min(interval_sec, interval_sec - (now - started)))
            # sleep in short slices so SIGTERM is honoured promptly
            end = time.time() + sleep_for
            while not _STOP and time.time() < end:
                time.sleep(min(5, max(0.1, end - time.time())))
        reason = f"signal {stop_signal[0]}" if stop_signal else "stop requested"
    except BaseException as e:  # outside a cycle: a heartbeat write on a full disk, a KeyboardInterrupt
        reason = f"{type(e).__name__}: {e}"[:300]
        raise
    finally:
        try:
            hb(phase="stopped", exit_reason=reason)
        except Exception:  # noqa: BLE001 - the log line below still says why
            pass
        _log(f"{name}: exiting ({reason}) after {state['cycles']} cycles")
