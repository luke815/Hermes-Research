#!/bin/sh
# regime-supervise as a Hermes no-agent cron job, every 5 minutes: no model, no tokens.
# Added 2026-12-17. The daemons die together when the whole box restarts (every process is killed at once and pids
# start again from low numbers), and until then only the hourly job at :40 restarted them: up to an hour dead, and a
# day when the model's credit was out. This runs procmgr's supervise pass, which starts every enabled daemon that is
# not running and records each death and box restart in ops/daemons.log (DEAD, START, BOOT, SUPERVISE lines).
# Hermes posts this script's stdout as it is and posts nothing for an empty one. So it prints procmgr's one
# 'supervise: ...' line only when a daemon was dead or the box restarted, nothing on a routine pass, and
# 'regime_supervise crashed: <last line>' when that line is missing (a crash, or scripts/py finding no interpreter),
# with the exit code in place of the line when it printed nothing at all.
repo=${HERMES_REPO:-/opt/data/workspace/regime-tester}
cd "$repo" || { echo "regime-supervise: $repo is missing"; exit 0; }
out=$(PROCMGR_BY=cron-supervise sh scripts/py scripts/procmgr.py supervise 2>&1); code=$?
line=$(printf '%s\n' "$out" | grep '^supervise: checked ' | tail -n 1)
case "$line" in
  "") end=$(printf '%s\n' "$out" | grep -v '^[[:space:]]*$' | tail -n 1 | cut -c1-300)
      printf 'regime_supervise crashed: %s\n' "${end:-no output, exit $code}" ;;
  *"box restarted"*) printf '%s\n' "$line" ;;
  *", dead [], "*) : ;;
  *) printf '%s\n' "$line" ;;
esac
exit 0
