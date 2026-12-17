#!/bin/sh
# regime-inbox as a Hermes no-agent cron job, every 3 minutes: no model, no tokens.
# Added 2026-12-17: the owner's merge of a pull request that adds inbox/<id>.md is the instruction, and this picks it up
# (ops/cron/regime-inbox.md). scripts/inbox_run.py prints 'POST <line>' for each line Telegram should get; Hermes posts
# this script's stdout as it is and nothing for an empty one, so an idle pass posts nothing. A pass ends within about a
# minute, a few when GitHub hangs: a longer job runs on in a process of its own, out of reach of Hermes's script timeout.
# A pass that failed prints 'regime_inbox failed: <last line>', the same line once every six hours at most:
# ops/inbox_last_post (box-local, gitignored) holds when that was and what it said. It always exits 0: a non-zero exit
# would have Hermes post its own alert at every pass.
repo=${HERMES_REPO:-/opt/data/workspace/regime-tester}
cd "$repo" || { echo "regime-inbox: $repo is missing"; exit 0; }
state=ops/inbox_last_post
out=$(sh scripts/py scripts/inbox_run.py 2>&1); code=$?
printf '%s\n' "$out" | sed -n 's/^POST //p'
[ "$code" -eq 0 ] && exit 0
end=$(printf '%s\n' "$out" | grep -v '^[[:space:]]*$' | grep -v '^POST ' | tail -n 1 | cut -c1-300)
line="regime_inbox failed: ${end:-no output, exit $code}"
now=$(date +%s 2>/dev/null)
last_at=$(sed -n 1p "$state" 2>/dev/null)
last_line=$(sed -n 2p "$state" 2>/dev/null)
case $now in ''|*[!0-9]*) now=0 ;; esac
case $last_at in ''|0*|*[!0-9]*) last_at=0 ;; esac  # an epoch never starts with 0; dash reads 0NN as octal
age=$((now - last_at))
if [ "$line" = "$last_line" ] && [ "$age" -ge 0 ] && [ "$age" -lt 21600 ]; then exit 0; fi
printf '%s\n' "$line"
{ printf '%s\n%s\n' "$now" "$line" > "$state"; } 2>/dev/null || :  # not written: the next failed pass posts again
exit 0
