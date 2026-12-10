# regime-hourly (Hermes cron job prompt; install verbatim, every hour at :40)

cd /opt/data/workspace/regime-tester. Then run exactly this, nothing else:

    sh scripts/py scripts/hourly_health.py

(scripts/py finds the interpreter with pandas itself; never call python3 or $(cat ops/python_path) directly.)

The script does the work: it restarts dead daemons first, checks the panel, and starts scripts/recover.py in the
background when the panel is more than two days old, when a required column (prices, funding, OI) is blank on its
last day, or when ops/coinalyze_status.json has said "behind" for more than 30 minutes (at most every six hours; log
ops/logs/recover.log; the next run reports its SUMMARY). A column with no live source (basis today) is a WARN
source_lag on the line, not a failure. It also decides whether to post.

What to post:
- The script's last line starts with POST: post that line without the word POST. Nothing else.
- It starts with QUIET: post nothing.
- It ended in a traceback, a line starting "scripts/py:", or no POST/QUIET line: post "hourly_health crashed: " and
  the last line of its output.

Do not run any other command in this job, do not pull data by hand, do not edit files, do not write outside /opt/data.
