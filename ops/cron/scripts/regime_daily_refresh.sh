#!/bin/sh
# regime-daily-refresh as a Hermes no-agent cron job: no model, no tokens (see regime_hourly.sh for why).
# recover.py --background returns at once with one line: whether the refresh started and how the previous one ended.
# That line is the post. The refresh itself runs on; the hourly job reports how it ended. When it printed nothing
# (killed before python flushed), the post says so with the exit code: a bare newline would post nothing, and the
# exit 0 below sends no alert either, so a refresh that never started would go unnoticed.
repo=${HERMES_REPO:-/opt/data/workspace/regime-tester}
cd "$repo" || { echo "regime-daily-refresh: $repo is missing"; exit 0; }
out=$(sh scripts/py scripts/recover.py --background --by daily-refresh 2>&1); code=$?
line=$(printf '%s\n' "$out" | grep -v '^[[:space:]]*$' | tail -n 1 | cut -c1-400)
printf '%s\n' "${line:-regime-daily-refresh: recover.py printed nothing, exit $code}"
exit 0
