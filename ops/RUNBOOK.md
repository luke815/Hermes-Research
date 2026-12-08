# Runbook

One page. When something is wrong, the answer is in here or in a script, not in an improvised command.

## The interpreter
The box's default python3 has no pandas. Every command below uses the interpreter named in ops/python_path.
If that file does not exist, run `python3 scripts/recover.py --check` once: it finds an interpreter with pandas,
re-launches itself under it and writes the file.

## Something is down, stale or unclear
    $(cat ops/python_path) scripts/recover.py --check     # read only: repos behind, disk, keys present, registry, daemons, panel
    $(cat ops/python_path) scripts/recover.py             # repair: merge GitHub, restart, refresh, rebuild, push
Each step prints one OK or FAIL line; the last line is SUMMARY. Post those lines; do not paraphrase them.
Exit 0 means the panel is at most two days old and both repos pushed.

## What the steps fix, and what they cannot
- Daemons dead: procmgr supervise restarts everything in ops/daemons.json. A supervisor or scheduler still running
  code older than the checkout is restarted too. If the registry is empty or unreadable it is restored from
  ops/daemons.default.json, which procmgr writes beside every good save; commit it whenever it changes.
- Panel stale: the committed pullers fetch only the missing days. A Coinalyze 429 is retried four times, two minutes
  apart. When the panel is more than two days old, hourly_health.py starts recover.py in the background (at most
  every six hours; log ops/logs/recover.log; `recover.py --last` prints how it ended). recover.py holds a lock, so two
  runs never overlap, and the scheduler skips its own pullers while one runs.
- GitHub behind or ahead: merged, never reset or forced. A conflict is aborted and reported, except on
  dashboard/data.json, where the box's freshly built copy wins.
- Push rejected: the repo is merged with GitHub once and pushed again.
- It cannot fix: a missing key (GITHUB_TOKEN, COINALYZE_API_KEY, LAEVITAS_API_KEY in /opt/data/.env), a full disk,
  or a vendor outage. The keys line and the disk line say which; tell the owner and stop.

## After a pull request is merged on GitHub
Nothing by hand: the research job's step 1 sees the box is behind and runs recover.py, which merges and restarts the
long-running daemons that are on old code. To do it at once: `$(cat ops/python_path) scripts/recover.py`.

## Never
- Pull data by hand (MCP or curl) to patch a failed puller. Report the puller's FAIL line instead.
- Write outside /opt/data. Never /tmp.
- Print a key, a claim secret or a token, or paste one into chat. Tokens go to git through its environment
  (scripts/push.py), never in a URL or on a command line.
- Reset, force-push or delete a branch on either repo.
- Write a note script. A note is one line in research/log.md.

## Disk
The disk filled on 2026-11-29 and took the daemons and the registry with it. recover.py prints usage and the largest
directories; FAIL at 80 percent. Pruning is the owner's decision: post the list, do not delete.

## The scheduled jobs
Their prompts are in ops/cron/. Install them verbatim with the Hermes cron tool, replacing the old ones:
regime-hourly (every hour at :40), regime-daily-refresh (06:35 UTC), regime-research (08:00 and 20:00 UTC, not paused).
The hourly job posts only when its script's last line starts with POST, so a quiet channel means nothing changed.
