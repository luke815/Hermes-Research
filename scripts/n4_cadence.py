"""Read N4's two done-when parts from the cron store and git.

A research job is one whose name contains "research". It counts as a run
when it is enabled and not paused. Two research runs means two such jobs,
one at hour 8 and one at hour 20, every day. The hourly job is health only
when its installed prompt is the ops/cron regime-hourly body. Note scripts
are committed files matching scripts/append_*_note*.py in the last ten commits.
"""

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from regime_tester.results_io import write_result  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
JOBS = Path("/opt/data/cron/jobs.json")
HOURLY_PROMPT = ROOT / "ops" / "cron" / "regime-hourly.md"
NOTE_RE = re.compile(r"(?:^|/)scripts/append_[^/]*_note[^/]*\.py$")


def prompt_body(text):
    """The installable prompt: the markdown title line is a note, not the prompt."""
    lines = text.splitlines()
    if lines and lines[0].startswith("# "):
        lines = lines[1:]
    while lines and not lines[0].strip():
        lines = lines[1:]
    return "\n".join(lines).strip()


def collapsed(text):
    return re.sub(r"\s+", " ", text or "").strip()


def schedule_expr(schedule):
    if isinstance(schedule, dict):
        return schedule.get("expr") or schedule.get("display")
    return schedule


def is_paused(job):
    return bool(job.get("paused")) or job.get("state") == "paused" or job.get("enabled") is False


def is_run(job):
    return bool(job) and not is_paused(job)


def research_runs(jobs):
    """Jobs whose name contains 'research', with whether each is an active run."""
    runs = []
    for job in jobs:
        name = job.get("name") or ""
        if "research" not in name:
            continue
        expr = schedule_expr(job.get("schedule"))
        runs.append({
            "name": name,
            "schedule": expr,
            "paused": is_paused(job),
            "enabled": job.get("enabled"),
            "state": job.get("state"),
            "is_run": is_run(job),
        })
    return runs


def hourly(jobs, prompt_path):
    job = next((j for j in jobs if j.get("name") == "regime-hourly"), {})
    wanted = collapsed(prompt_body(Path(prompt_path).read_text()))
    installed = collapsed(job.get("prompt") or "")
    return {
        "present": bool(job),
        "schedule": schedule_expr(job.get("schedule")),
        "paused": is_paused(job) if job else None,
        "prompt_matches_ops_cron": bool(job) and installed == wanted,
        "health_only": bool(job) and not is_paused(job) and installed == wanted,
    }


def note_scripts(root, n=10):
    """Committed scripts/append_*_note*.py files in the last n commits."""
    proc = subprocess.run(
        ["git", "log", f"-n{n}", "--name-only", "--pretty=format:%h"],
        cwd=root, capture_output=True, text=True, timeout=60,
    )
    found = []
    commit = None
    for line in proc.stdout.splitlines():
        if not line.strip():
            continue
        if NOTE_RE.search(line):
            found.append({"commit": commit, "path": line.strip()})
        elif " " not in line and "/" not in line:
            commit = line.strip()
    return {"exit": proc.returncode, "last_n": n, "note_scripts": found, "count": len(found)}


def load_jobs(path):
    return json.loads(Path(path).read_text()).get("jobs", [])


def cadence(jobs, root, prompt_path, n=10):
    runs = research_runs(jobs)
    active = [r for r in runs if r["is_run"]]
    notes = note_scripts(root, n)
    return {
        "research_jobs": runs,
        "active_research_count": len(active),
        "two_research_runs": _two(active),
        "hourly": hourly(jobs, prompt_path),
        "notes": notes,
        "no_note_scripts_in_last_ten": notes["exit"] == 0 and notes["count"] == 0,
    }


def _two(active):
    """Two research runs means two active jobs, one at hour 8 and one at hour 20, every day.

    A job whose expression lists both hours is one run that fires twice, so it
    is not one of the two. A weekly job, or a third daily job, is not either.
    """
    if len(active) != 2:
        return False
    hours = []
    for row in active:
        expr = row["schedule"] or ""
        parts = expr.split()
        if len(parts) != 5 or parts[0] != "0" or parts[2:] != ["*", "*", "*"]:
            return False
        hour = parts[1]
        if not hour.isdigit():
            return False
        hours.append(int(hour))
    return sorted(hours) == [8, 20]


def main():
    jobs = load_jobs(JOBS)
    runs = research_runs(jobs)
    active = [r for r in runs if r["is_run"]]
    notes = note_scripts(ROOT, 10)
    hour = hourly(jobs, HOURLY_PROMPT)
    payload = {
        "item": "N4",
        "today": datetime.now(timezone.utc).date().isoformat(),
        "jobs_path": str(JOBS),
        "research_jobs": runs,
        "active_research_count": len(active),
        "active_research_names": [r["name"] for r in active],
        "active_research_schedules": [r["schedule"] for r in active],
        "two_research_runs": _two(active),
        "wanted_hours": ["8", "20"],
        "hourly": hour,
        "hourly_is_health_only": hour["health_only"],
        "last_ten_commits": notes,
        "no_note_scripts_in_last_ten": notes["exit"] == 0 and notes["count"] == 0,
        "note": (
            "Read only. A research run is an enabled, unpaused cron job whose name "
            "contains research. Paused jobs are listed and do not count."
        ),
    }
    path = write_result(
        "n4_cadence",
        payload,
        inputs=["ops/cron/regime-hourly.md"],
    )
    print(path)
    print("active_research_count", payload["active_research_count"], payload["active_research_names"])
    print("two_research_runs", payload["two_research_runs"])
    print("hourly_is_health_only", payload["hourly_is_health_only"])
    print("no_note_scripts_in_last_ten", payload["no_note_scripts_in_last_ten"], "count", notes["count"])


if __name__ == "__main__":
    main()
