"""Read N2's page corrections from the hosted page and the dashboard checkout.

The hosted index.html is fetched and compared with dashboard/index.html.
The commit is the one that introduced the positioning-card wording, and it
has to be an ancestor of origin/main. A research run does not publish.
"""

import hashlib
import os
import subprocess
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from regime_tester.results_io import write_result  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DASH = ROOT / "dashboard"
HOSTED = "https://luke815.github.io/Hermes-Dashboard-1/"
WORDING_COMMIT = "a875d20b686533decdf6e86a09b93cd531d94d75"

CARD = 'Positioning <span class="chip">scored, not a watch level</span>'
PASS3 = "PASS3 refutation"
BOOK = "paper book, withdrawn pending review"
HEAT = "Trend composite, context only."


def page_marks(html):
    """Whether the hosted page carries the three corrections N2 names."""
    return {
        "positioning_card": CARD in html,
        "pass3_caveat": PASS3 in html,
        "book_withdrawn": BOOK in html,
        "heat_context_only": HEAT in html,
    }


def sha256(text):
    return hashlib.sha256(text.encode()).hexdigest()


def fetch():
    request = urllib.request.Request(HOSTED, headers={"User-Agent": "regime-tester-n2"})
    with urllib.request.urlopen(request, timeout=60) as response:
        body = response.read().decode("utf-8", "replace")
        status = response.status
    return status, body


def _git(*args):
    return subprocess.run(["git", *args], cwd=DASH, capture_output=True, text=True, timeout=60)


def commit_on_origin(commit):
    """True when origin/main contains the commit that put the wording in the page."""
    show = _git("log", "-1", "--format=%H", commit)
    ancestor = _git("merge-base", "--is-ancestor", commit, "origin/main")
    return {
        "commit": show.stdout.strip() if show.returncode == 0 else None,
        "on_origin_main": ancestor.returncode == 0,
    }


def main():
    status, hosted = fetch()
    local = (DASH / "index.html").read_text()
    marks = page_marks(hosted)
    commit = commit_on_origin(WORDING_COMMIT)
    payload = {
        "item": "N2",
        "today": datetime.now(timezone.utc).date().isoformat(),
        "url": HOSTED,
        "http": status,
        "hosted_bytes": len(hosted.encode()),
        "hosted_sha256": sha256(hosted),
        "local_sha256": sha256(local),
        "hosted_matches_local": sha256(hosted) == sha256(local),
        "marks": marks,
        "shows_a_and_b": marks["positioning_card"] and marks["pass3_caveat"] and marks["book_withdrawn"],
        "heat_line_stays": marks["heat_context_only"],
        "wording_commit": commit,
        "commit_named": commit["commit"],
    }
    path = write_result("n2_page", payload, inputs=["dashboard/index.html"])
    print(path)
    print("http", status, "match", payload["hosted_matches_local"])
    print("shows_a_and_b", payload["shows_a_and_b"], "heat", payload["heat_line_stays"])
    print("commit", commit["commit"], "on_origin", commit["on_origin_main"])


if __name__ == "__main__":
    main()
