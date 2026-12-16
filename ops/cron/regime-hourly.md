# regime-hourly (Hermes no-agent cron job: no model, no tokens; every hour at :40)

Since 2026-12-16 this job is a script, not a prompt. From 2026-12-15 15:05 to 12-16 14:03 UTC the model's weekly limit
stopped every LLM cron job; the hourly job is the step that restarts dead daemons, so the supervisor and the scheduler
stayed dead and a day of scheduled jobs was missed. A no-agent job runs without the model and spends no credit.

Install (once, from /opt/data/workspace/regime-tester; check `hermes cron create --help` lists --no-agent and
--script first, and stop and post the help text if it does not):

    sh scripts/install_cron_scripts.sh
    hermes cron create "40 * * * *" --no-agent --script regime_hourly.sh --name regime-hourly-script --deliver <the delivery target the current regime-hourly job uses, from hermes cron list>
    hermes cron run <the new job's id>        # once: it posts a STATUS line, or nothing when nothing changed
    hermes cron remove <the old regime-hourly job's id>

What it does: ops/cron/scripts/regime_hourly.sh runs `sh scripts/py scripts/hourly_health.py` and prints only what
that script decides to post: its POST line without the word POST, nothing on QUIET, "hourly_health crashed: <last
line>" otherwise ("no output, exit <code>" in place of the line when it printed nothing). Hermes posts the stdout as it is and posts nothing for an empty one. hourly_health.py restarts dead
daemons first, checks the panel and starts a background catch-up when the panel is stale (see ops/RUNBOOK.md).
