"""The supervisor is itself a daemon: every 60 seconds, start whatever registered daemon is not alive.
Start it once with:  python3 scripts/procmgr.py start supervisor -- python3 scripts/supervisor.py

Each cycle is procmgr's supervise pass, the same one `procmgr supervise` runs: a box restart is logged as BOOT, the
daemons that are not running are listed (dead) before any is started, and each one this cycle starts gets a DEAD and a
START line in ops/daemons.log. The cycle line in ops/logs/supervisor.log carries dead, started and the restart with its
cause_hint. Its passes, one a minute, also keep ops/boot.json's memory snapshot at most a minute old.
"""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__)))
from daemon_base import run_loop
import procmgr


def cycle(ctx):
    res = procmgr.supervise_pass(by="supervisor", skip=("supervisor",))
    # run_loop cuts the logged line at 300 characters: the short keys first, and started before dead, which repeats it
    out = {"checked": len(res["checked"])}
    boot = res["boot"]
    if boot and not boot.get("first"):
        out["box_restarted_at"] = boot["at"]
        # image_update, config_update, host_move, same_config, same_image or unknown (procmgr.boot_cause)
        if boot.get("cause_hint"):
            out["cause_hint"] = boot["cause_hint"]
    out.update(started=res["started"], dead=res["dead"])
    if res["elsewhere"]:
        out["started_by_another_process"] = res["elsewhere"]
    if res["failed"]:
        out["still_not_running"] = res["failed"]
    if res.get("repaired"):  # pidfile pointed at the daemon that held the lock under another pid
        out["pidfile_repaired"] = list(res["repaired"])
    if res.get("blocked"):  # lock held by a process that is not the daemon: not started, not killed
        out["blocked"] = list(res["blocked"])
    if res.get("boot_error"):
        out["boot_check_failed"] = res["boot_error"]
    return out


if __name__ == "__main__":
    run_loop("supervisor", interval_sec=60, cycle=cycle, align=False)
