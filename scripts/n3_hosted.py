"""Read N3's done-when parts: the hosted data.json and the scheduler slot.

A research run does not pull and does not merge. This script only reads the
hosted page, the local scheduler, and the pull-request heads GitHub publishes.
Every number in the results file is computed here.
"""

import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from regime_tester.results_io import write_result  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
HOSTED = "https://luke815.github.io/Hermes-Dashboard-1/data.json"
WANTED = ("macro_stable_supply", "macro_dxy", "macro_real10", "macro_fed_bs", "macro_spx")
PRS = (6, 7, 8)


def hosted():
    request = urllib.request.Request(HOSTED, headers={"User-Agent": "regime-tester-n3"})
    with urllib.request.urlopen(request, timeout=90) as response:
        body = response.read()
        status = response.status
    data = json.loads(body)
    series = data.get("series") or {}
    btc = series.get("btc")
    found = {}
    for name in WANTED:
        values = series.get(name)
        found[name] = None if not isinstance(values, list) else len(values)
    return {
        "url": HOSTED,
        "http": status,
        "bytes": len(body),
        "panel_end": data.get("panel_end"),
        "generated_at": data.get("generated_at"),
        "btc_rows": None if not isinstance(btc, list) else len(btc),
        "wanted": found,
    }


def slot():
    sys.path.insert(0, str(ROOT / "scripts"))
    import scheduler
    row = next(s for s in scheduler.JOBS if s["name"] == "macro_pull")
    return {"at": row["at"], "script": row["script"]}


def pr_heads():
    """Whether each pull-request head is already in this checkout's history."""
    out = []
    for number in PRS:
        proc = subprocess.run(
            ["git", "ls-remote", "origin", f"refs/pull/{number}/head"],
            cwd=ROOT, capture_output=True, text=True, timeout=60)
        sha = proc.stdout.split()[0] if proc.returncode == 0 and proc.stdout.split() else None
        ancestor = None
        if sha:
            check = subprocess.run(
                ["git", "merge-base", "--is-ancestor", sha, "HEAD"], cwd=ROOT)
            ancestor = check.returncode == 0
        out.append({"pr": number, "head": sha, "ancestor_of_head": ancestor,
                    "ls_remote_exit": proc.returncode})
    return out


def main():
    page = hosted()
    rows = page["wanted"]
    btc = page["btc_rows"]
    payload = {
        "hosted": page,
        "carries_five": all(n is not None and n > 0 for n in rows.values()),
        "rows_match_btc": btc is not None and all(n == btc for n in rows.values()),
        "slot": slot(),
        "prs": pr_heads(),
    }
    payload["prs_on_head"] = all(p["ancestor_of_head"] for p in payload["prs"])
    path = write_result("n3_hosted", payload, inputs=["scripts/scheduler.py"])
    print("carries_five", payload["carries_five"], "rows_match_btc", payload["rows_match_btc"])
    print("generated_at", page["generated_at"], "btc_rows", btc)
    print("slot", payload["slot"]["at"], "prs_on_head", payload["prs_on_head"])
    print(path)


if __name__ == "__main__":
    main()
