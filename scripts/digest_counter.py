"""The daily digest's counter line, read from the sweep's counter file.

Prints the scored count and the file it came from, so the digest cites the
same file and number as ops/sweep_status. The digest job's status line reads
this script's output rather than counting cells itself.

It also holds what both digest writers (write_daily_digest.py and
record_daily_digest.py) read the same way: the last refresh record and the
withdrawn book. Standard library only, like record_daily_digest.py.
"""

import glob
import json
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from regime_tester.counter import read_counter, status_text  # noqa: E402


ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# recover.py --refresh runs daily at 06:35 UTC; a newest record older than this means a day was missed.
REFRESH_MAX_AGE_HOURS = 26
# recover.py writes its record once before the commit and push and again after them, with the push steps. A record
# older than this with no push step is a run that died before it pushed (a box restart), not one still running.
REFRESH_RUN_HOURS = 2
# A failed step among these means the page was not rebuilt or not published: the panel, data.json, and the commit and
# push of both repos.
REFRESH_STEPS = ("panel", "data_json")
REFRESH_PREFIXES = ("commit:", "push:")
# N2(b) took the paper book off the page on 2026-12-15. dashboard/data.json still carries its key, frozen since the
# stop closed both long legs on 2026-11-12, with no script writing it, so the digest no longer reports it as a result.
BOOK_FIELDS = {"book_paper_return": None, "book_paper_since": None, "book_as_of": None, "book_lead": None,
               "book_note": "withdrawn 2026-12-15 (N2b); frozen since 2026-11-12, 2 long legs"}


def line():
    return status_text(read_counter())


def top_item_line():
    """The top backlog item and the runs it has been there, from the health log.

    The digest ends with this line. It is read from ops/health.log, which the
    health check appends every run, so the digest and the health check cite
    the same item and the same count.
    """
    log = os.path.join(ROOT_DIR, "ops", "health.log")
    last = ""
    try:
        for row in open(log):
            if "stall_check item=" in row:
                last = row.strip()
    except OSError:
        return "top item unknown, health check has not run"
    if not last:
        return "top item unknown, health check has not run"
    item = last.split("item=", 1)[1].split(" ", 1)[0]
    runs = last.split("runs=", 1)[1].split(" ", 1)[0]
    return f"top backlog item {item}, {runs} runs"


def last_refresh(root=None, now=None):
    """The newest recover record (results/<date>_recover.json, newest by name), or None when there is none.

    Since 2026-12-08 the daily refresh is recover.py --refresh, which writes that record (--check writes none).
    Nothing writes results/<date>_regime-daily-refresh.json any more, so a digest that looked for it said FAIL every
    day. Returns {file, mode, written_utc, age_hours, panel_end, failed, pushed}: failed lists the steps with ok false,
    pushed is true when both the dashboard and the research push succeeded.
    """
    root = root or ROOT_DIR
    now = now or datetime.now(timezone.utc)
    paths = sorted(glob.glob(os.path.join(root, "results", "*_recover.json")))
    if not paths:
        return None
    rel = os.path.relpath(paths[-1], root)
    try:
        with open(paths[-1]) as handle:
            record = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        return {"file": rel, "unreadable": str(exc)[:200], "age_hours": None, "failed": []}
    steps = [s for s in record.get("steps") or [] if isinstance(s, dict)]
    written = record.get("written_utc")
    try:
        age = round((now - datetime.fromisoformat(str(written).replace("Z", "+00:00"))).total_seconds() / 3600, 1)
    except (TypeError, ValueError):
        age = None
    ok = {s.get("step"): s.get("ok") is True for s in steps}
    return {
        "file": rel,
        "mode": record.get("mode"),
        "written_utc": written,
        "age_hours": age,
        "panel_end": record.get("panel_end"),
        "failed": [s.get("step") for s in steps if s.get("ok") is not True],
        "pushed": ok.get("push:dashboard", False) and ok.get("push:research", False),
    }


def refresh_missing(refresh):
    """True when there is no recover record within REFRESH_MAX_AGE_HOURS, or the last one lists a failed panel,
    data_json, commit or push step, or it is older than REFRESH_RUN_HOURS and still did not push both repos (the run
    died between its two writes). A record younger than that with no push steps yet is a run still going."""
    if not refresh or refresh.get("age_hours") is None or refresh["age_hours"] > REFRESH_MAX_AGE_HOURS:
        return True
    if refresh["age_hours"] > REFRESH_RUN_HOURS and not refresh.get("pushed"):
        return True
    return any(step in REFRESH_STEPS or str(step).startswith(REFRESH_PREFIXES) for step in refresh.get("failed", []))


if __name__ == "__main__":
    print(line())
    print(top_item_line())
    print(json.dumps(read_counter()))
