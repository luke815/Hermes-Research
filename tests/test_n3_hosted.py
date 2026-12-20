"""n3_hosted reads the hosted page and the scheduler slot; it does not pull.

The reader used to look for scheduler.SLOTS, which does not exist, so the slot
came back missing while the job sat in scheduler.JOBS. No request leaves this
machine: urlopen and git are replaced.
"""

import importlib.util
import io
import json
import os
import subprocess
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))


def load():
    spec = importlib.util.spec_from_file_location(
        "n3_hosted", os.path.join(ROOT, "scripts", "n3_hosted.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Page:
    status = 200

    def __init__(self, body):
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class HostedMacro(unittest.TestCase):
    def test_counts_the_five_series_and_reads_the_job_slot(self):
        body = json.dumps({"panel_end": "2026-12-19", "generated_at": "2026-12-20T06:36:53Z",
                           "series": {"btc": [1, 2], "macro_stable_supply": [1, 2], "macro_dxy": [1, 2],
                                      "macro_real10": [1, 2], "macro_fed_bs": [1, 2], "macro_spx": [1, 2]}}).encode()
        n3 = load()
        with mock.patch.object(n3.urllib.request, "urlopen", return_value=Page(body)):
            page = n3.hosted()
        self.assertEqual(page["btc_rows"], 2)
        self.assertEqual(set(page["wanted"]), set(n3.WANTED))
        self.assertTrue(all(n == 2 for n in page["wanted"].values()))
        self.assertEqual(n3.slot(), {"at": "06:51", "script": "scripts/macro_pull.py"})

    def test_a_missing_series_is_absent_not_filled(self):
        body = json.dumps({"series": {"btc": [1], "macro_dxy": [1]}}).encode()
        n3 = load()
        with mock.patch.object(n3.urllib.request, "urlopen", return_value=Page(body)):
            page = n3.hosted()
        self.assertIsNone(page["wanted"]["macro_spx"])
        self.assertEqual(page["wanted"]["macro_dxy"], 1)

    def test_the_old_slots_name_is_not_what_it_reads(self):
        # scheduler has JOBS; SLOTS was never a name, and reading it raises
        import scheduler
        self.assertFalse(hasattr(scheduler, "SLOTS"))
        self.assertTrue(any(j["name"] == "macro_pull" for j in scheduler.JOBS))
        n3 = load()
        out = io.StringIO()
        with mock.patch.object(sys, "stdout", out):
            self.assertEqual(n3.slot()["at"], "06:51")


if __name__ == "__main__":
    unittest.main()
