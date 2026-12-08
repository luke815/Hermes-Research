# regime-hourly (Hermes cron job prompt; install verbatim, every hour at :40)

cd /opt/data/workspace/regime-tester. If ops/python_path does not exist, run `python3 scripts/recover.py --check`
once first (it finds the interpreter with pandas and writes that file). Then run exactly this, nothing else:

    $(cat ops/python_path) scripts/hourly_health.py

The script does the work: it restarts dead daemons first, checks the panel, and when the panel is more than two days
old it starts scripts/recover.py in the background (at most every six hours; log ops/logs/recover.log; the next run
reports its SUMMARY). It also decides whether to post.

What to post:
- The script's last line starts with POST: post that line without the word POST. Nothing else.
- It starts with QUIET: post nothing.
- It ended in a traceback or no POST/QUIET line: post "hourly_health crashed: " and the last line of the traceback.

Do not run any other command in this job, do not pull data by hand, do not edit files, do not write outside /opt/data.
