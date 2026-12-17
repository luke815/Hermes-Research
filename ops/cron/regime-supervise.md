# regime-supervise (Hermes no-agent cron job: no model, no tokens; every 5 minutes)

Added 2026-12-17. The daemons die together when the whole box restarts: every process is killed at once and pids
start again from low numbers (all 13 at 2026-12-16 19:40, very likely again at 12-17 08:40). Until now only the
hourly job at :40 restarted them, so they stayed dead for up to an hour, and for a day when the model's credit was
out. This job runs procmgr's supervise pass every five minutes without the model, so the daemons are back within
five minutes of the box coming up. It does not replace regime-hourly, which also checks the panel.

Install (once, from /opt/data/workspace/regime-tester; check `hermes cron create --help` lists --no-agent and
--script first, and stop and post the help text if it does not):

    sh scripts/install_cron_scripts.sh
    hermes cron create "*/5 * * * *" --no-agent --script regime_supervise.sh --name regime-supervise-script --deliver <the delivery target the regime-hourly-script job uses, from hermes cron list>
    hermes cron run <the new job's id>        # once: it posts nothing when every daemon is running

What it does: ops/cron/scripts/regime_supervise.sh runs `PROCMGR_BY=cron-supervise sh scripts/py scripts/procmgr.py
supervise` and prints procmgr's one line, `supervise: checked N, dead [...], started [...], skipped disabled [...]`,
only when a daemon was dead or the box restarted (the line then ends with "; box restarted at <time> (previous boot
last seen <time>; <reason>)", the reason being, for example, "image 1.0.5 -> 1.0.6" or "same image and machine
version, prev mem avail 212 MB": ops/RUNBOOK.md, "The box restarted", says how to read it). Since 2026-12-17 (evening) the line can also carry ", pidfile repaired [...] (<name> <old pid>
-> <new pid>)" (a daemon that ran under another pid than its pidfile's, now pointed at) and ", blocked [...] (<name>
lock held by pid P '<command>', not its daemon; not started, not killed)"; each appears only when non-empty, and a
line with either is posted. A routine pass prints nothing, and Hermes posts nothing for an empty stdout. A run
without that line prints "regime_supervise crashed: <last line>" ("no output, exit <code>" when it printed nothing).
It always exits 0.

The same news is posted at most once every six hours. ops/supervise_last_post (box-local, gitignored) holds when the
last post went out and what it named: the dead list and what would not start, or the crash line. So a daemon that
dies at every start is posted four times a day, not at every pass (288 times a day), and the same daemon dying again
within six hours is in ops/daemons.log but not posted again. A box restart is always posted; procmgr reports each one
once, by the first pass that can record it in ops/boot.json.

Where the record is: ops/daemons.log has a BOOT line for each box restart (boot_id, when it came up, the previous boot
and when a pass last saw it, what changed since: machine version, image, region, host, and the previous boot's last
memory snapshot, and a cause_hint), a MEM line when the kernel's OOM kill count rose, a SIGNAL line when a daemon got
SIGTERM, SIGINT or SIGHUP, a DEAD line for each daemon a pass found not running (its pid, last heartbeat and phase,
and boot=previous when it died with the box or its container), a START line for each start and a SUPERVISE line
for each pass that found something; each line names who ran it (by=cron-supervise, hourly, supervisor, recover.py).
ops/boot.json holds the boot last seen with the platform, image and memory facts the next boot compares, and
ops/supervise_last.json the last pass. `python3 scripts/box_report.py
--only box` prints them with the box's uptime, memory and OOM counters.
