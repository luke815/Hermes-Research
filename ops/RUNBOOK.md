# Runbook

One page. When something is wrong, the answer is in here or in a script, not in an improvised command.

## The interpreter
The box's default python3 (/opt/hermes/.venv/bin/python3) has no pandas of its own. Every command runs through the
launcher, from the repo root: `sh scripts/py scripts/<name>.py [args]`. Never python3, never $(cat ops/python_path).
- scripts/py uses the interpreter named in ops/python_path while it imports pandas (2 or later) and numpy. When the
  file is missing, empty or names one that does not, it runs `scripts/recover.py --find-python` (stdlib only, any
  python3), which searches, verifies in a fresh process and rewrites the file. A wrong file costs one search.
- A candidate passes in a fresh shell's environment (tier 1, preferred) or with PYTHONUSERBASE=/opt/data/.local
  added (tier 2, what scripts/py sets; it names the value it added in HERMES_USERBASE_ADDED, so a search started
  under scripts/py still tests tier 1 without it). An interpreter that imports pandas only because PYTHONPATH
  happens to be set is never recorded. `HERMES_PY=/path` is tried first.
- An hourly run under an interpreter without pandas (an old prompt's $(cat ops/python_path)) still restarts dead
  daemons, then runs `recover.py --find-python` to rewrite ops/python_path, and says so on its line.
- ops/python_path is box state: gitignored, never committed. recover.py stops tracking it if a checkout still does
  (one commit holding only that removal); the file stays on disk.
- Exit 127 with a line starting "scripts/py:" means no interpreter on the box imports pandas: tell the owner.

## Something is down, stale or unclear
    sh scripts/py scripts/recover.py --check     # read only: repos behind, disk, keys present, registry, daemons, panel
    sh scripts/py scripts/recover.py             # repair: merge GitHub, restart, refresh, rebuild, push
Each step prints one OK or FAIL line; the last line is SUMMARY. Post those lines; do not paraphrase them.
Exit 0 means the panel is at most two days old, both repos pushed and no code arrived at the push. The record
results/<date>_recover.json names the run's interpreter, the jobs' interpreter and its tier, and how the run reached
pandas (PYTHONPATH set or not, PYTHONUSERBASE, HOME, user site), and is committed again with the push results once
both pushes succeed.

## What the steps fix, and what they cannot
- Daemons dead: procmgr supervise restarts everything in ops/daemons.json. A daemon whose Python code changed since
  it started is restarted onto the new code; the supervisor and the scheduler are restarted whenever HEAD moved. If
  the registry is empty or unreadable it is restored from ops/daemons.default.json, which procmgr writes beside every
  good save; commit it whenever it changes. Why they died is in ops/daemons.log: a BOOT line means the whole box
  restarted (every process killed at once; see "The box restarted" below for why), a DEAD line names each daemon a
  pass found not running (boot=previous: it died with the box), and START/STOP lines say who started or stopped what.
  `python3 scripts/box_report.py --only box` prints them with the box's uptime, memory and OOM counters.
- A daemon's pidfile and lock disagree: procmgr status prints lock (own, pidfile_stale, orphan, free, held) and
  holder_pid. pidfile_stale (the daemon runs under another pid, e.g. after two starts at once) is repaired by the next
  supervise pass, which logs "PIDFILE <name> <old> -> <new> by=<who>". orphan shows as "blocked [<name>] (<name> lock
  held by pid P '<command>', not its daemon; not started, not killed)": nothing restarts that daemon until the holder
  exits, and nothing kills the holder. Post the line with `python3 scripts/box_report.py --only daemons` and
  `ps -o pid,ppid,lstart,args -p P`; the owner decides whether P is stopped. Do not kill it by hand. "held by an
  unknown process" means no process this user can read has the lock file open: post the line; the owner finds it.
  A row with lock "held" (holder_note "lock held by a process procmgr cannot name") is counted as running by
  supervise and named apart from dead by recover's daemons step: post the status row. A daemon supervise adopted
  (PIDFILE) is stopped by its pid alone when its process group holds other processes (a copy started by hand from a
  shell): the STOP line ends "pid_only".
- Panel stale: the committed pullers fetch only the missing days. refresh_coinalyze.py paces itself against the
  vendor, waits for its own lock, and exits 75 with a SUMMARY line naming what is still behind; that is a FAIL line.
  A pull still stopped after its last retry is a FAIL line too, whatever its exit code; it never reads OK.
- Catch-up: hourly_health.py starts recover.py in the background when the panel is more than two days old or
  unreadable, when a required column (btc/eth price and funding, alt price and funding, oi_spread, btc_oi_share) is
  blank on its last day, or when ops/coinalyze_status.json has said "behind" for more than 30 minutes. At most every
  six hours, counted only from a start that worked; log ops/logs/recover.log; `sh scripts/py scripts/recover.py --last`
  prints how it ended. recover.py holds a lock, so two runs never overlap, and the scheduler skips its own pullers
  while one runs.
- WARN source_lag=col:date on the hourly line: that column is blank on the panel's last day and the date is its last
  value. It is a source that did not reach the panel's last day, not a failure: nothing is filled and heat does not
  use it. It is posted once when it changes. basis_btc and basis_eth come from laevitas_refresh.py (recover's
  laevitas step and the 05:35 slot), which extends them into data/raw/basis_<asset>_v.json. When its guard refuses
  the vendor's rows it writes nothing, prints a line naming the series and the reason, and exits 3: a laevitas FAIL
  that is not retried, because the same rows come back. Report that line to the owner; do not pull by hand. It never
  rewrites a saved day: a line '<stem>: kept the saved row on N overlap days the vendor now reports differently' is a
  vendor revision it did not take, and a 'restated' or 'filled' line names days it wrote that held another quantity
  or nothing. Both are history changes: post them to the owner. results/<date>_l10_refresh.json lists every day;
  recover commits it with its own record, and any earlier day's still uncommitted.
- GitHub behind or ahead: merged, never reset or forced. A conflict is aborted and reported, except on
  dashboard/data.json, where the box's freshly built copy wins.
- Code merged at the start: a running process keeps the code it started with. When the first sync (or a git
  repair at the git step) brings Python (scripts/*.py, regime_tester/*.py, recover.py itself included), it prints
  'relaunch: merged <old>..<new> with code changes to N files; re-launching recover.py on <new>' ('git repair
  moved' in place of 'merged' after a repair) and starts again on that code, once, holding its lock throughout,
  before the registry step. The new start line is 'recover all relaunched <time> with <python> on <new> (merged
  <old>..<new>)', its steps follow 'OK   relaunch', and the SUMMARY says relaunched=<old>..<new>. A FAIL relaunch
  line means the run went on with the old code: '... does not start' (the merged recover.py is broken: post the
  line to the owner) or '... does not take over a re-launched run' (an older recover.py, after a revert: run
  recover.py once more).
- Push rejected: the repo is merged with GitHub once and pushed again. If that merge brought Python, the line is
  'FAIL code_after_push N commits with code arrived during this run (<files>); daemons run <version>; run
  recover.py again', the SUMMARY says code_after_push=N and the exit is 1. Nothing was restarted onto that
  code: run `sh scripts/py scripts/recover.py` once more; it restarts the daemons onto it and rebuilds with it.
- It cannot fix: a missing key (GITHUB_TOKEN, COINALYZE_API_KEY, LAEVITAS_API_KEY in /opt/data/.env), a full disk,
  a vendor outage, or a box with no interpreter that imports pandas. The keys, disk and interpreter lines say which;
  tell the owner and stop.

## The box restarted
A BOOT line in ops/daemons.log, and "box restarted at <time> (previous boot last seen <time>; <reason>)" on the
regime-supervise post, mean every process on the box was killed at once (2026-12-16 19:00-19:40 UTC, 2026-12-17
08:26:20 UTC, and earlier). The box is a Fly.io Machine: PID 1 is Fly's init and the Hermes gateway its main process,
so the whole Machine restarts when the gateway exits or is OOM-killed, when its image or config is updated, when it
moves host, and when it is stopped and started. A boot resets dmesg and the kernel's counters, so every supervise pass
(each minute from the supervisor daemon, each 5 minutes from regime-supervise) keeps in ops/boot.json what the next
boot compares against, and the BOOT line adds:
- machine_version=<prev>-><now>: FLY_MACHINE_VERSION, which changes with every update of the Machine (image or config).
- image=<prev>-><now>: the image's version from /etc/hermes/image-provenance.json (else FLY_IMAGE_REF's digest or tag).
- region=<r> (<prev>-><now> if it changed) and net6pn=same|changed|unknown: net6pn is a hash of FLY_PRIVATE_IP, which
  changes when the Machine comes up on another host. The address itself is never written.
- pid1=<word>: the first word of PID 1's command line (/.fly/init on Fly).
- prev_mem_avail_mb, prev_swap_free_mb, prev_oom_kill, prev_psi_full_avg60 (the share of the last minute every task
  waited on memory), prev_top=<process>:<MB> (the largest by RSS), prev_procs, prev_last_seen: the memory snapshot
  the last pass of the previous boot left, at prev_last_seen. prev_oom_kill is the kernel's count over that whole boot,
  which may be days: a MEM line says when each kill happened.
- gap_s: seconds from that last pass to this boot's up_since: how long no pass ran, not how long the box was down. A
  few minutes is the restart itself; over 900 the line adds no_pass_for=<seconds>. Either the box was stopped
  (autostop, or by hand) or it hung first: memory thrashing, or a stall of both the supervisor daemon and the cron
  job, stops the passes too. The prev_ snapshot is then that old.
- cause_hint, from those comparisons only:
  - image_update: a new image was pushed to the Machine (the stable image was pushed 2026-12-16 13:29Z, v1.0.5, and
    23:04Z, v1.0.6; one restart followed each). Not a fault; the owner decides whether updates may restart the box.
  - config_update: same image, new machine version: the Machine's config was changed (fly machine update, a deploy, a
    memory or restart-policy change).
  - host_move: same image and version, but net6pn or the region changed: Fly moved the Machine to another host.
  - same_config: the machine version and net6pn were both compared and are the same: nothing about the Machine
    changed. It went down on its own or was stopped and started. Read the prev_ fields: prev_mem_avail_mb under about
    100, a MEM line shortly before prev_last_seen, or prev_psi_full_avg60 well above 0 point at memory; otherwise the
    gateway exited (box_report prints the last 6 of Hermes's agent.log and errors.log lines from the 10 minutes before
    up_since; a busy log is read back from up_since, 256 KB at most, and the line then says how much before it was not
    read) or the host failed. no_pass_for means a stop and start, or a hang before the death: with low prev_ memory or
    high PSI at that last pass, a hang is the likelier.
  - same_image: the image is the same, but the machine version or net6pn could not be compared (no Fly variable
    readable in one of the two boots). A config update or a host move looks the same as a crash here: the owner's
    event list below tells them apart. Read the prev_ fields as for same_config.
  - unknown: nothing to compare: the first record (prev_ values "none"), or a previous record from before 2026-12-17
    (prev_ values "unknown"), or neither the image nor the machine version readable in both boots.
- MEM oom_kill <a>-><b> top=<process>:<MB> mem_avail_mb=<n>: within one boot the kernel killed a process for memory
  between two passes; a DEAD line for a daemon usually follows. top is the largest process at that pass, which may not
  be the one killed.
- SIGNAL <name> sig=<SIG> pid=<pid>: a daemon got SIGTERM, SIGINT or SIGHUP and logged it at once. After a STOP line it
  is procmgr's own stop. SIGNAL lines just before a BOOT, with no STOP, mean something asked the daemons to stop as the
  box went down; none means they were killed outright, which an orderly stop that signals only the gateway does too.
What to post: `python3 scripts/box_report.py --only box` (platform, image, memory and OOM counters, ops/boot.json with
the last restart's cause, the lifecycle lines, Hermes's logs around up_since) and
`grep -E 'Z (BOOT|MEM|SIGNAL) ' ops/daemons.log | tail -20`. The box cannot see the platform's side; the owner checks:
- `fly machine status <machine id> -a <app> -d`: the event list around each BOOT's up_since: an exit event's exit_code,
  oom_killed and requested_stop, and update or launch events.
- `fly logs -a <app>`, or the app's logs in Grafana (fly-metrics.net), for "Out of memory" (the VM kernel's OOM killer)
  and "Main child exited" (Fly's init: the gateway ended, with its exit code) near those times.
- On Hermes Cloud, where Nous runs the Machine, ask Nous for the Machine's event log for those times.

## After a pull request is merged on GitHub
Nothing by hand: the research job's step 1 sees the box is behind and runs recover.py, which merges and restarts the
long-running daemons that are on old code. To do it at once: `sh scripts/py scripts/recover.py`.

## Never
- Pull data by hand (MCP or curl) to patch a failed puller. Report the puller's FAIL line instead.
- Write outside /opt/data. Never /tmp.
- Print a key, a claim secret or a token, or paste one into chat. Tokens go to git through its environment
  (scripts/push.py), never in a URL or on a command line.
- Reset, force-push or delete a branch on either repo.
- Write a note script. A note is one line in research/log.md.
- Hand-write ops/python_path or any file under ops/manifests. scripts/py and recover.py --find-python write the
  first; data_guard.py writes the second.

## Disk
The disk filled on 2026-11-29 and took the daemons and the registry with it. recover.py prints usage and the largest
directories; FAIL at 80 percent. Pruning is the owner's decision: post the list, do not delete.

## The scheduled jobs
Two kinds, in ops/cron/:
- No-agent jobs (no model, no tokens; since 2026-12-16): regime-hourly (every hour at :40), regime-daily-refresh
  (06:35 UTC), regime-inbox (every 3 minutes, see "The GitHub inbox") and regime-supervise (every 5 minutes, since
  2026-12-17: restarts dead daemons within five minutes of a box restart, and posts only when one was dead or the box
  restarted, the same dead list at most once in six hours). Each runs a committed script in ops/cron/scripts/ through a
  stub that scripts/install_cron_scripts.sh writes into Hermes's scripts folder, so a merged change takes effect with
  the next pull. They keep the box supervised and refreshed while the model's credit is out (2026-12-15: a day of jobs
  was lost that way).
- Model jobs: regime-research (08:00 and 20:00 UTC, not paused), regime-daily-digest, and regime-inbox-ask, which a gate
  script keeps asleep until a question was merged. Their prompts are installed verbatim. An installed prompt that still
  says $(cat ops/python_path) is an old one.
The hourly job posts only what hourly_health.py marks POST, so a quiet channel means nothing changed.

## The GitHub inbox
Since 2026-12-17 an instruction can come as a file: the owner merges a pull request that adds inbox/<id>.md, the job
regime-inbox picks it up within about 3 minutes, and the answer is outbox/<id>.md on GitHub with one line in Telegram.
Format and allowed commands: inbox/README.md. Jobs and their lines: ops/cron/regime-inbox.md.
    sh scripts/py scripts/inbox_run.py --status    # read only: every item this box took, and how it ended
- Never write, edit or push a file in inbox/ or outbox/ on the box. An item that did not come by a pull request merged on
  GitHub is refused, and an answer goes out only through scripts/outbox_write.py.
- "refused: it came to main in <commit>, which is not a pull request merged on GitHub": the reason follows. A squash or
  rebase merge reads like that too: open the item again with a new id and use "Create a merge commit".
- "refused: ... signed with key <id>, which is not GitHub's key on file": GitHub changed its signing key. Nothing on the
  box is wrong; the key in scripts/github_signature.py is replaced by a pull request.
- "interrupted": the box restarted or the process was killed. Nothing is repeated. outbox/<id>.md names the command that
  was cut off; check what it left behind, then the owner side opens a new item.
- "the answer is not on GitHub yet": the job ended and its answer is safe in ops/inbox_state/<id>/final.md. Each pass
  tries again. If it lasts, recover.py's push step says why GitHub refuses.
- "not started yet, its claim cannot be put on GitHub": nothing starts before outbox/<id>.md with 'status: running' is on
  main. A recover at work or a GitHub that refuses the push delays the item; each pass tries again until it expires.
- "its file was changed after the item was taken": ids are used once. The answer on GitHub is the one to the first version.
- An outbox/<id>.md edited or committed on the box would stop every merge of main. recover.py and the inbox put it back to
  GitHub's copy first and keep what it said in ops/inbox_state/strays/; the sync:research line names it.
- ops/inbox_state/ is the record of what was taken. Do not delete from it. An item whose record is gone is still not run
  twice, because its claim was on main before it started, but one that was cut off then cannot say how far it got.
- ops/logs/inbox.log has the workers' errors. recover.lock is held for a few seconds around each fetch and push, 40 seconds
  at most when GitHub hangs, with ops/locks/inbox_git.lock beside it; recover.py and the scheduler wait that out.
What git proves about an item, and what it does not:
- Proven: GitHub itself made the merge that brought the file. Every commit GitHub makes carries its signature, checked
  against the key in the repository; the name "GitHub <noreply@github.com>" alone proves nothing, since any git can write
  it, and is not trusted. Also proven: the merge has two parents, the file came to main once and is unchanged, and the
  pull request it names exists and is what it brought (refs/pull/<n>/head, which GitHub keeps and nobody can push to).
- Not proven: who pressed the button. GitHub signs a merge asked for through its API in the same way. Whoever holds a
  token that may open and merge pull requests here can approve an item, and the box holds a token (GITHUB_TOKEN; what it
  may do is only visible on GitHub). The checks stop a model from writing itself an instruction by a push, by mistake or
  under a forged name. They do not stop one that sets out to use the token against GitHub's API, or that edits these
  scripts in the box's checkout. The box can also push to a branch, so a merge approves what the pull request holds at
  that moment: look at its files before merging.
- The owner can narrow the first by giving the box a fine-grained token for these two repositories with Contents read and
  write and no Pull requests permission: it then cannot open a pull request of its own. That does not close it. By GitHub's
  documentation (not tried), Contents write is enough to push a file to the branch of a pull request that is open, and to
  merge that branch through the API with the words of a pull-request merge, which GitHub signs like the owner's click.
  So keep no pull request open longer than needed.
- The list of commands limits what a merged file can do. It is no fence around the model, which has a shell of its own.

## The model's credit runs out
The no-agent jobs go on: daemons are restarted within five minutes and the data refreshes daily. Research and the digest
stop until the credit returns or the owner pins those jobs to another provider (`hermes cron edit <id> --provider
<name> --model <model>`); that is the owner's decision.

## data/panel_xs holes
The scheduler runs scripts/refill_panel_xs.py every hour at :25 for at most 7 minutes. It asks only for interior holes,
remembers a run the vendor had no bar for (ops/refill_panel_xs_nobar.json, 14 days) and is idle once filled. It waits
(exit 75, a WAITING line) until ops/panel_append_state.json says yesterday is done, since the panel_append daemon
rewrites the same files with no lock between them.
