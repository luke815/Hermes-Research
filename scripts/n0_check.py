"""Read N0's four done-when parts from the files and the cron store.

A research run does not pull. This script only reads: the hosted data.json,
the local panel, procmgr status, the Hermes cron store, and the committed
job prompts. Every number in the results file is computed here.
"""

import json
import os
import subprocess
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from regime_tester.results_io import write_result  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
HOSTED = "https://luke815.github.io/Hermes-Dashboard-1/data.json"
JOBS = Path("/opt/data/cron/jobs.json")
PROMPTS = {
    "regime-hourly": ROOT / "ops" / "cron" / "regime-hourly.md",
    "regime-daily-refresh": ROOT / "ops" / "cron" / "regime-daily-refresh.md",
    "regime-research": ROOT / "ops" / "cron" / "regime-research.md",
}
WANTED = {
    "regime-hourly": "40 * * * *",
    "regime-daily-refresh": "35 6 * * *",
    "regime-research": "0 8,20 * * *",
}


def prompt_body(text):
    """The installable prompt: the markdown title line is a note, not the prompt."""
    lines = text.splitlines()
    if lines and lines[0].startswith("# "):
        lines = lines[1:]
    while lines and not lines[0].strip():
        lines = lines[1:]
    return "\n".join(lines).strip()


def collapsed(text):
    """Whitespace is wrapping, not a different prompt. Compare the words."""
    import re
    return re.sub(r"\s+", " ", text).strip()


def schedule_expr(schedule):
    if isinstance(schedule, dict):
        return schedule.get("expr") or schedule.get("display")
    return schedule


def _run(args):
    return subprocess.run(args, cwd=ROOT, capture_output=True, text=True, timeout=120)


def panel_end():
    last = None
    with open(ROOT / "data" / "panel.csv") as handle:
        for line in handle:
            day = line.split(",", 1)[0][:10]
            if day[:2] == "20":
                last = day
    return last


def hosted():
    request = urllib.request.Request(HOSTED, headers={"User-Agent": "regime-tester-n0"})
    with urllib.request.urlopen(request, timeout=60) as response:
        body = response.read()
        status = response.status
    data = json.loads(body)
    return {
        "url": HOSTED,
        "http": status,
        "bytes": len(body),
        "panel_end": data.get("panel_end"),
        "generated_at": data.get("generated_at"),
    }


def daemons():
    proc = _run([sys.executable, "scripts/procmgr.py", "status"])
    rows = []
    for line in proc.stdout.splitlines():
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    alive = [r["name"] for r in rows if r.get("alive")]
    dead = [r["name"] for r in rows if not r.get("alive") and not r.get("disabled")]
    disabled = [r["name"] for r in rows if r.get("disabled")]
    return {
        "exit": proc.returncode,
        "registered": len(rows),
        "alive": alive,
        "dead": dead,
        "disabled": disabled,
        "every_registered_alive": bool(rows) and not dead,
    }


def jobs():
    path = Path(JOBS)
    store = json.loads(path.read_text())
    by_name = {j.get("name"): j for j in store.get("jobs", [])}
    out = []
    for name, prompt_path in PROMPTS.items():
        job = by_name.get(name) or {}
        wanted = collapsed(prompt_body(prompt_path.read_text()))
        installed = collapsed(job.get("prompt") or "")
        expr = schedule_expr(job.get("schedule"))
        paused = bool(job.get("paused")) or job.get("state") == "paused" or job.get("enabled") is False
        out.append({
            "name": name,
            "present": bool(job),
            "schedule": expr,
            "schedule_wanted": WANTED[name],
            "schedule_matches": expr == WANTED[name],
            "paused": paused,
            "enabled": job.get("enabled"),
            "state": job.get("state"),
            "prompt_matches_ops_cron": bool(job) and installed == wanted,
            "prompt_chars": len(installed),
            "ops_cron_chars": len(wanted),
        })
    return out


def main():
    today = datetime.now(timezone.utc).date()
    yesterday = (today.toordinal() - 1)
    from datetime import date
    yesterday = date.fromordinal(today.toordinal() - 1).isoformat()
    local_end = panel_end()
    page = hosted()
    status = daemons()
    cron = jobs()
    payload = {
        "item": "N0",
        "today": today.isoformat(),
        "yesterday": yesterday,
        "local_panel_end": local_end,
        "local_age_days": (today - date.fromisoformat(local_end)).days,
        "hosted": page,
        "hosted_panel_end_is_yesterday": page["panel_end"] == yesterday,
        "daemons": status,
        "jobs": cron,
        "three_jobs_match_ops_cron": all(
            j["present"] and j["prompt_matches_ops_cron"] and j["schedule_matches"] and not j["paused"]
            for j in cron
        ),
        "note": (
            "Read only. A research run does not pull, so a panel that is not yesterday "
            "is recorded, not patched."
        ),
    }
    path = write_result(
        "n0_check",
        payload,
        inputs=["data/panel.csv", "ops/cron/regime-research.md", "ops/daemons.default.json"],
    )
    print(path)
    print("today", payload["today"], "yesterday", yesterday)
    print("local_panel_end", local_end, "age", payload["local_age_days"])
    print("hosted_panel_end", page["panel_end"], "is_yesterday", payload["hosted_panel_end_is_yesterday"])
    print("daemons", status["registered"], "alive", len(status["alive"]), "dead", status["dead"])
    for job in cron:
        print(
            job["name"],
            "schedule", job["schedule"],
            "match", job["schedule_matches"],
            "prompt", job["prompt_matches_ops_cron"],
            "paused", job["paused"],
        )


if __name__ == "__main__":
    main()
