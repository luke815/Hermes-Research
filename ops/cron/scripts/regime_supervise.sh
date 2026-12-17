#!/bin/sh
# regime-supervise as a Hermes no-agent cron job, every 5 minutes: no model, no tokens.
# Added 2026-12-17. The daemons die together when the whole box restarts (every process is killed at once and pids
# start again from low numbers), and until then only the hourly job at :40 restarted them: up to an hour dead, and a
# day when the model's credit was out. This runs procmgr's supervise pass, which starts every enabled daemon that is
# not running and records each death and box restart in ops/daemons.log (DEAD, START, BOOT, SUPERVISE lines).
# Hermes posts this script's stdout as it is and posts nothing for an empty one. So it prints procmgr's one
# 'supervise: ...' line only when a daemon was dead or the box restarted, nothing on a routine pass, and
# 'regime_supervise crashed: <last line>' when that line is missing (a crash, or scripts/py finding no interpreter),
# with the exit code in place of the line when it printed nothing at all. Since 2026-12-17 the restart clause carries
# its reason, e.g. '(previous boot last seen <t>; image 1.0.5 -> 1.0.6)', never with brackets, so field() below reads
# the line as before.
# The same news is posted once every six hours at most: ops/supervise_last_post (box-local, gitignored) holds when
# the last post went out and what it named (the dead list and what would not start, or the crash line). A daemon
# that dies at every start is dead at almost every pass, and was posted 288 times a day before this. A box restart
# is always posted; procmgr reports each one once.
repo=${HERMES_REPO:-/opt/data/workspace/regime-tester}
cd "$repo" || { echo "regime-supervise: $repo is missing"; exit 0; }
state=ops/supervise_last_post
again=21600  # seconds before the same news is posted again

# post LINE KEY [always]: print LINE unless the last post named the same KEY less than $again seconds ago
post() {
  now=$(date +%s 2>/dev/null)
  last_at=$(sed -n 1p "$state" 2>/dev/null)
  last_key=$(sed -n 2p "$state" 2>/dev/null)
  case $now in ''|*[!0-9]*) printf '%s\n' "$1"; return 0 ;; esac
  case $last_at in ''|0*|*[!0-9]*) last_at=0 ;; esac  # an epoch never starts with 0; dash reads 0NN as octal
  age=$((now - last_at))
  if [ -z "$3" ] && [ "$2" = "$last_key" ] && [ "$age" -ge 0 ] && [ "$age" -lt "$again" ]; then
    return 0
  fi
  printf '%s\n' "$1"
  { printf '%s\n%s\n' "$now" "$2" > "$state"; } 2>/dev/null || :  # not written: the next pass posts again
}

out=$(PROCMGR_BY=cron-supervise sh scripts/py scripts/procmgr.py supervise 2>&1); code=$?
line=$(printf '%s\n' "$out" | grep '^supervise: checked ' | tail -n 1)
# what the pass found, without who started what: the dead list, what would not start, a pidfile pointed at the running
# daemon, and a daemon blocked by a process holding its lock (both clauses appear only when non-empty, since 12-17)
field() { printf '%s\n' "$line" | sed -n "s/^.*\($1 \[[^]]*\]\).*\$/\1/p"; }
key=$(field 'dead')$(field ', still not running')$(field ', pidfile repaired')$(field ', blocked')
case "$line" in
  "") end=$(printf '%s\n' "$out" | grep -v '^[[:space:]]*$' | tail -n 1 | cut -c1-300)
      crash="regime_supervise crashed: ${end:-no output, exit $code}"
      post "$crash" "$crash" ;;
  *"box restarted"*) post "$line" "$key" always ;;
  *", pidfile repaired ["*|*", blocked ["*) post "$line" "$key" ;;
  *", dead [], "*) : ;;
  *) post "$line" "$key" ;;
esac
exit 0
