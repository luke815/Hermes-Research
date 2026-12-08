# regime-daily-refresh (Hermes cron job prompt; install verbatim, daily at 06:35 UTC)

cd /opt/data/workspace/regime-tester. If ops/python_path does not exist, run `python3 scripts/recover.py --check`
once first (it writes that file). Then run exactly this, nothing else:

    $(cat ops/python_path) scripts/recover.py --background --by daily-refresh

It returns at once and the refresh runs on its own (a full refresh with Coinalyze retries can take longer than a tool
call): it restarts dead daemons, pulls the missing days through the committed pullers (Coinalyze, Laevitas, macro),
rebuilds data/panel.csv and dashboard/data.json, runs the long/short board, and pushes both repos. The hourly job
reports how it ended.

Post the one line it prints (it says whether the refresh started, and how the previous one ended). Nothing else.

Rules for this job:
- Do not pull any data by hand, through the MCP or otherwise. A failed puller is reported, never replaced.
- Do not write outside /opt/data. Never write to /tmp.
- Do not edit scripts in this job. A failure is fixed in a research run, as a backlog item.
