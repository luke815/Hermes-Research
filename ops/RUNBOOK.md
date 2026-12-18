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
- Daemons dead: procmgr supervise restarts everything in ops/daemons.json. A daemon, the supervisor and the scheduler
  included, is restarted onto the new code when Python (scripts/*.py, regime_tester/*.py) changed since it started:
  stale_code in procmgr status, STALE in box_report. The box's own commits of results move HEAD several times a day
  and restart nothing (until 2026-12-17 they restarted those two on every run), so a version that differs from head
  with stale_code false is the normal state. A version git cannot read counts as changed. If the registry is empty or
  unreadable it is restored from ops/daemons.default.json, which procmgr writes beside every good save; commit it
  whenever it changes. Why they died is in ops/daemons.log: a BOOT line means the whole box restarted (every process
  killed at once; see "The box restarted" below for why), a DEAD line names each daemon a pass found not running
  (boot=previous: it died with the box), and START/STOP lines say who started or stopped what.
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
  laevitas step and the 05:37 slot), which extends them into data/raw/basis_<asset>_v.json. When its guard refuses
  the vendor's rows it writes nothing, prints a line naming the series and the reason, and exits 3: a laevitas FAIL
  that is not retried, because the same rows come back. Report that line to the owner; do not pull by hand. It never
  rewrites a saved day: a line '<stem>: kept the saved row on N overlap days the vendor now reports differently' is a
  vendor revision it did not take, and a 'restated' or 'filled' line names days it wrote that held another quantity
  or nothing. Both are history changes: post them to the owner. results/<date>_l10_refresh.json lists every day;
  recover commits it with its own record, and any earlier day's still uncommitted.
- Macro (FRED and DefiLlama): the macro step's line gives every series' last print and its age in business days, 'age:
  DGS10 2bd (12-15), WALCL 6bd (12-09, weekly), ...'. OK with exit 2 and failed=<names>: those downloads failed, their
  last good files are recent and in use. FAIL with exit 3 and stale=<names>: no print for more than 5 business days (6
  for the two weekly series, WALCL and DTWEXBGS), whether FRED stopped answering or stopped printing; post the line.
  Each series is tried up to four times inside 300 s, so a rerun by hand adds little. FRED answers only an agent name
  it knows: the one in macro_pull.py starts with Python's own, and a name of ours alone is left hanging until it times
  out (2026-12-12 to 12-17, all seven series). 'the reply has N values, the saved file M; kept the file' (or 'the
  reply ends <date>') is a download that held less than the file it would replace. Once is a bad reply. Every day, FRED
  has shortened the series: ask the owner before moving data/macro/<ID>.csv aside, which makes the next run take it.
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
  (06:35 UTC) and regime-supervise (every 5 minutes, since 2026-12-17: restarts dead daemons within five minutes of
  a box restart, and posts only when one was dead or the box restarted, the same dead list at most once in six
  hours), regime-alerts (every 15 minutes, since 2026-12-17: see "Intraday alerts" below) and regime-inbox (every 3
  minutes, since 2026-12-17: see "The GitHub inbox" below). Each runs a committed
  script in ops/cron/scripts/ through a stub that scripts/install_cron_scripts.sh
  writes into Hermes's scripts folder, so a merged change takes effect with the next pull. They keep the box
  supervised and refreshed while the model's credit is out (2026-12-15: a day of jobs was lost that way).
- Model jobs: regime-research (08:00 and 20:00 UTC, not paused), regime-daily-digest, and regime-inbox-ask, which a gate
  script keeps asleep until a question was merged. Their prompts are installed
  verbatim. An installed prompt that still says $(cat ops/python_path) is an old one. The digest's record,
  results/<date>_regime-daily-digest.json, goes to GitHub with the next recover run, at the latest the next day's
  06:35 refresh. Once that day's recover record is there and the day before's digest is not, the digest did not run
  its script, unless the recover record has a digest_record step. 'OK   digest_record N left on the box, changed after
  the script wrote it: <files>' means someone edited the file after the script; the digest did run. 'FAIL digest_record'
  means the file holds a key or token: tell the owner and do not post the file. Never edit a digest record by hand.
The hourly job posts only what hourly_health.py marks POST, so a quiet channel means nothing changed.

## Intraday alerts
regime-alerts-script (ops/cron/regime-alerts.md) runs scripts/intraday_alerts.py every 15 minutes and posts a line only
when something crossed a threshold. The thresholds are in ops/alerts.json, committed config: the owner changes them
through a pull request (say which number and to what), never by an edit on the box; each run reads the file, so a merged
change applies from the next run after recover merges it. A key left out takes the script's default.
- Positions (position_step_pct, 10): the open week of results/ls_ledger.csv, entered at the close of the row after the
  week's Monday (that bar closes at 00:00 UTC two days after the Monday) and held to the close of the row eight days
  after it. Each name posts when its P&L since the entry close (the price move with the P&L sign: a short up 10% is
  -10%) is 10 points or more from the P&L last posted for it this week (0 at entry), either way: a new high, a fall
  from a posted high and a round trip all post, and the line gives the P&L last posted. Shorts also give the price
  move. Before the entry close the list is pending and nothing is alerted. LATE rows are not positions. A list written
  after its entry close (listed_at after the entry row's day: no run wrote it before the Tuesday close) is alerted, and
  each line says "listed <day>, after the entry close": its P&L is the model's, from a close the owner could not trade. A new
  week starts from zero. While the paper desk holds the same week, each line ends with what the name is there: "1.25% of
  the paper book, costs 0.16%" (the weight at entry, and what the price move alone makes of the book), or "not in the paper
  book". A name only the desk holds is watched too. A coin the two hold on opposite sides posts as the desk has it.
- Basket (basket_step_pct, 5): mean move of the longs minus mean move of the shorts since entry, posted the same way.
  The line gives the long leg and the short leg with the P&L sign, so they add up to the spread: "short leg +2.0%"
  means the shorts fell 2%. It is the board's list at equal weights, never the paper book.
- Paper desk (desk_lines, true; desk_max_age_days, 2), each line once for its event, all in percent of the paper book:
  - "DESK paper trades for tonight's close": the list is frozen, on the Tuesday. Cut to the largest names when it is long;
    the Desk tab has all. "Kept out by missing daily bars" names coins the list lacks because the panel has holes.
  - "DESK paper book entered the list of <Monday> at the <Tuesday> close": instead of the trades line, when the list was
    frozen too late for a run before the close (the desk's 23:50 run, or the box down then). The trades are on the Desk tab.
  - "DESK paper book X% below its peak": at 50, 75 and 100 percent of the way to the brake while the book holds something,
    and again only after a close at a new peak. "At live prices" is an estimate: the booked close moved by each coin's
    price since, without the day's funding. Only the daily close stops the desk.
  - "DESK paper book stopped on <day>": the brake, or the live record. See "The paper desk" for the way back.
  - "DESK no targets yet, N hours to the close": from 18:00 UTC on a Tuesday without its list. Act on it as on DESK-LATE
    in "The paper desk". The health check posts the same fault within the hour as `desk: list refused`: one fault, not two.
  - "DESK no paper list was entered at the <Tuesday> close": after that close, also when the box was down over it. The week
    is lost: nothing to do. The health check's `health cleared: desk: list refused` that follows within the hour only
    means that the desk stopped waiting for that list.
  Without the desk's key, or with one whose last close is over 2 days old, there are no such lines and the others are as they
  were before the desk. ops/alerts_state.json says under desk.key whether it is used, and why not.
- LS2 study: "LS2 gates passed", "LS2 gates failed: <gate>" and "LS2 verdict: ..." once per record in results/ that verifies.
  Post them as they are and add nothing to a verdict. The health check also has `ls2_study: gates failed` for as long as it
  stands.
- Risk card (risk_dial_change, 0.05): dashboard/keys/risk.json's state differs from the one last posted, or its dial
  moved 0.05 from the dial last posted. The card is built each morning, so this posts after the morning build. The
  first run records the card and posts nothing.
- BTC watch (btc_watch, true; watch_max_per_day, 6): live BTC past the level at which the card's btc_vs_200d input
  (the mean of the previous 199 closes) or weekly_band input (the band of the last closed weeks) flips at today's
  close, with the state the card's rules and five-day hysteresis would give, the other inputs held. Labelled
  "provisional, decided at the close": the card is only rebuilt the next morning. Each change of side posts (a cross,
  a "back" line, a cross again), so the last WATCH line names the side price is on; at most 6 lines per input a day,
  and the sixth says "later crossings not posted": from then on only the close decides. Off from 00:00 UTC until the
  morning build, when the panel does not have yesterday's row yet. A state change the hysteresis releases without a
  price crossing is not watched; the next morning's risk line reports it.
- Marks (marks_max_age_min, 20): data/intraday/marks.json, written by the live daemon every five minutes from the call
  it already makes. Older marks are not used: one STALE line, at most once every six hours (notice_every_hours), and
  no position or BTC alert until they are fresh. A STALE line means the live daemon is down or failing: the supervise
  job restarts it; if STALE repeats, post `sh scripts/py scripts/box_report.py --only daemons` and the tail of
  ops/logs/live.log.
- NOTE lines name what the week cannot watch, once a week per name and reason (again when the name was watched in
  between and its last such line is more than six hours old):
  - "no live mark": the name is not in data/intraday/marks.json, so it is not a Binance USDT perpetual.
  - "not in the top-100 5-minute store": marks.json is not there yet, because the live daemon still runs code from
    before 2026-12-17, and the store it falls back on has the top 100 by open interest only. Not a listing problem:
    post `ls -l data/intraday/marks.json` and `sh scripts/py scripts/procmgr.py status live`; recover restarts the
    daemon onto the new code.
  - "no <day> close on the panel": no entry row on data/panel_xs 8 hours after the entry close (entry_grace_hours).
  - "live mark far from the entry" (or "the entry and the last one"), "another contract or a real jump": the mark is
    more than 5 times off both (mark_sanity_ratio). A squeeze that builds run by run is followed, and the name is
    watched again once a mark is back inside. After a gap in the marks (a STALE line before it) the jump can be real and
    the loss is not alerted: post the mark in data/intraday/marks.json beside the entry.
- At most 8 lines a run (max_lines); past that, 7 and "+N more: ...", and fewer when one Telegram message would not hold
  them. The risk, DESK and LS2 lines come first. The state is ops/alerts_state.json (box-local);
  `sh scripts/py scripts/intraday_alerts.py --dry-run` prints what a run would post and saves nothing. Never edit or
  delete the state file to re-post an alert: a deleted state re-posts every open position this week, the trades of a list
  that is not entered yet, and the newest LS2 line.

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
  was cut off; check what it left behind, then the owner side opens a new item. When only the worker was killed (out of
  memory), its command runs on: the line comes when that has ended or its time is up, and no other item starts before.
- "the answer is not on GitHub yet": the job ended and its answer is safe in ops/inbox_state/<id>/final.md. Each pass
  tries again. If it lasts, recover.py's push step says why GitHub refuses.
- "not started yet, its claim cannot be put on GitHub": nothing starts before outbox/<id>.md with 'status: running' is on
  main. A recover at work or a GitHub that refuses the push delays the item; each pass tries again until it expires.
- "its file was changed after the item was taken": ids are used once. The answer on GitHub is the one to the first version.
- "not run: outbox/<id>.md was on GitHub before this box took the item": someone put a file there by hand, and an id with
  an answer is never run. The owner side opens a new item with a new id.
- An outbox/<id>.md edited or committed on the box would stop every merge of main. recover.py and the inbox put it back to
  GitHub's copy first and keep what it said in ops/inbox_state/strays/; the sync:research line names it. The same happens
  to an inbox/<id>.md drafted or edited on the box, once GitHub's main has another one under that name.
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

## The Binance universe
The scheduler runs scripts/universe_refresh.py daily at 04:12 UTC (since 2026-12-17; before, data/universe.csv was
frozen at about 2026-11-02). One exchangeInfo call says which USDT perps trade and which settled. A settled name is
marked delisted with the last day it traded, once data/panel_xs (or Binance's klines) shows no volume after its
settlement day; a new coin perp is added 7 days after its listing. It never removes a name, and the panel files stay.
Lines to read:
- `REFUSED universe_refresh <day>: <reason>; nothing written` (exit 3): the listing failed, came back short, or the run
  would change more names than a day explains. Post it unedited. The slot tries three times, then again the next day.
  If the reason ends with `--allow-retire N`, check the names in results/<day>_binance_listing.json (found.ended)
  against Binance's delisting announcements first; the owner decides.
- `RETIRED`, `ADDED`: what changed. The backlog of the freeze (about 139 names) leaves 20 a day, for about a week:
  faster would make the long/short board and the internals read the day as a partial refresh. While it runs, breadth
  and universe counts fall as names that had not traded for months drop out; that is the repair, not a market move.
- `HELD`: the exchange and the panel do not agree; the name stays live. Also a name whose listing date moved while our file
  only lacks rows before it and Binance's klines show no break. `FLAT`: trading per the exchange, no volume for 3 days.
- `RELISTED`: the symbol names a new contract now, a coin listed again or a stock under a dead coin's ticker. The old one
  is retired at its last trade, also when its row was still live, and the new one is not added: the owner decides. If the
  line says that days of the new one are in the old file, post it: the boards read data/panel_xs by file, so those days
  read as the old coin's until the file is repaired.
- The health check posts `universe_refresh: <SYMBOL> relisted since <date>: <what>` once for each of these that needs the
  owner (ops/universe_relisted.json): a coin that is not live until the owner decides, or any symbol with days of the new
  contract in its old file. Post it unedited and change nothing by hand. The decision goes into DECIDED in
  scripts/universe_refresh.py through a pull request; the line is cleared after the next 04:12 run.
- `ENDS-SOON`: a live name with a settlement date set by the exchange.
Perps on stocks, indices, FX and commodities are not added; data/binance_listings.csv has every USDT perp with its type,
listing date and status. The files before a change are in data/universe_history/. Do not run build_universe_csv.py to
refresh: it builds from the span files, and refuses when the Binance one is old.

## data/panel_xs holes
The scheduler runs scripts/refill_panel_xs.py every hour at :25 for at most 7 minutes. It asks only for interior holes,
remembers a run the vendor had no bar for (ops/refill_panel_xs_nobar.json, 14 days) and is idle once filled. It waits
(exit 75, a WAITING line) until ops/panel_append_state.json says yesterday is done, since the panel_append daemon
rewrites the same files with no lock between them.

## data/panel_xs funding
The scheduler runs scripts/panel_xs_funding.py every hour at :35 for at most 7 minutes (since 2026-12-17; before, no
committed writer extended funding_rate on the panel after the A1 swap of 2026-11-20). It writes the day's funding sum
into rows that have the date and no funding yet, never into a filled cell and never a new row, whole days only (a day
with a blank rate is not whole), most liquid names first, names whose call failed on the last runs after them, and is
idle once each live file's funding reaches yesterday. It waits (exit 75, a WAITING line) for panel_append's day, as the
refill does. Lines to read:
- `SUMMARY panel_xs_funding <day>: ... written (... days, newest <day>), ... current, ... refused, ...`: the run.
  `left for the next run` above 0 with exit 75 is the 7-minute budget; the next hour goes on.
- `REFUSED panel_xs_funding <SYMBOL>: <reason>, nothing written` (exit 3): the vendor's sums did not match the saved
  funding on the overlap days, or too few overlapped. Post the line unedited. Do not pull by hand, do not edit the
  file: the owner decides.
- `REFUSED panel_xs_funding: N name(s) still refused since <date>, ...` (exit 3): a refusal from an earlier run that
  this run did not pass (it waited, or stopped before the name). It stands in ops/panel_xs_funding_refused.json until a
  run asks the name again and its page passes. Do not edit that file.
- `REFUSED panel_xs_funding <SYMBOL>: the call failed on N runs in a row, last <error>` (exit 3): every call for that
  one name has failed for about a day (24 runs), as for a symbol delisted since data/universe.csv was built. The other
  names are not held up. Post the line.
- The health check posts `panel_xs_funding: <SYMBOL> refused since <date>: <reason>` once for each of these names, so a
  second one is a new line while the first stands.
- `without saved funding` counts live files with fewer than 5 funding days to check a page against (a new listing, or
  a file whose funding column A1 removed). On the board their rows have fund_pct null, and fund_note says why: `no
  funding on file`, `funding stale since <date>`, or `funding history too short for the percentile`.
To see how far funding and OI reach per name (read-only, no vendor call):
`sh scripts/py scripts/probe_panel_xs_funding.py` (`--names ICNT,IDOL` adds names to the table). This job does not
write oi_usd. Feeding OI is still open (the owner's call: it switches on the $20M OI floor), so post the probe's
`oi_usd` figures as they are, whatever they show.

The long/short board reads funding only when the reading is at most 3 days old (owner decision 2026-12-17), from the
next week's basket on; past weeks in the ledger and in the history keep the reading they had. For that the job notes
every cell it fills up to 2026-12-17 in ops/panel_xs_funding_filled.json (box-local) and the board leaves those cells
out of the past weeks (`history.past_funding` in its key says how many, and an `error` there means past weeks may have
moved: post it). Never delete or edit that file. If it is lost although a results/<day>_xs_funding.json says that days up
to 2026-12-17 were filled, the board says so in that `error`, and the job stops at once (`panel_xs_funding_filled.json is
missing`, nothing asked or written) instead of starting it again from empty: put the file back from a backup, or post the
line and leave it to the owner. The board's
`FUND-STALE ls_board` line says how many names had none on the day and which decile names were left unfiltered.

## The long/short book on the page
scripts/ls_live.py (since 2026-12-17) puts the ledger's open week on the page at live prices: each name's entry close
(its data/panel_xs close on the Tuesday of the week) and Binance mark (data/intraday/marks.json, written by the live
daemon every 5 minutes), the price move since entry, the side's result (a short's is the move with the sign turned),
each side's equal-weight average, the spread (long minus short), BTC over the same time, the names without a price and
why, how fresh the funding behind the board's names is now, when the next list is written and entered, and the history
test the rule failed. Percent only, never a size. It reads files on the box and calls no vendor.
- The scheduler runs `ls_live.py --push` every hour at :10. It writes dashboard/keys/ls_live.json and pushes the same
  bytes as `ls_live.json` at the dashboard repository's root, alone in its commit, built on GitHub's main (the box's
  dashboard branch and files are not used). The page reads that file. No commit when only the time stamp changed. The
  daily refresh (06:35) writes the key too, after the board and the paper desk, so the morning's data.json carries it
  as `ls_live` and says whether the desk froze the list in that refresh.
- Its push takes the same lock as recover's (recover.lock, with the inbox's marker): a recover at work makes it skip
  the slot (exit 75, `push skipped`); a recover waits up to a minute for it. A push refused because main moved is
  built again on the new tip. The token goes to git through the environment, as for every push here.
- Lines: `SUMMARY ls_live <time>: wrote dashboard/keys/ls_live.json; push pushed|unchanged|skipped|failed: <why>`.
  Exit 2 is `push failed` (GitHub unreachable, or refusing): the scheduler tries again in the hour and the health check
  posts `ls_live: failed`; post the SUMMARY line. Exit 1 is a key that could not be built or written: post the line.
  ops/ls_live_last.json (box-local) keeps the last run's outcome.
- `ls_live: funding of the board's N names ...: F within 3 days of <day>, S older, X none`: S above 0 hours after a
  :35 funding run that wrote, or the same counts day after day, is a funding problem: read the `## data/panel_xs
  funding` lines above. The board itself changes only at the next daily refresh, or on the Tuesday of a list not written
  yet at the paper desk's :50 run (`board.next_build_at` in the key), and the open week's list never changes: fresh
  funding reaches the next list.
- `no price: <side> <SYMBOL> (<why>)`: no data/panel_xs close on the entry day, no live mark (not a Binance USDT
  perpetual), or a mark more than 5 times off both the entry and the last mark the Telegram alerts took for the name
  (the alerts' own test, so the page and Telegram count the same names). In the first hours of a week every name and
  BTC say `the <day> close is not on data/panel_xs yet`: normal until panel_append writes that row (about 00:45 UTC);
  only after 8 hours does it read `no <day> close`, a fault. A STALE price time means the live daemon's marks are old:
  `sh scripts/py scripts/recover.py --check`.
- `ls_live: next list <week> not written yet, waits for ...`: the board writes Monday's list once panel_append is done
  with that Monday and 98% of its names have that Monday's funding (its `LEDGER-WAIT` line; `next_list.waits` in the
  key gives the count), and from 16:00 UTC on the Tuesday with what is on file. While the paper desk takes the board's
  list, the desk runs the board at :50 each hour of the Tuesday (`WAIT ... LEDGER-WAIT` in "The paper desk"): the list
  is written at about 02:50, at the 06:35 refresh, or by the 16:50 run at the latest, and the desk freezes it in the
  same run. Pending, not late, until the Tuesday close (24:00 UTC): nothing to do. With the desk off, stopped or on
  LS2's list, only the 06:35 refresh runs the board: a list that waits then is written the next morning, after its
  entry close (the line says so); on the Tuesday, `sh scripts/py scripts/recover.py --refresh` after 16:00 UTC writes
  it in time. From the Tuesday 00:00 UTC it also waits, at any hour, for Monday's bars (`waits for <week>'s daily bars
  on data/panel_xs (K of the N names have one, BTC has|has not; ...)`): without them no run writes it, not even after
  16:00, and the line gives no time. Normal until panel_append has stored Monday (about 00:45); later it is
  panel_append down or behind, and the desk's DESK-LATE follows from 17:00: act on that, as in "The paper desk".
- `ls_live: next list <week> LATE`: the Tuesday close passed without the list, as the desk's DESK-LATE and missed week
  have it. The next daily refresh once Monday's bars are on file writes it (the line says when it still waits for
  them), the week is held from that close on the page and in Telegram, each name marked listed late, and the paper
  desk holds nothing that week. Act on the DESK-LATE line before it, as in "The paper desk".
- `ls_live: paper desk, week <week>: ...` and the next list's line: what the desk holds of the list. Where the two
  could differ, the ledger (results/ls_ledger.csv) is what this page, the basket and the position alerts count, and the
  frozen file (results/desk_targets/<week>.json) is the paper book; the desk takes the board's list name for name
  (`same_list` in the key), leaving out coins it cannot trade, each with its reason. Both enter at the same Tuesday
  close. A name's entry is its data/panel_xs close, here and in Telegram (or the entry Telegram took first this week,
  where the panel's changed since); the price the desk booked is shown beside it (`paper.entry`), and is used only when
  the panel has no close. `PROBLEM the paper desk froze other names ...`, or an entry more than 0.5% off the desk's
  booked one, should never happen: post the line. `The paper desk's book had not started by this week` is the open
  week of a desk with no list frozen yet (switched on after that week's entry close): as its own key, it counts no
  week missed before its first list.
Never add a dollar amount, a position size or a balance to this key: the dashboard repository is public.

## The long history store
data/panel_xs_long holds every USDT perp Binance ever listed, one file per contract life, daily from its first day, in
data/panel_xs's columns and units. It exists because the panel's live names start around 2022-10-06 while the names that
stopped before then are whole. It is for studies; no board reads it, and data/panel_xs is never written from it.
The scheduler runs scripts/panel_xs_long.py every hour at :45 for at most 7 minutes, not from 05 to 07 UTC. The first
round takes about 3 to 5 days; then a round a week, a few runs, and idle in between. It has its own request allowances,
so it does not slow another pull. Any run may be stopped; the next one goes on where it was. Lines to read:
- `SUMMARY panel_xs_long <day>: to <day>: N symbols built, M of K left, ...` with exit 75: the round goes on next hour.
  `round complete` ends it and writes results/<day>_long_store.json: names by year alive and dead, holes, the agreement
  with data/panel_xs, refused names. The same table any time, no network: `sh scripts/py scripts/panel_xs_long.py --report`.
- `REFUSED panel_xs_long <SYMBOL>: <reason>` (exit 3): the name's closes differ from data/panel_xs, or an archive file
  is not what its name says. Its file is in data/panel_xs_long/refused/, not in the store. Post the line unedited. Do
  not copy the file back by hand. `--redo SYMBOL` fetches the name again from nothing.
  Every run exits 3 while a name stands refused, the ones that go on with the round included, and the health check posts
  `panel_xs_long: <SYMBOL> refused since <date>: <reason>` once for each (ops/panel_xs_long_refused.json; do not edit it).
- `REFUSED panel_xs_long <day>: no new listing: ...`: the archive's or the exchange's listing came back short. Nothing
  changed; the next hour tries again. The health check calls it `round refused`, as it does for a disk under 2 GB free.
- `WAITING panel_xs_long: a request failed for ...`: asked again next hour. The same name for days needs a look.
Before any study reads the store: `sh scripts/py scripts/check_panel_long.py` (no network, about 10 seconds), or
`require()` from it in the study. Exit 1 and FAIL lines: do not run the study; post them. A jump, or a file that starts
long after the listing date, that is real goes into its ACCEPTED table with the reason, through a pull request. The
first full store will likely need a few. Its column crypto is 1 for coins. A dead coin whose ticker a stock has now is a
life of its own with kind unknown and crypto 1; a WARN line names the ones whose type is a guess. The last days of a
contract that ended this month come from the archive's daily files, in the round after its end, and their funding once the
month is over; until then a WARN line says so, and neither is a failure.

## The paper desk
A long/short book on paper, and the LS2 study that decides which list it holds (research/outside/LS2_PREREG.md). No
order is placed anywhere, and every size is percent of the book. Both run from the scheduler and need no model. Nothing
here is fixed by hand on the box: post the line, and change files through a pull request or with the commands below.

Every hour at :50, and in the daily refresh, scripts/desk_run.py marks the open book for each closed day, looks at the
brake and the live record, and on a Tuesday (UTC) freezes the list of Monday in results/desk_targets/<week>.json. It is
entered on paper at Tuesday's close and never changed. Lines and exits:
- Exit 0: done. Exit 75, `WAIT <what>`: something is not on file yet; the next hour tries again. Nothing to do.
  `WAIT another desk_run.py is at work`: two runs met, the other one does it. On a Tuesday from about 00:50 until
  Monday's funding is in (panel_xs_funding, about 02:35), `WAIT there is no list for <week>; alt_ls_board.py exit 0:
  LEDGER-WAIT ...` is the board waiting for Monday's bars and funding before it writes its week: from 16:00 UTC it writes
  it with what is on file. The page's next list says the same (`ls_live: next list <week> not written yet, waits for
  ...`): pending until the Tuesday close, late only after it.
- `FROZEN results/desk_targets/<week>.json: <rule>, N long, N short, N left out`: the list is taken. If it goes on with
  `missing daily bars alone kept N coins off the list`, the panel has holes: the same names are on the page and in the
  file. Until 16:00 UTC a list waits while more than 2% of the coins it could have are lost that way, after it while
  more than 20%.
- `FUNDED <coin> <day>`: late funding replaced the charge for it. Nothing to do.
- Exit 2, `DESK-CONFIG <why>`: ops/desk.json cannot be used, or the LS2 score record cannot. No new list is taken; the
  open book is still marked. The file is put right by a pull request; the record as below.
- Exit 2, `DESK-FREEZE <error>`: Monday's list could not be sized. Tried again every hour until Tuesday 24:00 UTC. Post
  it at once: the week is missed otherwise, and a missed week is never filled in.
- Exit 2, `DESK-LATE none yet for <week>, ...: <what it waits for>`: past 17:00 UTC on Tuesday without a list. Run
  `sh scripts/py scripts/desk_run.py --check` and post its `panel`, `holes` and `list` lines with the DESK-LATE line, and
  say that the week is lost at 24:00 UTC. If `panel` says the last whole day is not yesterday, the panel_append daemon is
  behind: as in "Something is down, stale or unclear". The desk runs the list's own script itself every hour: do not
  run it by hand.
- Exit 3, `DESK-REFUSED <why>`: the book's files do not add up, or an input cannot be read. The book and the page stay
  as they were. Nothing is lost by it: the days are booked once the cause is gone. A full disk: free space. A file
  changed or gone: `git checkout HEAD -- results/desk_targets/<week>.json`, or all three of
  `results/desk_trades.csv results/desk_positions.csv results/desk_nav.csv` together; the next run books the days since
  that commit again and gets the same. A week git does not have yet (frozen since the last daily refresh): post it and
  change nothing.
- The health check posts `desk: <config|score_record|list|book> refused since <date>: <why>` once for each
  (ops/desk_refused.json, which a clean run removes; do not edit it). `desk_record` in a recover record: a frozen or
  scored file was changed after it was written and is not committed, so that GitHub keeps the good copy; put it back
  with the same `git checkout HEAD --`.

In Telegram the desk speaks through regime-alerts-script: the trades of a frozen list, the way to the brake, a stop, a
late list and a missed one ("Intraday alerts" above). Those lines need nothing done but the late list.

The day before a list, every Monday after the 06:35 refresh: `sh scripts/py scripts/desk_run.py --check`, and post its
lines when the exit is not 0. It writes nothing, asks no vendor and takes no lock, so it may run at any time, also
through the inbox. It prints the config, the rule and its label, the panel's last whole day, how many coins are
tradeable and eligible, how many lack funding, how many are lost to missing bars, whether a list would have to wait, the
last list sized on trial, and its time and memory. Exit 0: a list could be frozen. Exit 75: it would wait, the line
`list` says for what. Exit 2 and 3 as above.

ops/desk.json, through a pull request only:
- `"enabled": false` acts from the next list on. A list that is frozen by then is entered and held to its exit. It
  leaves no position early: only the exit by time and the brake do.
- After a stop (the brake, or the look at week 52 or later) everything leaves at the next close and no list is taken.
  The page names the epoch that starts it again: set `"epoch"` to that number or a higher one. A lower one does
  nothing. The index starts again at 100 and the stopped record stays. Only the owner restarts it, and a new rule does
  not.
- An epoch never goes back: a lower one than was used is a DESK-CONFIG.

The LS2 study, ls2_study, daily at 02:12 UTC, scripts/ls2_run.py --stage auto, one step a night and one attempt. A step
may take up to 40 minutes; the hour's other jobs then run late and nothing else happens. The gates run the first night
on which the long history store is complete and passes its check, the score on a later night, once. From then on the
desk's next list is the verdict's; the book that is open runs to its exit. On a Tuesday a list frozen before the score
is written stays; one not frozen by then is the verdict's (the board's list waits for Monday's funding, often until
about 02:50, so on a Tuesday night of the score the week is usually the verdict's).
- Exit 75, `SUMMARY ls2 auto <day>: waiting: ...`: the store is not complete. Every night until then, a few seconds, no
  post.
- `ls2_study: store refused: Data: <reasons>` from the health check: the store is complete and check_panel_long.py
  refuses it. Post it. What is real goes into ACCEPTED in that script or into left_out in
  research/outside/ls2_classes.json, by pull request.
- `ls2_study: score waits: <reason>`: the gates passed and the store is no longer fit, or is being written to. Every night
  tries again. Standing for a second day, it is as `store refused`.
- Exit 1, `ls2_study: gates failed: <gate>: <detail>`: there is no verdict. The gates run again by themselves only when
  the code or the data has changed. Post it; no rule, threshold or cost is changed for it.
- Exit 1 with `FAIL ... does not verify`: the record just written is damaged. Post it, change nothing.
- Exit 3, `REFUSED ls2 <stage> <day>: <why>`: one of the cases below, or one of the study's files is not as committed.
  Then `git status` names the file; put it back with `git checkout HEAD -- <file>`.
- Between gates that passed and the score these five files must not change, or the gates run again and the score comes
  a night later: regime_tester/ls_core.py, regime_tester/ls2.py, scripts/ls2_run.py, research/outside/LS2_PREREG.md and
  research/outside/ls2_classes.json. Merge no pull request that touches one of them in those nights.
A score record is written once and never made again. If it is lost or damaged, both scripts stop and say so:
- `results/<day>_ls2_score.json was written ... and is not on disk`, or `payload edited after it was written`: the
  daily refresh has committed it, so `git checkout HEAD -- results/<day>_ls2_score.json`. If git does not have it, post
  that: the owner decides, and nobody deletes the line in ops/results_ledger.jsonl to have it scored again.
- `no matching line in ops/results_ledger.jsonl`: the ledger is kept on the box only and lost its line. Run
  `sh scripts/py scripts/ls2_run.py`: it prints the line whole. Compare its payload_sha256 with the one in GitHub's
  copy of the record, then append the line at the end of ops/results_ledger.jsonl.

A file edited on the box into the very text that a pull request brings no longer stops the merge: recover puts it back
to HEAD first and says so (`N file(s) edited here into what origin/main has`, and the field same_as_github in its
record). Any other edit of a file that main changes still does, and the `sync:research` line names it.
