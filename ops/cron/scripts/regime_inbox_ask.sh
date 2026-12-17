#!/bin/sh
# The gate of the model job regime-inbox-ask, every 5 minutes: Hermes runs it before the model, and its stdout becomes
# the prompt's context. scripts/inbox_gate.py prints the one question to answer, or {"wakeAgent": false}, which skips
# the run with no tokens. Whatever goes wrong here ends as that line too: a failed or silent gate must not wake the
# model to report it. scripts/inbox_run.py says when a question has waited for half an hour.
repo=${HERMES_REPO:-/opt/data/workspace/regime-tester}
cd "$repo" 2>/dev/null || { echo '{"wakeAgent": false}'; exit 0; }
if out=$(sh scripts/py scripts/inbox_gate.py 2>/dev/null) && [ -n "$out" ]; then
  printf '%s\n' "$out"
else
  echo '{"wakeAgent": false}'
fi
exit 0
