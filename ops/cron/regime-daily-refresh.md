# regime-daily-refresh (Hermes no-agent cron job: no model, no tokens; daily at 06:35 UTC)

Since 2026-12-16 this job is a script, not a prompt (see regime-hourly.md for why).

Install (once, after `sh scripts/install_cron_scripts.sh`):

    hermes cron create "35 6 * * *" --no-agent --script regime_daily_refresh.sh --name regime-daily-refresh-script --deliver <the delivery target the current regime-daily-refresh job uses>
    hermes cron remove <the old regime-daily-refresh job's id>

What it does: ops/cron/scripts/regime_daily_refresh.sh runs `sh scripts/py scripts/recover.py --background --by
daily-refresh` and prints its one line: whether the refresh started, and how the previous one ended (or, when it
printed nothing, a line saying so with its exit code). The refresh runs
on its own; the hourly job reports how it ended. No data is pulled by hand: the refresh runs only committed pullers.
