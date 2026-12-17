"""Record the daily digest when the panel freshness check has already failed.

Reads the verify_panel summary this run saved, the sweep counter, the
confirmation file, the last refresh record and the cron execution log. Does
not score heat and does not write data/panel.csv or dashboard/data.json. The
book fields are empty: N2(b) withdrew the paper book on 2026-12-15.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from regime_tester.results_io import write_result  # noqa: E402
from digest_counter import BOOK_FIELDS, last_refresh, refresh_missing  # noqa: E402

NOW = datetime.now(timezone.utc)
TODAY = NOW.strftime("%Y-%m-%d")
WINDOW = NOW - timedelta(hours=24)


def load(path):
    with open(os.path.join(ROOT, path)) as handle:
        return json.load(handle)


def parse_ts(text):
    return datetime.fromisoformat(str(text).replace("Z", "+00:00"))


def pid_alive(pid):
    try:
        os.kill(int(pid), 0)
    except (OSError, TypeError, ValueError):
        return False
    return True


def daemons():
    configured = sorted(load("ops/daemons.json"))
    disabled_dir = os.path.join(ROOT, "ops", "disabled")
    disabled = sorted(os.listdir(disabled_dir)) if os.path.isdir(disabled_dir) else []
    alive, dead = [], []
    for name in os.listdir(os.path.join(ROOT, "ops")):
        if not name.endswith("_heartbeat"):
            continue
        daemon = name[: -len("_heartbeat")]
        if daemon not in configured:
            continue
        raw = open(os.path.join(ROOT, "ops", name)).read().strip()
        try:
            beat = json.loads(raw)
        except json.JSONDecodeError:
            dead.append({"name": daemon, "why": "heartbeat not json"})
            continue
        age = (NOW - parse_ts(beat["ts"])).total_seconds()
        interval = beat.get("interval_sec") or 60
        stale = age > max(interval * 3, 180)
        live = pid_alive(beat.get("pid"))
        if live and not stale and beat.get("phase") != "stopped":
            alive.append(daemon)
        else:
            dead.append({
                "name": daemon,
                "phase": beat.get("phase"),
                "proc_alive": live,
                "age_s": round(age),
                "stale": stale,
            })
    return {
        "alive": len(alive),
        "configured": len(configured),
        "alive_names": sorted(alive),
        "dead": dead,
        "disabled": disabled,
        "counted_at": NOW.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def runs():
    jobs = json.load(open("/opt/data/cron/jobs.json"))["jobs"]
    names = {job["id"]: job["name"] for job in jobs}
    connection = sqlite3.connect("/opt/data/cron/executions.db")
    connection.row_factory = sqlite3.Row
    completed, other = Counter(), Counter()
    for row in connection.execute("SELECT job_id, status, started_at FROM executions"):
        if not row["started_at"]:
            continue
        started = parse_ts(row["started_at"])
        if started < WINDOW:
            continue
        name = names.get(row["job_id"], row["job_id"])
        if "digest" in name:
            continue
        if row["status"] == "completed":
            completed[name] += 1
        else:
            other[f"{name}:{row['status']}"] += 1
    return {
        "completed_24h": sum(completed.values()),
        "by_job": dict(completed),
        "other": dict(other),
        "window_start": WINDOW.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": "/opt/data/cron/executions.db",
    }


def confirmations():
    rows = load("results/sweeps/confirmations.json")
    verdicts = Counter(row.get("verdict") for row in rows)
    recent = [
        row for row in rows
        if row.get("attempted_at") and parse_ts(row["attempted_at"]) >= WINDOW
    ]
    passed_words = {"passed", "pass", "confirmed", "admit", "admitted"}
    return {
        "file_rows": len(rows),
        "file_verdicts": dict(verdicts),
        "attempted_24h": len(recent),
        "passed_24h": sum(
            1 for row in recent if str(row.get("verdict", "")).lower() in passed_words
        ),
        "passed_ever": sum(
            1 for row in rows if str(row.get("verdict", "")).lower() in passed_words
        ),
        "latest_attempted_at": max((row.get("attempted_at") or "" for row in rows), default=None),
        "window_start": WINDOW.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def tested_last_day():
    yesterday = (NOW - timedelta(days=1)).strftime("%Y-%m-%d")
    found = []
    for line in open(os.path.join(ROOT, "research", "log.md")):
        if not line.startswith("## "):
            continue
        if "verdict:" not in line and "scored" not in line:
            continue
        if TODAY in line or yesterday in line:
            found.append(line.strip().lstrip("# ").strip())
    return "; ".join(found) if found else "none"


def open_setups():
    path = os.path.join(ROOT, "signals", "ledger.csv")
    text = open(path).read().strip().splitlines()
    if len(text) < 2:
        return 0
    header = text[0].split(",")
    if "status" not in header:
        return 0
    idx = header.index("status")
    return sum(1 for row in text[1:] if row.split(",")[idx].strip().lower() == "open")


def main():
    summary_path = os.path.join(ROOT, "results", f"{TODAY}_verify_panel.txt")
    summary = open(summary_path).read().strip()
    if not summary.startswith("FAIL"):
        raise SystemExit(f"refusing: {summary_path} does not start with FAIL")
    dashboard = load("dashboard/data.json")
    counter = load("results/sweeps/counter.json")
    refresh = last_refresh(ROOT, NOW)
    cycle = dashboard.get("cycle") or {}
    panel_end = summary.split("panel_end=", 1)[1].split(" ", 1)[0]
    age_days = int(summary.split("age=", 1)[1].split("d", 1)[0])
    payload = {
        "job": "regime-daily-digest",
        "written_utc": NOW.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "today": TODAY,
        "status": "FAIL",
        "verify_panel": summary,
        "heat_computed": False,
        "stopped_before": "heat",
        "panel_end": panel_end,
        "age_days": age_days,
        "cycle_key_present": "cycle" in dashboard,
        "cycle_has_probabilities": "top_probability" in cycle or "bottom_probability" in cycle,
        "cycle_as_of": cycle.get("as_of"),
        "forecast_reported": False,
        "open_setups": open_setups(),
        "tested_last_day": tested_last_day(),
        "cells_scored": counter.get("scored"),
        "cells_testable": counter.get("testable"),
        "cells_since": counter.get("since"),
        "counter_file": "results/sweeps/counter.json",
        "daemons": daemons(),
        "runs": runs(),
        "confirmations": confirmations(),
        **BOOK_FIELDS,
        "dashboard_url": "https://luke815.github.io/Hermes-Dashboard-1/",
        "dashboard_url_changed": False,
        "dashboard_generated_at": dashboard.get("generated_at"),
        "dashboard_panel_end": dashboard.get("panel_end"),
        "refresh_file_missing": refresh_missing(refresh),
        "refresh": refresh,
    }
    path = write_result("regime-daily-digest", payload, inputs=[
        f"results/{TODAY}_verify_panel.txt",
        *([refresh["file"]] if refresh else []),
        "dashboard/data.json",
        "results/sweeps/counter.json",
        "results/sweeps/confirmations.json",
        "ops/daemons.json",
        "research/log.md",
        "signals/ledger.csv",
    ])
    print(path)


if __name__ == "__main__":
    main()
