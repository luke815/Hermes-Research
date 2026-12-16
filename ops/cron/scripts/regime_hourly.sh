#!/bin/sh
# regime-hourly as a Hermes no-agent cron job: no model, no tokens, so it runs while the model's credit is out.
# Added 2026-12-16: from 2026-12-15 15:05 to 12-16 14:03 UTC the model's weekly limit stopped every LLM cron job; the
# supervisor and the scheduler were dead meanwhile and nothing restarted them, so a day of scheduled jobs was missed.
# Hermes delivers this script's stdout to the chat as it is, and an empty stdout posts nothing. So it prints only what
# scripts/hourly_health.py decides to post: its POST line without the word POST, nothing on QUIET, and the last line
# of the output when the script ended without either (a crash, or scripts/py finding no interpreter), or its exit
# code when it printed nothing at all (killed before python flushed its output).
repo=${HERMES_REPO:-/opt/data/workspace/regime-tester}
cd "$repo" || { echo "regime-hourly: $repo is missing"; exit 0; }
out=$(sh scripts/py scripts/hourly_health.py 2>&1); code=$?
last=$(printf '%s\n' "$out" | grep -E '^(POST|QUIET) ' | tail -n 1)
# a traceback after the POST/QUIET line is a crash, whatever was decided before it
if printf '%s\n' "$out" | awk '/^(POST|QUIET) /{f=1; t=0; next} f && /^Traceback/{t=1} END{exit !t}'; then last=; fi
case "$last" in
  "POST "*) printf '%s\n' "${last#POST }" ;;
  "QUIET "*) : ;;
  *) end=$(printf '%s\n' "$out" | grep -v '^[[:space:]]*$' | tail -n 1 | cut -c1-300)
     printf 'hourly_health crashed: %s\n' "${end:-no output, exit $code}" ;;
esac
exit 0
