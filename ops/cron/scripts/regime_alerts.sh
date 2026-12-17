#!/bin/sh
# regime-alerts as a Hermes no-agent cron job, every 15 minutes: no model, no tokens.
# Added 2026-12-17 (owner decision: what must run nonstop is a plain script on the box). scripts/intraday_alerts.py
# prints 'POST <line>' for each alert (long/short positions, the basket, the risk card, the BTC watch) and one
# 'END regime_alerts ...' line last. Hermes posts this script's stdout as it is and posts nothing for an empty one, so
# this prints the POST lines without the word POST, and nothing when there are none.
# Without the END line (a crash, scripts/py finding no interpreter, or the alerts state not written, which holds the
# alerts rather than post them every run) it prints 'regime_alerts crashed: <last line>', or the exit code when there
# was no output at all. The same crash line is posted at most once every six hours: ops/alerts_last_crash (box-local,
# gitignored) holds when it last went out and what it said. A crash at every run is 4 posts a day, not 96.
repo=${HERMES_REPO:-/opt/data/workspace/regime-tester}
cd "$repo" || { echo "regime-alerts: $repo is missing"; exit 0; }
state=ops/alerts_last_crash
again=21600  # seconds before the same crash line is posted again

# post LINE: print LINE unless the last crash post said the same less than $again seconds ago
post() {
  now=$(date +%s 2>/dev/null)
  last_at=$(sed -n 1p "$state" 2>/dev/null)
  last_line=$(sed -n 2p "$state" 2>/dev/null)
  case $now in ''|*[!0-9]*) printf '%s\n' "$1"; return 0 ;; esac
  case $last_at in ''|0*|*[!0-9]*) last_at=0 ;; esac  # an epoch never starts with 0; dash reads 0NN as octal
  age=$((now - last_at))
  if [ "$1" = "$last_line" ] && [ "$age" -ge 0 ] && [ "$age" -lt "$again" ]; then
    return 0
  fi
  printf '%s\n' "$1"
  { printf '%s\n%s\n' "$now" "$1" > "$state"; } 2>/dev/null || :  # not written: the next crash posts again
}

out=$(sh scripts/py scripts/intraday_alerts.py 2>&1); code=$?
end=$(printf '%s\n' "$out" | grep '^END regime_alerts' | tail -n 1)
# a traceback after the END line is a crash, whatever was printed before it
if printf '%s\n' "$out" | awk '/^END regime_alerts/{f=1; t=0; next} f && /^Traceback/{t=1} END{exit !t}'; then end=; fi
if [ -n "$end" ]; then
  printf '%s\n' "$out" | sed -n 's/^POST //p'
else
  last=$(printf '%s\n' "$out" | grep -v '^[[:space:]]*$' | tail -n 1 | cut -c1-300)
  post "regime_alerts crashed: ${last:-no output, exit $code}"
fi
exit 0
