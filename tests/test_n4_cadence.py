"""N4 counts research runs from the cron store, not from a typed number.

An enabled job whose name contains "research" is a run. A paused one is not.
Three enabled research jobs are not two. A note script in the last ten
commits fails the second part.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import n4_cadence as n4


def job(name, expr, enabled=True, state="scheduled"):
    return {"name": name, "schedule": {"kind": "cron", "expr": expr}, "enabled": enabled, "state": state}


class N4Cadence(unittest.TestCase):
    def test_three_enabled_research_jobs_are_not_two(self):
        jobs = [
            job("regime-research", "0 8,20 * * *"),
            job("regime-weekly-research", "0 16 * * 0"),
            job("regime-research-08", "0 7 * * *", enabled=False, state="paused"),
            job("regime-hourly", "40 * * * *"),
        ]
        runs = n4.research_runs(jobs)
        active = [r for r in runs if r["is_run"]]
        self.assertEqual([r["name"] for r in runs], [
            "regime-research", "regime-weekly-research", "regime-research-08",
        ])
        self.assertEqual(len(active), 2)
        self.assertFalse(n4._two(active))
        self.assertFalse(n4._two(active + [
            {"name": "regime-research-extra", "schedule": "0 12 * * *"},
        ]))
        morning = [{"name": "regime-research-08", "schedule": "0 8 * * *", "is_run": True}]
        self.assertFalse(n4._two(morning))
        self.assertTrue(n4._two(morning + [
            {"name": "regime-research-20", "schedule": "0 20 * * *", "is_run": True},
        ]))

    def test_a_note_script_in_the_last_ten_commits_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["git", "init", "-q"], cwd=tmp, check=True)
            subprocess.run(["git", "config", "user.email", "t@t"], cwd=tmp, check=True)
            subprocess.run(["git", "config", "user.name", "t"], cwd=tmp, check=True)
            os.makedirs(os.path.join(tmp, "scripts"))
            path = os.path.join(tmp, "scripts", "append_a5_note_1100.py")
            with open(path, "w") as handle:
                handle.write("# note\n")
            subprocess.run(["git", "add", "scripts/append_a5_note_1100.py"], cwd=tmp, check=True)
            subprocess.run(["git", "commit", "-qm", "note"], cwd=tmp, check=True)
            found = n4.note_scripts(tmp, 10)
        self.assertEqual(found["exit"], 0)
        self.assertEqual(found["count"], 1)
        self.assertTrue(found["note_scripts"][0]["path"].endswith("append_a5_note_1100.py"))

    def test_hourly_health_only_requires_the_ops_cron_prompt(self):
        with tempfile.TemporaryDirectory() as tmp:
            prompt = os.path.join(tmp, "regime-hourly.md")
            with open(prompt, "w") as handle:
                handle.write("# title\n\nsh scripts/py scripts/hourly_health.py\n")
            matching = n4.hourly([job("regime-hourly", "40 * * * *") | {
                "prompt": "sh scripts/py scripts/hourly_health.py",
            }], prompt)
            other = n4.hourly([job("regime-hourly", "40 * * * *") | {
                "prompt": "pull the panel and post a note",
            }], prompt)
        self.assertTrue(matching["health_only"])
        self.assertFalse(other["health_only"])
        self.assertFalse(other["prompt_matches_ops_cron"])


if __name__ == "__main__":
    unittest.main()
